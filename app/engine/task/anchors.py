"""火影三任务锚点契约（L1 批 2，沿用旧方案已定稿的 8 锚点契约，红线不放松）。

锚点：邮箱、活跃宝箱、月签到/一乐拉面的「入口 entry + 领取 claim」各一对（8 个）。
`click_anchor()` 在入口拒绝 `verified != true` 的锚点——一次点击都不发，并写审计
（0600，免密/传统密码下也是唯一可追溯「谁点了什么」的凭据）。`notice_close` 禁入。
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

# 8 个定稿锚点：任务 -> (entry, claim)
ANCHOR_IDS = (
    "mail_entry", "mail_claim",
    "chest_entry", "chest_claim",
    "sign_entry", "sign_claim",
    "ramen_entry", "ramen_claim",
)
TASK_ANCHORS: dict[str, tuple[str, str]] = {
    "mail": ("mail_entry", "mail_claim"),
    "chest": ("chest_entry", "chest_claim"),
    "sign": ("sign_entry", "sign_claim", "ramen_entry", "ramen_claim"),
}
STAGE5 = "stage5"


class AnchorError(ValueError):
    """锚点非法操作。"""


class UnverifiedAnchor(RuntimeError):
    """未验证锚点被点击（红线）。"""


class ClickTarget(Protocol):
    """画面坐标点击（引擎帧坐标）。"""

    def click(self, x: int, y: int) -> None: ...


@dataclass
class Anchor:
    id: str
    state: str = "unset"
    roi: tuple[float, float, float, float] | None = None  # 归一化 0-1（相对 content_rect）
    verified: bool = False
    evidence: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state,
            "roi": list(self.roi) if self.roi else None,
            "verified": self.verified,
            "evidence": self.evidence,
        }

    def center(self, content_rect: tuple[int, int, int, int]) -> tuple[int, int] | None:
        """按当次 content_rect 把归一化 ROI 换算成像素中心。"""
        if self.roi is None:
            return None
        ox, oy, ow, oh = content_rect
        u, v, w, h = self.roi
        return int(ox + (u + w / 2) * ow), int(oy + (v + h / 2) * oh)


class AnchorRegistry:
    """锚点注册表；verified 只能经 mark_verified(stage=stage5, evidence=…) 置位。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._anchors: dict[str, Anchor] = {aid: Anchor(id=aid) for aid in ANCHOR_IDS}

    def get(self, anchor_id: str) -> Anchor:
        if anchor_id not in ANCHOR_IDS:
            raise AnchorError(f"未定稿锚点：{anchor_id}")
        return self._anchors[anchor_id]

    def set_prep(self, anchor_id: str, roi: tuple[float, float, float, float]) -> Anchor:
        """候选 ROI（prep，不置 verified）；ROI 必须归一化 0-1。"""
        anchor = self.get(anchor_id)
        _validate_roi(roi)
        with self._lock:
            anchor.roi = roi
            anchor.state = "prep"
            anchor.verified = False
        return anchor

    def mark_verified(self, anchor_id: str, *, evidence: str, stage: str) -> Anchor:
        """唯一合法置位路径：stage 必须 stage5、必须带 evidence、ROI 已设。"""
        anchor = self.get(anchor_id)
        if stage != STAGE5:
            raise AnchorError(f"mark_verified 只接受 stage={STAGE5}，实际 {stage!r}")
        if not evidence:
            raise AnchorError("verified 必须带 evidence")
        if anchor.roi is None:
            raise AnchorError("先设 ROI 才能置 verified")
        with self._lock:
            anchor.state = "verified"
            anchor.verified = True
            anchor.evidence = evidence
        return anchor

    def from_dict(self, raw: dict[str, Any]) -> None:
        """从落盘 JSON 恢复（verified 以本次证据为准，不无中生有）。"""
        for item in raw.get("anchors", []):
            aid = item.get("id")
            if aid not in ANCHOR_IDS:
                continue
            roi = item.get("roi")
            verified = bool(item.get("verified"))
            if isinstance(roi, list) and len(roi) == 4:
                self.set_prep(aid, tuple(float(v) for v in roi))
            if verified and isinstance(item.get("evidence"), str):
                try:
                    self.mark_verified(aid, evidence=item["evidence"], stage=STAGE5)
                except AnchorError:
                    pass

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "verified_count": sum(1 for a in self._anchors.values() if a.verified),
            "anchors": [a.as_dict() for a in self._anchors.values()],
        }


def _validate_roi(roi: tuple[float, float, float, float]) -> None:
    if len(roi) != 4 or any(not 0.0 <= v <= 1.0 for v in roi):
        raise AnchorError(f"ROI 必须归一化 0-1：{roi}")


def append_audit(path: Path, payload: dict[str, Any]) -> None:
    """审计日志（0600，逐行 JSON）：免密/密码下唯一的点击追溯凭据。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def click_anchor(
    registry: AnchorRegistry,
    anchor_id: str,
    clicker: ClickTarget,
    *,
    content_rect: tuple[int, int, int, int],
    audit_path: Path,
) -> None:
    """集中点击入口：函数入口拒绝未验证锚点，一次点击都不发。"""
    anchor = registry.get(anchor_id)
    if not anchor.verified or anchor.roi is None:
        append_audit(
            audit_path,
            {
                "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                "anchor": anchor_id,
                "result": "blocked",
                "reason": "anchor_unverified",
                "clicks": 0,
            },
        )
        raise UnverifiedAnchor(f"锚点 {anchor_id} 未通过 {STAGE5} 验证，禁止点击")
    center = anchor.center(content_rect)
    if center is None:
        raise AnchorError(f"{anchor_id} ROI 无法换算")
    x, y = center
    clicker.click(x, y)
    append_audit(
        audit_path,
        {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "anchor": anchor_id,
            "result": "clicked",
            "clicks": 1,
            "point": [x, y],
        },
    )

"""锚点契约单测：verified 只能经 stage5+evidence、未验证点击零次 + 审计。"""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.task.anchors import (
    ANCHOR_IDS,
    AnchorError,
    AnchorRegistry,
    UnverifiedAnchor,
    append_audit,
    click_anchor,
)


class ClickRecorder:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))


def test_eight_anchor_ids_contract() -> None:
    assert ANCHOR_IDS == (
        "mail_entry", "mail_claim",
        "chest_entry", "chest_claim",
        "sign_entry", "sign_claim",
        "ramen_entry", "ramen_claim",
    )


def test_mark_verified_requires_stage5_and_evidence(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    reg.set_prep("mail_entry", (0.1, 0.1, 0.1, 0.1))
    with pytest.raises(AnchorError):
        reg.mark_verified("mail_entry", evidence="x", stage="stage4")
    with pytest.raises(AnchorError):
        reg.mark_verified("mail_entry", evidence="", stage="stage5")
    reg.mark_verified("mail_entry", evidence="evidence/anchors.json", stage="stage5")
    assert reg.get("mail_entry").verified is True


def test_mark_verified_requires_roi_first(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    with pytest.raises(AnchorError):
        reg.mark_verified("mail_entry", evidence="x", stage="stage5")


def test_set_prep_rejects_non_normalized_roi(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    with pytest.raises(AnchorError):
        reg.set_prep("mail_entry", (1.5, 0.0, 0.0, 0.0))


def test_unverified_click_zero_clicks_and_audit(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    recorder = ClickRecorder()
    audit = tmp_path / "anchor-audit.log"
    with pytest.raises(UnverifiedAnchor):
        click_anchor(reg, "mail_entry", recorder, content_rect=(0, 0, 1280, 520), audit_path=audit)
    assert recorder.clicks == [], "未验证锚点一次点击都不发"
    assert audit.is_file()
    line = audit.read_text(encoding="utf-8").strip()
    assert "anchor_unverified" in line
    assert '"clicks": 0' in line


def test_verified_anchor_clicks_once_and_audits(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    reg.set_prep("mail_entry", (0.1, 0.1, 0.2, 0.1))
    reg.mark_verified("mail_entry", evidence="e.json", stage="stage5")
    recorder = ClickRecorder()
    audit = tmp_path / "anchor-audit.log"
    click_anchor(reg, "mail_entry", recorder, content_rect=(0, 0, 1280, 520), audit_path=audit)
    # ROI(0.1,0.1,0.2,0.1)：x=0+(0.1+0.1)*1280=256；y=0+(0.1+0.05)*520=78
    assert recorder.clicks == [(256, 78)], "ROI 中心换算点击一次"
    assert '"clicks": 1' in audit.read_text(encoding="utf-8")


def test_audit_file_is_0600(tmp_path: Path) -> None:
    audit = tmp_path / "anchor-audit.log"
    append_audit(audit, {"ts": "2026-12-16T00:00:00+08:00", "anchor": "x", "clicks": 0})
    assert audit.stat().st_mode & 0o777 == 0o600


def test_notice_close_rejected() -> None:
    reg = AnchorRegistry()
    with pytest.raises(AnchorError):
        reg.get("notice_close")

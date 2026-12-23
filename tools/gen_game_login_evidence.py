#!/usr/bin/env python3
"""第二道游戏登录门 verified 证据生成器（骨架 + 严格拒绝逻辑）。

用途
----
把「受控采集到的真实帧序列」及其人工确认后的坐标，转成
`game_login_evidence.json`，供 `app/engine/game_login.py` 的严格读取端消费。

硬约束（任何一条不满足即拒绝生成，不写任何文件）
------------------------------------------------
1. verified 必须是 bool True（字符串 "true"/"candidate" 一律拒绝）
2. version 必须等于 EVIDENCE_VERSION（game-login-evidence-v1）
3. 四平台（PLATFORMS）必须齐全，每个 click_rel 必须是 0–1 归一化的两个数
4. 每个平台必须有非空 selected_check（选中态判定特征）与 selected_check_rel（选中态像素采样点）
5. 协议 click_rel / checked_check_rel 必须是 0–1 归一化坐标，checked_check 非空
6. qr.visible_check 非空，且 visible_check_rel 是 0–1 归一化采样点
7. main_screen.features 至少 2 个非空特征
7b. pixel_checks 非空：每个采样点（"x,y" 四位小数）对应 {"rgb": [r,g,b], tol?}；
    且必须覆盖运行时真正会查表的全部采样点：四个平台的 selected_check_rel、
    协议 checked_check_rel、二维码 visible_check_rel（缺任一即拒绝）
8. source 必须完整：captured_at / frame_sha256 / frame_size / operator / safety_confirmed
8b. 顶层 sha256 必须是 64 位小写 hex，并且等于来源帧重算的哈希
9. 来源帧 sha256 必须与给定的实际帧文件一致（重算比对，不信输入里的哈希）
10. safety_confirmed 必须为 True —— 即用户已确认该画面无验证码/人机/安全验证

本脚本不采集、不解码、不落盘任何二维码；帧文件本身不入库，只记录 sha256。
证据本体只有在用户确认安全验证疑点之后才能生成；QA 候选坐标不得直接当 verified。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

EVIDENCE_VERSION = "game-login-evidence-v1"
PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")
EVIDENCE_FILENAME = "game_login_evidence.json"


class EvidenceRejected(Exception):
    """生成器拒绝产出证据；reason 为固定枚举，不含画面原文。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_rel(value) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(type(v) in (int, float) and 0.0 <= float(v) <= 1.0 for v in value)
    )


def _non_empty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_key(rel) -> str:
    """与运行时查表完全一致的键格式，避免覆盖率校验与命中判定出现偏差。"""
    return "%.4f,%.4f" % (float(rel[0]), float(rel[1]))


def validate_source(source, *, frame_path: Path | None) -> dict:
    if not isinstance(source, dict):
        raise EvidenceRejected("source_missing")
    for key in ("captured_at", "frame_sha256", "operator"):
        if not _non_empty_str(source.get(key)):
            raise EvidenceRejected("source_field_missing:" + key)
    size = source.get("frame_size")
    if not (isinstance(size, list) and len(size) == 2
            and all(type(v) is int and v > 0 for v in size)):
        raise EvidenceRejected("source_frame_size_invalid")
    if source.get("safety_confirmed") is not True:
        raise EvidenceRejected("security_check_unconfirmed")
    if frame_path is None:
        raise EvidenceRejected("source_frame_missing")
    frame_path = Path(frame_path)
    if not frame_path.is_file():
        raise EvidenceRejected("source_frame_missing")
    actual = sha256_file(frame_path)
    if actual != source["frame_sha256"]:
        raise EvidenceRejected("source_hash_mismatch")
    return {"frame_sha256": actual, "frame_size": list(size)}


def validate_evidence(data, *, frame_path: Path | None = None) -> dict:
    """全量校验；通过则返回规范化后的证据字典，否则抛 EvidenceRejected。"""
    if not isinstance(data, dict):
        raise EvidenceRejected("evidence_not_object")
    if data.get("verified") is not True:
        raise EvidenceRejected("verified_not_true")
    if data.get("version") != EVIDENCE_VERSION:
        raise EvidenceRejected("version_mismatch")

    options = data.get("platform_options")
    if not isinstance(options, dict):
        raise EvidenceRejected("platform_options_missing")
    missing = [p for p in PLATFORMS if p not in options]
    if missing:
        raise EvidenceRejected("platform_missing:" + ",".join(missing))
    for name in PLATFORMS:
        item = options.get(name)
        if not isinstance(item, dict):
            raise EvidenceRejected("platform_item_invalid:" + name)
        if not _is_rel(item.get("click_rel")):
            raise EvidenceRejected("platform_click_rel_invalid:" + name)
        if not _non_empty_str(item.get("selected_check")):
            raise EvidenceRejected("platform_selected_check_missing:" + name)
        if not _is_rel(item.get("selected_check_rel")):
            raise EvidenceRejected("platform_selected_check_rel_invalid:" + name)

    agreement = data.get("agreement")
    if not isinstance(agreement, dict):
        raise EvidenceRejected("agreement_missing")
    if not _is_rel(agreement.get("click_rel")):
        raise EvidenceRejected("agreement_click_rel_invalid")
    if not _non_empty_str(agreement.get("checked_check")):
        raise EvidenceRejected("agreement_checked_check_missing")
    if not _is_rel(agreement.get("checked_check_rel")):
        raise EvidenceRejected("agreement_checked_check_rel_invalid")

    qr = data.get("qr")
    if not isinstance(qr, dict) or not _non_empty_str(qr.get("visible_check")):
        raise EvidenceRejected("qr_visible_check_missing")
    if not _is_rel(qr.get("visible_check_rel")):
        raise EvidenceRejected("qr_visible_check_rel_invalid")

    main = data.get("main_screen")
    if not isinstance(main, dict):
        raise EvidenceRejected("main_screen_missing")
    features = main.get("features")
    if not isinstance(features, list) or len([f for f in features if _non_empty_str(f)]) < 2:
        raise EvidenceRejected("main_screen_features_insufficient")

    pixel_checks = data.get("pixel_checks")
    if not isinstance(pixel_checks, dict) or not pixel_checks:
        raise EvidenceRejected("pixel_checks_missing")
    for key, spec in pixel_checks.items():
        if not isinstance(key, str) or "," not in key:
            raise EvidenceRejected("pixel_check_key_invalid")
        try:
            px, py = (float(v) for v in key.split(",", 1))
        except ValueError:
            raise EvidenceRejected("pixel_check_key_invalid") from None
        if not (0.0 <= px <= 1.0 and 0.0 <= py <= 1.0):
            raise EvidenceRejected("pixel_check_key_invalid")
        rgb = (spec or {}).get("rgb") if isinstance(spec, dict) else None
        if not (isinstance(rgb, list) and len(rgb) == 3
                and all(type(c) is int and 0 <= c <= 255 for c in rgb)):
            raise EvidenceRejected("pixel_check_rgb_invalid")

    # 覆盖率校验：运行时按 "%.4f,%.4f" 精确查表，缺键会静默恒为 None（永不放行）。
    for name in PLATFORMS:
        if _check_key(options[name]["selected_check_rel"]) not in pixel_checks:
            raise EvidenceRejected("pixel_check_missing:platform:" + name)
    if _check_key(agreement["checked_check_rel"]) not in pixel_checks:
        raise EvidenceRejected("pixel_check_missing:agreement")
    if _check_key(qr["visible_check_rel"]) not in pixel_checks:
        raise EvidenceRejected("pixel_check_missing:qr")

    source_checked = validate_source(data.get("source"), frame_path=frame_path)
    declared = data.get("sha256")
    if not _non_empty_str(declared):
        raise EvidenceRejected("evidence_sha256_missing")
    if declared != source_checked["frame_sha256"]:
        raise EvidenceRejected("evidence_sha256_mismatch")
    return {
        "verified": True,
        "version": EVIDENCE_VERSION,
        "platform_options": {
            name: {
                "click_rel": [float(v) for v in options[name]["click_rel"]],
                "selected_check": options[name]["selected_check"],
                "selected_check_rel": [float(v) for v in options[name]["selected_check_rel"]],
            }
            for name in PLATFORMS
        },
        "agreement": {
            "click_rel": [float(v) for v in agreement["click_rel"]],
            "checked_check": agreement["checked_check"],
            "checked_check_rel": [float(v) for v in agreement["checked_check_rel"]],
        },
        "qr": {"visible_check": qr["visible_check"],
               "visible_check_rel": [float(v) for v in qr["visible_check_rel"]]},
        "main_screen": {"features": [f for f in features if _non_empty_str(f)]},
        "pixel_checks": {k: dict(v) for k, v in pixel_checks.items()},
        "sha256": source_checked["frame_sha256"],
        "source": {
            "captured_at": data["source"]["captured_at"],
            "frame_sha256": source_checked["frame_sha256"],
            "frame_size": source_checked["frame_size"],
            "operator": data["source"]["operator"],
            "safety_confirmed": True,
        },
    }


def generate(payload, *, frame_path: Path | None, out_dir: Path) -> Path:
    """校验通过才写 game_login_evidence.json（0600），否则抛 EvidenceRejected。"""
    evidence = validate_evidence(payload, frame_path=frame_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / EVIDENCE_FILENAME
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(evidence, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(target)
    target.chmod(0o600)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成第二道游戏登录门 verified 证据（严格拒绝模式）")
    parser.add_argument("--input", required=True, help="人工填写的证据草案 JSON")
    parser.add_argument("--frame", required=True, help="来源真实帧文件（校验 sha256，不出库）")
    parser.add_argument("--out-dir", required=True, help="输出目录（写 .game_login_evidence.json）")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"REJECTED: input_unreadable ({exc})", file=sys.stderr)
        return 2
    try:
        path = generate(payload, frame_path=Path(args.frame), out_dir=Path(args.out_dir))
    except EvidenceRejected as exc:
        print(f"REJECTED: {exc.reason}", file=sys.stderr)
        return 3
    print(f"OK: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

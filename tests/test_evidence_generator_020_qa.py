"""QA 离线负控：verified 证据生成器的拒绝逻辑（不连真机、不采帧、不落二维码）。

所有帧均为 tmp_path 下的假字节，仅用于 sha256 比对；
真实证据只有在用户确认「游戏登录页无验证码/人机/安全验证」后才可生成。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GEN_PATH = ROOT / "tools" / "gen_game_login_evidence.py"

PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")


def _load_gen():
    spec = importlib.util.spec_from_file_location("qa_gen_evidence_020", str(GEN_PATH))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


gen = _load_gen()


@pytest.fixture()
def frame(tmp_path: Path) -> Path:
    path = tmp_path / "frame.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"qa-fake-frame-bytes")
    return path


def _draft(frame: Path) -> dict:
    import hashlib

    digest = hashlib.sha256(frame.read_bytes()).hexdigest()
    return {
        "verified": True,
        "version": gen.EVIDENCE_VERSION,
        "platform_options": {
            name: {
                "click_rel": [0.2 + 0.1 * i, 0.7],
                "selected_check": "selected-" + name,
                "selected_check_rel": [0.2 + 0.1 * i, 0.68],
            }
            for i, name in enumerate(PLATFORMS)
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked",
                      "checked_check_rel": [0.16, 0.84]},
        "qr": {"visible_check": "qr-visible", "visible_check_rel": [0.5, 0.5]},
        "main_screen": {"features": ["邮箱", "宝箱"]},
        "pixel_checks": {
            "0.1600,0.8600": {"rgb": [255, 255, 255]},
            "0.5000,0.5000": {"rgb": [0, 0, 0]},
            # 新契约（后端 4db4bf5）：必须覆盖运行时全部采样键
            "0.2000,0.6800": {"rgb": [1, 2, 3]},
            "0.3000,0.6800": {"rgb": [1, 2, 3]},
            "0.4000,0.6800": {"rgb": [1, 2, 3]},
            "0.5000,0.6800": {"rgb": [1, 2, 3]},
            "0.1600,0.8400": {"rgb": [1, 2, 3]},
        },
        "sha256": digest,
        "source": {
            "captured_at": "2026-12-23T00:00:00Z",
            "frame_sha256": digest,
            "frame_size": [1280, 577],
            "operator": "qa",
            "safety_confirmed": True,
        },
    }


def _assert_rejected(draft: dict, frame: Path, tmp_path: Path, reason_prefix: str) -> None:
    with pytest.raises(gen.EvidenceRejected) as exc:
        gen.generate(draft, frame_path=frame, out_dir=tmp_path / "out")
    assert exc.value.reason.startswith(reason_prefix), exc.value.reason
    assert not (tmp_path / "out" / gen.EVIDENCE_FILENAME).exists()


def test_generator_accepts_complete_draft(frame: Path, tmp_path: Path) -> None:
    target = gen.generate(_draft(frame), frame_path=frame, out_dir=tmp_path / "out")
    assert target.name == gen.EVIDENCE_FILENAME
    assert oct(target.stat().st_mode)[-3:] == "600"
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["verified"] is True and data["version"] == gen.EVIDENCE_VERSION
    assert set(data["platform_options"]) == set(PLATFORMS)
    # 生成器输出必须能被引擎读取端接受
    import sys

    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    from engine.game_login import evidence_status

    assert evidence_status(target.parent) == (True, "evidence_ready")


def test_rejects_candidate_unconfirmed_or_wrong_version(frame: Path, tmp_path: Path) -> None:
    draft = _draft(frame)
    draft["verified"] = "candidate"
    _assert_rejected(draft, frame, tmp_path, "verified_not_true")

    draft = _draft(frame)
    draft["verified"] = "true"
    _assert_rejected(draft, frame, tmp_path, "verified_not_true")

    draft = _draft(frame)
    draft["version"] = "game-login-evidence-v2"
    _assert_rejected(draft, frame, tmp_path, "version_mismatch")


def test_rejects_out_of_range_or_malformed_coordinates(frame: Path, tmp_path: Path) -> None:
    for bad in ([1.5, 0.5], [-0.1, 0.5], [0.5], [0.5, "0.6"], [True, 0.5]):
        draft = _draft(frame)
        draft["platform_options"]["android_qq"]["click_rel"] = bad
        _assert_rejected(draft, frame, tmp_path, "platform_click_rel_invalid")

    draft = _draft(frame)
    draft["agreement"]["click_rel"] = [0.16, 1.2]
    _assert_rejected(draft, frame, tmp_path, "agreement_click_rel_invalid")


def test_rejects_missing_platform_or_check_fields(frame: Path, tmp_path: Path) -> None:
    draft = _draft(frame)
    del draft["platform_options"]["ios_qq"]
    _assert_rejected(draft, frame, tmp_path, "platform_missing")

    draft = _draft(frame)
    draft["platform_options"]["ios_qq"]["selected_check"] = "  "
    _assert_rejected(draft, frame, tmp_path, "platform_selected_check_missing")

    draft = _draft(frame)
    draft["agreement"]["checked_check"] = ""
    _assert_rejected(draft, frame, tmp_path, "agreement_checked_check_missing")

    draft = _draft(frame)
    draft["qr"] = {}
    _assert_rejected(draft, frame, tmp_path, "qr_visible_check_missing")


def test_rejects_insufficient_main_screen_features(frame: Path, tmp_path: Path) -> None:
    draft = _draft(frame)
    draft["main_screen"]["features"] = ["邮箱"]
    _assert_rejected(draft, frame, tmp_path, "main_screen_features_insufficient")

    draft = _draft(frame)
    draft["main_screen"]["features"] = ["邮箱", "  "]
    _assert_rejected(draft, frame, tmp_path, "main_screen_features_insufficient")


def test_rejects_missing_pixel_checks_or_check_points(frame: Path, tmp_path: Path) -> None:
    draft = _draft(frame)
    del draft["platform_options"]["ios_wechat"]["selected_check_rel"]
    _assert_rejected(draft, frame, tmp_path, "platform_selected_check_rel_invalid")

    draft = _draft(frame)
    del draft["qr"]["visible_check_rel"]
    _assert_rejected(draft, frame, tmp_path, "qr_visible_check_rel_invalid")

    draft = _draft(frame)
    draft["pixel_checks"] = {}
    _assert_rejected(draft, frame, tmp_path, "pixel_checks_missing")

    draft = _draft(frame)
    draft["pixel_checks"]["0.1600,0.8600"] = {"rgb": [255, 255]}
    _assert_rejected(draft, frame, tmp_path, "pixel_check_rgb_invalid")

    draft = _draft(frame)
    draft["pixel_checks"]["1.5000,0.8600"] = {"rgb": [255, 255, 255]}
    _assert_rejected(draft, frame, tmp_path, "pixel_check_key_invalid")

    draft = _draft(frame)
    del draft["sha256"]
    _assert_rejected(draft, frame, tmp_path, "evidence_sha256_missing")

    draft = _draft(frame)
    draft["sha256"] = "d" * 64
    _assert_rejected(draft, frame, tmp_path, "evidence_sha256_mismatch")


def test_rejects_unconfirmed_security_stance(frame: Path, tmp_path: Path) -> None:
    draft = _draft(frame)
    draft["source"]["safety_confirmed"] = False
    _assert_rejected(draft, frame, tmp_path, "security_check_unconfirmed")


def test_rejects_missing_pixel_coverage_keys(frame: Path, tmp_path: Path) -> None:
    """后端 4db4bf5 新契约：pixel_checks 必须覆盖运行时全部采样键，缺一即拒。"""
    out = tmp_path / "out"

    def _reason(draft: dict) -> str:
        with pytest.raises(gen.EvidenceRejected) as exc:
            gen.generate(draft, frame_path=frame, out_dir=out)
        assert not (out / gen.EVIDENCE_FILENAME).exists()
        return exc.value.reason

    # 缺平台选中态采样键（android_wechat 的 selected_check_rel = [0.3, 0.68]）
    draft = _draft(frame)
    del draft["pixel_checks"]["0.3000,0.6800"]
    assert _reason(draft) == "pixel_check_missing:platform:android_wechat"

    # 缺协议勾选态采样键
    draft = _draft(frame)
    del draft["pixel_checks"]["0.1600,0.8400"]
    assert _reason(draft) == "pixel_check_missing:agreement"

    # 缺二维码可见性采样键
    draft = _draft(frame)
    del draft["pixel_checks"]["0.5000,0.5000"]
    assert _reason(draft) == "pixel_check_missing:qr"

    # 协议采样点整段缺失（更早的 schema 校验先拦住）
    draft = _draft(frame)
    del draft["agreement"]["checked_check_rel"]
    _assert_rejected(draft, frame, tmp_path, "agreement_checked_check_rel_invalid")

    draft = _draft(frame)
    del draft["source"]["safety_confirmed"]
    _assert_rejected(draft, frame, tmp_path, "security_check_unconfirmed")


def test_rejects_missing_source_or_hash_mismatch(frame: Path, tmp_path: Path) -> None:
    draft = _draft(frame)
    del draft["source"]
    _assert_rejected(draft, frame, tmp_path, "source_missing")

    draft = _draft(frame)
    del draft["source"]["operator"]
    _assert_rejected(draft, frame, tmp_path, "source_field_missing")

    draft = _draft(frame)
    draft["source"]["frame_size"] = [0, 577]
    _assert_rejected(draft, frame, tmp_path, "source_frame_size_invalid")

    draft = _draft(frame)
    draft["source"]["frame_sha256"] = "0" * 64
    _assert_rejected(draft, frame, tmp_path, "source_hash_mismatch")

    # 帧文件本身不存在
    _assert_rejected(draft, tmp_path / "nope.png", tmp_path, "source_frame_missing")


def test_generator_never_writes_on_reject(frame: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    draft = _draft(frame)
    draft["source"]["safety_confirmed"] = False
    with pytest.raises(gen.EvidenceRejected):
        gen.generate(draft, frame_path=frame, out_dir=out)
    assert out.is_dir() or not out.exists()
    assert not (out / gen.EVIDENCE_FILENAME).exists()
    assert not list(out.glob("*.tmp")) if out.exists() else True


def test_cli_rejects_without_writing(frame: Path, tmp_path: Path) -> None:
    draft_path = tmp_path / "draft.json"
    draft = _draft(frame)
    draft["source"]["safety_confirmed"] = False
    draft_path.write_text(json.dumps(draft), encoding="utf-8")
    rc = gen.main(["--input", str(draft_path), "--frame", str(frame),
                   "--out-dir", str(tmp_path / "out")])
    assert rc == 3
    assert not (tmp_path / "out" / gen.EVIDENCE_FILENAME).exists()

    draft_path.write_text("{not json", encoding="utf-8")
    assert gen.main(["--input", str(draft_path), "--frame", str(frame),
                     "--out-dir", str(tmp_path / "out")]) == 2

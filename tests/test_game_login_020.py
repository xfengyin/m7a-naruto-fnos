"""0.1.20 第二道游戏登录门纯状态/证据 fail-closed 单测。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.game_login import (
    PLATFORMS,
    StableScreenTracker,
    classify_screen,
    evidence_status,
    load_evidence,
)


def _evidence():
    return {
        "verified": True,
        "platform_options": {name: {"rel": [0.2, 0.7, 0.1, 0.05]} for name in PLATFORMS},
        "agreement": {"rel": [0.18, 0.84, 0.62, 0.035]},
    }


def test_missing_or_invalid_evidence_fails_closed(tmp_path: Path) -> None:
    assert load_evidence(tmp_path) is None
    assert evidence_status(tmp_path) == (False, "game_login_evidence_unavailable")
    (tmp_path / "game_login_evidence.json").write_text("{bad", encoding="utf-8")
    assert evidence_status(tmp_path) == (False, "game_login_evidence_unavailable")
    (tmp_path / "game_login_evidence.json").write_text(
        json.dumps({"platform_options": {"android_qq": {}}, "agreement": {}}), encoding="utf-8")
    assert evidence_status(tmp_path) == (False, "game_login_evidence_unavailable")
    candidate = _evidence()
    candidate.pop("verified")
    (tmp_path / "game_login_evidence.json").write_text(json.dumps(candidate), encoding="utf-8")
    assert evidence_status(tmp_path) == (False, "game_login_evidence_unavailable")
    (tmp_path / "game_login_evidence.json").write_text(json.dumps(_evidence()), encoding="utf-8")
    assert evidence_status(tmp_path) == (True, "evidence_ready")


def test_classify_screen_is_conservative() -> None:
    assert classify_screen(["邮箱", "宝箱", "签到"]) == "main_screen"
    assert classify_screen(["邮箱"]) == "unknown"
    assert classify_screen(["安全验证", "邮箱", "宝箱"]) == "security_check"
    assert classify_screen(["协议", "微信", "QQ"]) == "game_login_screen"
    assert classify_screen(["加载中"]) == "unknown"


def test_stable_screen_requires_multiple_frames_and_duration() -> None:
    tracker = StableScreenTracker(required_frames=3, min_seconds=1.5)
    assert tracker.feed("main_screen", 0.0) is False
    assert tracker.feed("main_screen", 0.5) is False
    assert tracker.feed("main_screen", 1.6) is True
    assert tracker.feed("unknown", 2.0) is False
    assert tracker.feed("main_screen", 2.1) is False
    assert tracker.feed("main_screen", 3.7) is False
    assert tracker.feed("main_screen", 4.0) is True

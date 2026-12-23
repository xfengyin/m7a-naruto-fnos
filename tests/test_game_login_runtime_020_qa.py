"""QA 独立离线负控：第二道游戏登录 fail-closed、稳定主界面与授权门槛。

不启动浏览器、不联网、不保存/解码二维码；仅验证 GameLoginRuntime 契约。
"""

from __future__ import annotations

import json
from pathlib import Path

from engine.game_login import (
    EVIDENCE_VERSION,
    PLATFORMS,
    GameLoginRuntime,
    StableScreenTracker,
    classify_screen,
    evidence_status,
    load_evidence,
)


def _evidence() -> dict:
    return {
        "verified": True,
        "version": EVIDENCE_VERSION,
        "platform_options": {
            name: {"click_rel": [0.2, 0.7], "selected_check": "selected-" + name,
                   "selected_check_rel": [0.2, 0.68]}
            for name in PLATFORMS
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked",
                      "checked_check_rel": [0.16, 0.84]},
        "qr": {"visible_check": "qr-visible", "visible_check_rel": [0.5, 0.5]},
        "main_screen": {"features": ["邮箱", "宝箱", "签到"]},
        "pixel_checks": {
            "0.1600,0.8600": {"rgb": [255, 255, 255]},
            "0.2000,0.6800": {"rgb": [1, 2, 3]},
            "0.1600,0.8400": {"rgb": [1, 2, 3]},
            "0.5000,0.5000": {"rgb": [1, 2, 3]},
        },
        "source": "qa-offline-fixture",
        "sha256": "a" * 64,
    }


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Driver:
    """只提供固定状态观测；没有任何二维码读写能力。"""

    def __init__(self, state: dict, *, use_main_after: int | None = None) -> None:
        self.state = state
        self.use_main_after = use_main_after
        self.calls = 0
        self.clicks: list[tuple[float, float]] = []

    def observe(self) -> dict:
        self.calls += 1
        if self.use_main_after is not None and self.calls >= self.use_main_after:
            return {"screen": "main_screen"}
        return dict(self.state)

    def click_rel(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


def test_evidence_schema_rejects_candidates_and_incomplete_items(tmp_path: Path) -> None:
    def write(obj: dict) -> None:
        (tmp_path / "game_login_evidence.json").write_text(json.dumps(obj), encoding="utf-8")

    candidate = _evidence()
    candidate["verified"] = "candidate"
    write(candidate)
    assert load_evidence(tmp_path) is None
    assert evidence_status(tmp_path) == (False, "game_login_evidence_unavailable")

    write({**_evidence(), "version": "wrong-version"})
    assert load_evidence(tmp_path) is None

    bad = _evidence()
    bad["platform_options"]["android_qq"]["click_rel"] = [1.5, 0.5]
    write(bad)
    assert load_evidence(tmp_path) is None

    bad = _evidence()
    del bad["platform_options"]["ios_qq"]
    write(bad)
    assert load_evidence(tmp_path) is None

    bad = _evidence()
    bad["agreement"]["checked_check"] = " "
    write(bad)
    assert load_evidence(tmp_path) is None

    bad = _evidence()
    bad["main_screen"]["features"] = ["邮箱"]
    write(bad)
    assert load_evidence(tmp_path) is None

    write(_evidence())
    assert evidence_status(tmp_path) == (True, "evidence_ready")


def test_unauthorized_and_unverified_platform_are_zero_click() -> None:
    ev = _evidence()
    clock = Clock()
    d = Driver({"screen": "game_login_screen", "platform_selected": None,
                "agreement_checked": False, "qr_visible": False})
    r = GameLoginRuntime(ev, d, platform="android_qq", authorized=False,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "game_login_not_authorized"
    assert d.clicks == [] and r["clicks"] == []

    d2 = Driver({"screen": "game_login_screen"})
    r = GameLoginRuntime(ev, d2, platform="windows_qq", authorized=True,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "game_login_platform_unverified"
    assert d2.clicks == []


def test_security_check_stops_before_any_click() -> None:
    clock = Clock()
    d = Driver({"screen": "security_check"})
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "security_check"
    assert d.clicks == []


def test_platform_not_selected_stops_after_single_click() -> None:
    clock = Clock()
    d = Driver({"screen": "game_login_screen", "platform_selected": None,
                "agreement_checked": False, "qr_visible": False})
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "platform_selection_unconfirmed"
    assert d.clicks == [(0.2, 0.7)] and r["clicks"] == ["platform:android_qq"]


def test_agreement_not_checked_stops_after_single_click() -> None:
    clock = Clock()
    d = Driver({"screen": "game_login_screen", "platform_selected": "android_qq",
                "agreement_checked": False, "qr_visible": False})
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "agreement_unchecked"
    assert d.clicks == [(0.16, 0.86)] and r["clicks"] == ["agreement"]


def test_unknown_screen_never_clicks() -> None:
    clock = Clock()
    d = Driver({"screen": "unknown"})
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, max_steps=3).run()
    assert r["ok"] is False and r["reason"] == "game_login_state_unknown"
    assert d.clicks == []


def test_qr_wait_timeout_never_clicks_and_never_reads_qr() -> None:
    clock = Clock()
    d = Driver({"screen": "game_login_screen", "platform_selected": "android_qq",
                "agreement_checked": True, "qr_visible": True})
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, scan_timeout=2.0,
                         poll_interval=0.5, max_steps=20).run()
    assert r["ok"] is False and r["reason"] == "game_login_scan_timeout"
    assert d.clicks == []


def test_single_main_frame_or_reset_does_not_advance() -> None:
    clock = Clock()
    d = Driver({"screen": "main_screen"})
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, max_steps=2).run()
    assert r["ok"] is False and d.clicks == []

    tracker = StableScreenTracker(required_frames=3, min_seconds=1.5)
    assert tracker.feed("main_screen", 0.0) is False
    assert tracker.feed("main_screen", 0.5) is False
    assert tracker.feed("main_screen", 1.0) is False  # 3 帧但时长不足
    assert tracker.feed("game_login_screen", 1.1) is False
    assert tracker.feed("main_screen", 1.2) is False  # 状态变化重置
    assert tracker.feed("main_screen", 1.8) is False
    assert tracker.feed("main_screen", 2.7) is True  # 3 帧且 >=1.5s


def test_task_ready_only_after_qr_then_stable_main() -> None:
    clock = Clock()
    d = Driver({"screen": "game_login_screen", "platform_selected": "android_qq",
                "agreement_checked": True, "qr_visible": True}, use_main_after=3)
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, max_steps=30).run()
    assert r["ok"] is True and r["stage"] == "task_ready"
    assert r["clicks"] == [] and d.clicks == []
    assert d.calls >= 5


def test_classify_screen_priority_and_single_feature_negative() -> None:
    assert classify_screen(["安全验证", "邮箱", "宝箱"]) == "security_check"
    assert classify_screen(["邮箱", "宝箱"]) == "main_screen"
    assert classify_screen(["邮箱"]) == "unknown"
    assert classify_screen(["协议", "iOS", "安卓"]) == "unknown"
    assert classify_screen(["协议", "微信", "QQ"]) == "game_login_screen"

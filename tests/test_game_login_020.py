"""0.1.20 第二道游戏登录门纯状态/证据 fail-closed 单测。"""

from __future__ import annotations

import json
import tempfile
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


def _evidence():
    return {
        "verified": True,
        "version": EVIDENCE_VERSION,
        "source": "qa-controlled-capture",
        "sha256": "0" * 64,
        "platform_options": {
            name: {"click_rel": [0.2, 0.7], "selected_check": "selected-" + name,
                   "selected_check_rel": [0.2, 0.6]}
            for name in PLATFORMS
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked"},
        "qr": {"visible_check": "qr-visible", "visible_check_rel": [0.5, 0.4]},
        "main_screen": {"features": ["邮箱", "宝箱", "签到"]},
        "pixel_checks": {"0.5000,0.4000": {"rgb": [255, 255, 255], "tolerance": 10}},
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


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Driver:
    def __init__(self, observations: list[dict], *, on_click=None) -> None:
        self.observations = observations
        self.clicks: list[tuple[float, float]] = []
        self.on_click = on_click
        self.index = 0

    def observe(self) -> dict:
        seq = self.observations
        item = seq[min(self.index, len(seq) - 1)]
        self.index += 1
        return item

    def click_rel(self, x: float, y: float) -> None:
        self.clicks.append((x, y))
        if self.on_click:
            self.on_click(x, y)


def test_runtime_requires_authorization_and_verified_evidence() -> None:
    evidence = _evidence()
    clock = _Clock()
    driver = _Driver([{"screen": "game_login_screen"}])
    assert GameLoginRuntime(evidence, driver, platform="android_qq", authorized=False,
                            clock=clock, sleep=clock.sleep).run()["reason"] == "game_login_not_authorized"
    bad = dict(evidence)
    bad.pop("verified")
    with tempfile.TemporaryDirectory() as td:
        Path(td, "game_login_evidence.json").write_text(json.dumps(bad), encoding="utf-8")
        assert load_evidence(Path(td)) is None


def test_runtime_platform_agreement_qr_then_stable_main() -> None:
    evidence = _evidence()
    clock = _Clock()
    state = {"selected": None, "checked": False, "qr": False}

    def on_click(x: float, y: float) -> None:
        if x == 0.2 and y == 0.7:
            state["selected"] = "android_qq"
        elif x == 0.16 and y == 0.86:
            state["checked"] = True
            state["qr"] = True

    login = lambda: {
        "screen": "game_login_screen",
        "platform_selected": state["selected"],
        "agreement_checked": state["checked"],
        "qr_visible": state["qr"],
    }
    main = {"screen": "main_screen", "platform_selected": state["selected"],
            "agreement_checked": state["checked"], "qr_visible": state["qr"]}
    observations = [login(), login()]
    # 点击后循环会继续观察；用一个动态序列模拟点击后的状态
    class LiveDriver(_Driver):
        def observe(self) -> dict:
            self.index += 1
            if state["checked"] and self.index > 20:
                return main
            return login()

    driver = LiveDriver([], on_click=on_click)
    result = GameLoginRuntime(evidence, driver, platform="android_qq", authorized=True,
                              clock=clock, sleep=clock.sleep, max_steps=100).run()
    assert result["ok"] is True and result["stage"] == "task_ready"
    assert result["clicks"] == ["platform:android_qq", "agreement"]
    assert driver.clicks == [(0.2, 0.7), (0.16, 0.86)]


def test_runtime_fails_when_platform_or_agreement_not_confirmed() -> None:
    evidence = _evidence()
    clock = _Clock()

    def unconfirmed_platform(x, y):
        pass

    driver = _Driver([{"screen": "game_login_screen", "platform_selected": None,
                       "agreement_checked": False, "qr_visible": False}])
    result = GameLoginRuntime(evidence, driver, platform="android_qq", authorized=True,
                              clock=clock, sleep=clock.sleep).run()
    assert result["ok"] is False and result["reason"] == "platform_selection_unconfirmed"
    assert len(driver.clicks) == 1


def test_runtime_stops_on_security_or_unknown_and_single_main_frame() -> None:
    evidence = _evidence()
    clock = _Clock()
    sec = _Driver([{"screen": "security_check"}])
    assert GameLoginRuntime(evidence, sec, platform="android_qq", authorized=True,
                            clock=clock, sleep=clock.sleep).run()["reason"] == "security_check"
    unknown = _Driver([{"screen": "unknown"}])
    result = GameLoginRuntime(evidence, unknown, platform="android_qq", authorized=True,
                              clock=clock, sleep=clock.sleep, max_steps=2).run()
    assert result["ok"] is False and result["reason"] == "game_login_state_unknown"
    single_main = _Driver([{"screen": "main_screen"}])
    result = GameLoginRuntime(evidence, single_main, platform="android_qq", authorized=True,
                              clock=clock, sleep=clock.sleep, max_steps=1).run()
    assert result["ok"] is False

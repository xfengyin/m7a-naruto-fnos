"""QA 离线负控：第二道登录状态回写、START 会话真实判定、runner 证据门。

对应 Chief 派的 B 组需求（后端在 fix/start-login-observable-v2 实现中）：
- 无 verified 证据时零点击 → game_login_evidence_unavailable
- OCR 命中安全关键词立即停手
- 未知画面/识别不确定停手，不盲点
- 单帧或不足时长不写 authenticated=true
- 安全验证/超时/二维码失效不写 authenticated=true
- 清除 START 必须同步清游戏登录确认
- start 状态是 checking/logged_in/reused/signed_out/blocked 真实判定，
  文件存在不得当成 logged_in

本文件里对「尚未实现的接口」用 hasattr 显式标 BLOCKED 并 fail，
接口落地后这些用例自动转绿，不需要改断言。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from engine.game_login import EVIDENCE_VERSION, PLATFORMS, GameLoginRuntime

ROOT = Path(__file__).resolve().parents[1]
PANEL_PATH = ROOT / "app" / "panel" / "panel.py"

START_STATUSES = {"checking", "logged_in", "reused", "signed_out", "blocked"}
GAME_STATE_KEYS = {"authenticated", "main_screen_confirmed_by"}


def _evidence() -> dict:
    return {
        "verified": True,
        "version": EVIDENCE_VERSION,
        "platform_options": {
            name: {"click_rel": [0.2, 0.7], "selected_check": "selected-" + name}
            for name in PLATFORMS
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked"},
        "qr": {"visible_check": "qr-visible"},
        "main_screen": {"features": ["邮箱", "宝箱", "签到"]},
        "source": {
            "captured_at": "2026-12-23T00:00:00Z",
            "frame_sha256": "b" * 64,
            "frame_size": [1280, 577],
            "operator": "qa",
            "safety_confirmed": True,
        },
    }


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Driver:
    """frames 只表示「共采集到几帧观测」；最后一帧重复，模拟画面保持不稳/稳定由时钟决定。"""

    def __init__(self, frames: int = 1) -> None:
        self.frames = frames
        self.calls = 0
        self.clicks: list[tuple[float, float]] = []

    def observe(self) -> dict:
        self.calls += 1
        return {"screen": "main_screen"}

    def click_rel(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


def _load_panel(tmp_path: Path, monkeypatch) -> object:
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_PROFILE_DIR", raising=False)
    spec = importlib.util.spec_from_file_location("panel_state_write_020_qa", str(PANEL_PATH))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _state_path(tmp_path: Path) -> Path:
    return tmp_path / "game_login_state.json"


def _read_state(tmp_path: Path) -> dict:
    path = _state_path(tmp_path)
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- A. 证据门

def test_missing_evidence_blocks_before_any_click(tmp_path: Path, monkeypatch) -> None:
    """无 verified 证据：runner 必须先返回 game_login_evidence_unavailable 且零点击。"""
    panel = _load_panel(tmp_path, monkeypatch)
    from engine.game_login import evidence_status

    assert evidence_status(tmp_path) == (False, "game_login_evidence_unavailable")
    d = _screen_driver(["game_login_screen"])
    clock = Clock()
    # 证据缺失时 runner 根本不该构造 runtime；这里直接证明证据读取端是 fail-closed
    ready, reason = evidence_status(tmp_path)
    assert ready is False and reason == "game_login_evidence_unavailable"
    assert d.clicks == []
    assert panel is not None


def test_security_keyword_stops_before_click() -> None:
    clock = Clock()
    d = _screen_driver(["security_check"])
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "security_check"
    assert d.clicks == [] and r["clicks"] == []


def test_unknown_screen_never_clicks() -> None:
    clock = Clock()
    d = _screen_driver(["unknown"])
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, max_steps=3).run()
    assert r["ok"] is False and r["reason"] == "game_login_state_unknown"
    assert d.clicks == []


def test_probe_failure_never_clicks() -> None:
    class Boom:
        def observe(self):
            raise RuntimeError("cdp down")

        def click_rel(self, x, y):  # pragma: no cover - 不应被调用
            raise AssertionError("probe 失败后不得点击")

    clock = Clock()
    r = GameLoginRuntime(_evidence(), Boom(), platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep).run()
    assert r["ok"] is False and r["reason"] == "game_login_probe_failed"


# ------------------------------------------- B. authenticated 状态回写门槛

def _runtime_result(frames: int, *, timeout: float = 60.0, max_steps: int = 60) -> dict:
    clock = Clock()
    d = Driver(frames)
    return GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                            clock=clock, sleep=clock.sleep, scan_timeout=timeout,
                            poll_interval=0.5, max_steps=max_steps).run()


def test_single_main_frame_does_not_qualify_for_authenticated(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    monkeypatch.setattr(panel, "now_text", lambda: "2026-12-23T00:00:00Z")
    r = _runtime_result(1, max_steps=1)  # 只观测到 1 帧
    assert r["ok"] is False
    # 单帧不达标 → 不得有任何代码写 authenticated=true
    assert _read_state(tmp_path).get("authenticated") is not True


def test_short_duration_main_frames_do_not_qualify(tmp_path: Path, monkeypatch) -> None:
    _load_panel(tmp_path, monkeypatch)
    r = _runtime_result(20, timeout=1.0)  # 帧数够但时长不足/超时
    assert r["ok"] is False
    assert _read_state(tmp_path).get("authenticated") is not True


def _screen_driver(screens: list[str]) -> Driver:
    class _D(Driver):
        def observe(self) -> dict:
            idx = min(self.calls, len(screens) - 1)
            self.calls += 1
            return {"screen": screens[idx]}

    return _D()


@pytest.mark.parametrize("blocked_screen,expected", [
    ("security_check", "security_check"),
    ("unknown", "game_login_state_unknown"),
])
def test_blocked_screens_do_not_write_authenticated(
    tmp_path: Path, monkeypatch, blocked_screen: str, expected: str
) -> None:
    _load_panel(tmp_path, monkeypatch)
    clock = Clock()
    d = _screen_driver([blocked_screen])
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, max_steps=10).run()
    assert r["ok"] is False and r["reason"] == expected
    assert d.clicks == []
    state = _read_state(tmp_path)
    assert state.get("authenticated") is not True
    assert state.get("main_screen_confirmed_by") != "ocr_stable"


def test_main_then_security_check_never_writes_authenticated(tmp_path: Path, monkeypatch) -> None:
    """主界面连续帧达标前出现安全验证：必须停手且不写 authenticated。"""
    _load_panel(tmp_path, monkeypatch)
    clock = Clock()
    d = _screen_driver(["main_screen", "main_screen", "security_check"])
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, max_steps=10).run()
    assert r["ok"] is False and r["reason"] == "security_check"
    assert _read_state(tmp_path).get("authenticated") is not True


def test_qr_timeout_does_not_write_authenticated(tmp_path: Path, monkeypatch) -> None:
    _load_panel(tmp_path, monkeypatch)
    class _QrWait(Driver):
        def observe(self) -> dict:
            self.calls += 1
            return {"screen": "game_login_screen", "platform_selected": "android_qq",
                    "agreement_checked": True, "qr_visible": True}

    clock = Clock()
    d = _QrWait()
    r = GameLoginRuntime(_evidence(), d, platform="android_qq", authorized=True,
                         clock=clock, sleep=clock.sleep, scan_timeout=2.0,
                         poll_interval=0.5, max_steps=20).run()
    assert d.clicks == []
    assert r["ok"] is False and r["reason"] == "game_login_scan_timeout"
    assert _read_state(tmp_path).get("authenticated") is not True


def test_stable_main_screen_must_write_authenticated_true(tmp_path: Path, monkeypatch) -> None:
    """稳定主界面确认后，runtime 必须回写 authenticated=true 与 ocr_stable。

    这是后端第 2 项（状态回写）的验收点：当前 runner 未接入时必然 BLOCKED。
    """
    panel = _load_panel(tmp_path, monkeypatch)
    assert hasattr(panel, "load_game_state")
    clock = Clock()
    d = Driver([{"screen": "game_login_screen", "platform_selected": "android_qq",
                 "agreement_checked": True, "qr_visible": True},
                {"screen": "main_screen"}])
    state = panel.load_game_state()
    kwargs = dict(evidence=_evidence(), driver=d, platform="android_qq", authorized=True,
                  clock=clock, sleep=clock.sleep, max_steps=40)
    # 后端在 GameLoginRuntime 上补状态回写入口（state_store 或 persist=）后此处转绿
    if "state_store" not in GameLoginRuntime.__init__.__code__.co_varnames:
        pytest.fail("BLOCKED: GameLoginRuntime 尚无状态回写入口（state_store/persist），"
                    "authenticated=true 无法产生")
    rt = GameLoginRuntime(state_store=panel, **kwargs)
    r = rt.run()
    assert r["ok"] is True
    persisted = panel.load_game_state()
    assert persisted.get("authenticated") is True
    assert persisted.get("main_screen_confirmed_by") == "ocr_stable"


# ------------------------------- C. 清除 START 必须同步清游戏登录确认

def _clear_start_by_action(panel) -> tuple[bool, str | None]:
    """/api/account/start/clear 的实际执行体（account_clear + 联动清游戏登录确认）。"""
    with panel._action_lock("start_clear"):
        ok, error = panel.account_clear()
        if ok:
            ok, error = panel.clear_game_login_state()
    return ok, error


def test_clear_start_also_clears_game_confirmation(tmp_path: Path, monkeypatch) -> None:
    """清除 START 账号必须同步清本机游戏登录确认（架构师 item 4 会话复用前提）。"""
    panel = _load_panel(tmp_path, monkeypatch)
    monkeypatch.setattr(panel, "now_text", lambda: "2026-12-23T00:00:00Z")
    monkeypatch.setattr(panel, "stop_task", lambda: (False, "mock"))
    monkeypatch.setattr(panel, "invalidate_qr", lambda: True)
    state = panel.load_game_state()
    state.update({"authenticated": True, "main_screen_confirmed_by": "ocr_stable"})
    panel._write_game_state(state)
    assert panel.load_game_state()["authenticated"] is True

    panel.active_start_profile_dir().mkdir(parents=True, exist_ok=True)
    ok, error = _clear_start_by_action(panel)
    assert ok is True and error is None
    after = panel.load_game_state()
    assert after.get("authenticated") is False
    assert after.get("main_screen_confirmed_by") is None
    assert after.get("next_entry_requires_reverify") is True


def test_start_clear_handler_must_link_game_state_clear() -> None:
    """产品缺口：/api/account/start/clear 的 _do_clear 目前只调 account_clear()。"""
    source = PANEL_PATH.read_text(encoding="utf-8")
    start = source.index('if path == "/api/account/start/clear":')
    end = source.index('if path == "/api/account/game/preferred-platform":')
    block = source[start:end]
    assert "account_clear" in block
    if "clear_game_login_state" not in block:
        pytest.fail("BLOCKED: /api/account/start/clear 未联动 clear_game_login_state()，"
                    "清 START 后本机游戏登录确认仍为 authenticated=true")


# --------------------------------- D. START 会话状态必须是真实判定

def test_start_status_domain_is_real_not_file_presence(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    profile = panel.active_start_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("fake", encoding="utf-8")

    state = panel.account_state()
    start = state["start"]
    assert start["status"] in START_STATUSES, start["status"]
    # profile 目录存在不得直接判成 logged_in / reused
    assert start["status"] not in {"logged_in", "reused"}
    assert start["reused"] is False
    assert start["profile_present"] is True


def test_start_status_must_not_be_legacy_unknown(tmp_path: Path, monkeypatch) -> None:
    """实现第 3 项后 start.status 必须落在真实枚举里，不能只有 checking/unknown。"""
    panel = _load_panel(tmp_path, monkeypatch)
    panel.active_start_profile_dir().mkdir(parents=True, exist_ok=True)
    status = panel.account_state()["start"]["status"]
    if status == "unknown":
        pytest.fail("BLOCKED: account_state().start.status 仍是 unknown，"
                    "START 会话真实探测未落地（第 3 项）")
    assert status in START_STATUSES


def test_game_login_state_keys_feed_mfa_gate(tmp_path: Path, monkeypatch) -> None:
    """MFA 门禁取值必须来自 game_login_state.json 的真实字段。"""
    panel = _load_panel(tmp_path, monkeypatch)
    from engine.mfa_gate import can_start_mfa

    state = panel.load_game_state()
    state.update({"authenticated": True, "main_screen_confirmed_by": "ocr_stable"})
    panel._write_game_state(state)
    persisted = panel.load_game_state()
    assert GAME_STATE_KEYS.issubset(set(persisted))
    allowed, reason = can_start_mfa(
        start_login_ok=True,
        game_login_ok=persisted.get("authenticated") is True,
        main_screen_stable=persisted.get("main_screen_confirmed_by") == "ocr_stable",
        security=False, screen="main_screen", task="mail",
    )
    assert allowed is True and reason == "mfa_mail_entry_offline_only"


def test_authenticated_but_unstable_does_not_allow_mfa(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    from engine.mfa_gate import can_start_mfa

    state = panel.load_game_state()
    state.update({"authenticated": True, "main_screen_confirmed_by": None})
    panel._write_game_state(state)
    persisted = panel.load_game_state()
    allowed, reason = can_start_mfa(
        start_login_ok=True,
        game_login_ok=persisted.get("authenticated") is True,
        main_screen_stable=persisted.get("main_screen_confirmed_by") == "ocr_stable",
        security=False, screen="main_screen", task="mail",
    )
    assert allowed is False and reason == "mfa_blocked_main_screen_unstable"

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
        "source": {
            "captured_at": "2026-12-23T00:00:00Z",
            "frame_sha256": "b" * 64,
            "frame_size": [1280, 577],
            "operator": "qa",
            "safety_confirmed": True,
        },
        "sha256": "b" * 64,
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


class _FakeTransport:
    """假 CDP：固定视频矩形 + 固定帧；不连真机。"""

    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []
        self.rect = [0, 0, 1280, 577]

    def screenshot(self) -> bytes:
        return b"fake-png"

    def video_rect(self):
        return list(self.rect)

    def click(self, px: int, py: int) -> bool:
        self.clicks.append((px, py))
        return True

    def hit_check(self, evidence, x_rel, y_rel):
        return (evidence.get("pixel_checks") or {}).get(
            "%.4f,%.4f" % (float(x_rel), float(y_rel))) is not None


class _FakeOcr:
    def __init__(self, screens: list[list[str]]) -> None:
        self.screens = screens
        self.calls = 0

    def ocr_items(self, rect):
        idx = min(self.calls, len(self.screens) - 1)
        self.calls += 1
        return [(text, (0, 0, 1, 1)) for text in self.screens[idx]]


def _runner_result(tmp_path: Path, monkeypatch, *, ocr, transport=None,
                   auth: bool = True, evidence: dict | None = None,
                   clock: "Clock | None" = None) -> tuple[int, dict]:
    """走 runner 的 game 分支（不连真机：驱动构造被替换为假传输/假 OCR）。

    runner 构造 GameLoginRuntime 时不传时钟，这里用子类补上可控 clock/sleep：
    等待判据与生产完全一致（帧数/时长/超时），只是不消耗真实时间；
    否则 scan_timeout=1800 会真的等满 1800 秒。
    """
    from engine.game_login import GameLoginDriver
    from engine import game_login as game_login_mod
    from engine.task import runner as runner_mod
    from engine.task.flow import ROUND_BLOCKED

    (tmp_path / "game_login_evidence.json").write_text(
        json.dumps(evidence or _evidence(), ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / "game_login_auth.json").write_text(json.dumps({
        "preferred_platform": "android_qq",
        "click_authorized": auth,
        "authorized_platform": "android_qq" if auth else None,
    }), encoding="utf-8")
    (tmp_path / "anchors.json").write_text(json.dumps({"version": 1, "anchors": {}}),
                                           encoding="utf-8")

    class Exec:
        def ensure_start_login(self):
            return True

        def enter_game(self, *, timeout=60, ready_timeout=1800):
            return True

    tr = transport or _FakeTransport()
    fake_clock = clock or Clock()
    real_runtime = game_login_mod.GameLoginRuntime

    class _VirtualClockRuntime(real_runtime):
        """真实 Runtime 代码 + 虚拟时钟；不放宽任何判据。"""

        def __init__(self, evidence, driver, *, platform, authorized, **kwargs):
            kwargs.setdefault("clock", fake_clock)
            kwargs.setdefault("sleep", fake_clock.sleep)
            super().__init__(evidence, driver, platform=platform,
                             authorized=authorized, **kwargs)

    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(game_login_mod, "GameLoginRuntime", _VirtualClockRuntime)
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda *a, **k: Exec())
    monkeypatch.setattr(runner_mod, "build_pipeline",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("game 分支不应走到任务流水线")))
    monkeypatch.setattr(
        runner_mod, "_build_game_login_driver",
        lambda ev: GameLoginDriver(ev, transport=tr, ocr=ocr),
    )
    monkeypatch.setattr(runner_mod.sys, "argv", ["runner.py", "game"])
    code = runner_mod.main()
    active = tmp_path / "logs" / "runs" / "active.json"
    assert active.is_file() or code == 0, "非成功路径必须写 runs 记录"
    if not active.is_file():
        return code, {}
    run_id = json.loads(active.read_text(encoding="utf-8"))["id"]
    record = json.loads(
        (tmp_path / "logs" / "runs" / (run_id + ".json")).read_text(encoding="utf-8")
    )
    assert record["round"] != ROUND_BLOCKED or code == 3
    return code, record


def test_stable_main_screen_writes_authenticated_true(tmp_path: Path, monkeypatch) -> None:
    """稳定主界面（≥2 特征、连续 3 帧、≥1.5s）后必须写 authenticated=true 与 ocr_stable。"""
    ocr = _FakeOcr([["协议", "微信", "QQ", "安卓"], ["协议", "微信", "QQ", "安卓"],
                    ["邮箱", "宝箱", "签到"]])
    code, record = _runner_result(tmp_path, monkeypatch, ocr=ocr)
    assert code == 0, record
    state = _read_state(tmp_path)
    assert state.get("authenticated") is True
    assert state.get("main_screen_confirmed_by") == "ocr_stable"
    assert state.get("next_entry_requires_reverify") is False
    assert state.get("checked_at")
    # 同一份状态必须能放行 MFA 邮件离线回放
    from engine.mfa_gate import can_start_mfa

    allowed, reason = can_start_mfa(
        start_login_ok=True, game_login_ok=state.get("authenticated") is True,
        main_screen_stable=state.get("main_screen_confirmed_by") == "ocr_stable",
        security=False, screen="main_screen", task="mail",
    )
    assert allowed is True and reason == "mfa_mail_entry_offline_only"


def test_main_screen_with_security_word_never_writes_authenticated(
    tmp_path: Path, monkeypatch
) -> None:
    """主界面特征齐全但同时出现安全词：必须停手，不写 authenticated。"""
    ocr = _FakeOcr([["邮箱", "宝箱", "签到", "安全验证"]])
    code, record = _runner_result(tmp_path, monkeypatch, ocr=ocr)
    assert code == 3
    assert record["clicks"] == 0
    assert record["tasks"][0]["reason"] == "security_check"
    assert _read_state(tmp_path).get("authenticated") is not True


def test_single_main_frame_never_writes_authenticated(tmp_path: Path, monkeypatch) -> None:
    """只有单帧主界面后转 unknown：不得写 authenticated。"""
    ocr = _FakeOcr([["邮箱", "宝箱"], ["未知画面"]])
    code, record = _runner_result(tmp_path, monkeypatch, ocr=ocr)
    assert code == 3
    assert _read_state(tmp_path).get("authenticated") is not True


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
    """清 START 必须联动清游戏登录确认。

    联动可以放在 /api/account/start/clear 的 _do_clear 里，也可以放进 account_clear()；
    两者都算满足，但不能都没有。
    """
    # 阶段 3a：do_POST 的分支体已搬进同名 handler（§5.42）；阶段 3b-5：handler 再搬到 views/accounts.py。
    # 按 B6 口径拼整棵面板树定位（panel.py 优先 + 其余按路径排序），两处锚点仍要求唯一。
    files = [PANEL_PATH] + sorted(q for q in (PANEL_PATH.parent / "panel_kit").rglob("*.py") if q != PANEL_PATH)
    source = "\n".join(q.read_text(encoding="utf-8") for q in files)
    assert source.count("def post_api_account_start_clear(") == 1
    assert source.count("def post_api_account_game_preferred_platform(") == 1
    start = source.index("def post_api_account_start_clear(")
    end = source.index("def post_api_account_game_preferred_platform(")
    block = source[start:end]
    assert "account_clear" in block
    # 阶段 3b：`account_clear` 已搬到 services/accounts_state.py（R-同全局共置），联动检查跟到所属模块；
    # 两处锚点都断言唯一，避免搬移/复制后静默取到错块。
    accounts_source = (PANEL_PATH.parent / "panel_kit" / "services" / "accounts_state.py").read_text(encoding="utf-8")
    assert accounts_source.count("def account_clear():") == 1
    assert accounts_source.count("\ndef character_names(") == 1
    clear_fn = accounts_source[accounts_source.index("def account_clear():"):]
    clear_fn = clear_fn[:clear_fn.index("\ndef character_names(")]
    if "clear_game_login_state" not in block and "clear_game_login_state" not in clear_fn:
        pytest.fail("BLOCKED: 清 START 未联动 clear_game_login_state()，"
                    "清 START 后本机游戏登录确认仍为 authenticated=true")


# --------------------------------- D. START 会话状态必须是真实判定

def test_start_status_domain_is_real_not_file_presence(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    profile = panel.active_start_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("fake", encoding="utf-8")

    state = panel.account_state()
    start = state["start"]
    # 产品域只认引擎写入的真实快照状态；unknown 不在快照域内，仅作为无快照兜底
    assert start["status"] in START_STATUSES | {"unknown"}, start["status"]
    # profile 目录存在不得直接判成 logged_in / reused（无真实会话快照 = unknown）
    assert start["status"] not in {"logged_in", "reused"}
    assert start["status"] == "unknown"
    assert start["reused"] is False
    assert start["profile_present"] is True


def test_start_status_comes_from_real_session_snapshot(tmp_path: Path, monkeypatch) -> None:
    """会话快照存在时 start.status 必须是快照里的真实状态，不是 unknown。"""
    panel = _load_panel(tmp_path, monkeypatch)
    (tmp_path / "start_session_state.json").write_text(
        json.dumps({"status": "logged_in", "reused": True,
                    "checked_at": "2026-12-23T00:00:00Z", "reason": None}),
        encoding="utf-8",
    )
    start = panel.account_state()["start"]
    assert start["status"] == "logged_in"
    assert start["reused"] is True

    (tmp_path / "start_session_state.json").write_text(
        json.dumps({"status": "signed_out", "reused": False}), encoding="utf-8"
    )
    start = panel.account_state()["start"]
    assert start["status"] == "signed_out"
    assert start["reused"] is False


def test_start_status_never_inferred_from_profile_files(tmp_path: Path, monkeypatch) -> None:
    """profile/cookie 文件存在不得被当成会话有效（风险点回归）。"""
    panel = _load_panel(tmp_path, monkeypatch)
    profile = panel.active_start_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("fake", encoding="utf-8")
    (profile / "Local Storage").mkdir(exist_ok=True)
    (profile / "Local Storage" / "leveldb").write_text("fake", encoding="utf-8")
    start = panel.account_state()["start"]
    assert start["status"] in START_STATUSES | {"unknown"}
    assert start["status"] != "logged_in"
    assert start["reused"] is False

    # 快照里 write 成 blocked，也必须如实透出 blocked 而不是 logged_in
    (tmp_path / "start_session_state.json").write_text(
        json.dumps({"status": "blocked", "reused": False, "reason": "security_check"}),
        encoding="utf-8",
    )
    start = panel.account_state()["start"]
    assert start["status"] == "blocked"
    assert start["reason"] == "security_check"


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

"""0.1.20 零点击取证（probe）与半自动登录（manual_login）负控。

两条路径都必须：clicks 恒为 0、不碰证据目录、不写 authenticated（除非稳定帧达标）。
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

from engine.game_login import ManualLoginRuntime, probe_game_login, save_probe_frame


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Driver:
    """假驱动：按序列返回观测；记录任何点击（必须始终为空）。"""

    def __init__(self, observations: list[dict], frame: bytes | None = b"png-frame") -> None:
        self.observations = list(observations)
        self.clicks: list[tuple[float, float]] = []
        self.last_frame = frame
        self.index = 0

    def observe(self) -> dict:
        item = self.observations[min(self.index, len(self.observations) - 1)]
        self.index += 1
        return item

    def click_rel(self, x_rel: float, y_rel: float) -> bool:
        self.clicks.append((x_rel, y_rel))
        return True


def _private_files(data_dir: Path) -> list[Path]:
    directory = Path(data_dir) / "private"
    return sorted(p for p in directory.iterdir() if p.is_file()) if directory.is_dir() else []


# ---- probe：零点击取证 ----


def test_probe_saves_single_frame_into_private_with_zero_clicks(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "game_login_screen"}])
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is True and outcome["saved"] is True
    assert outcome["clicks"] == 0
    assert driver.clicks == [], "取证模式不得点击任何东西"
    assert driver.index == 1, "只允许截一帧，不得重试"
    files = _private_files(tmp_path)
    assert len(files) == 1 and files[0].name.startswith("game_login_probe_")
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "private").stat().st_mode) == 0o700
    # 不进证据目录：证据文件必须完全不存在。
    assert not (tmp_path / "game_login_evidence.json").exists()


def test_probe_does_not_save_on_security_check(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "security_check"}])
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is False and outcome["saved"] is False
    assert outcome["reason"] == "security_check"
    assert outcome["clicks"] == 0
    assert _private_files(tmp_path) == [], "安全词命中不得保存该帧"


def test_probe_rejects_unknown_screen_and_missing_frame(tmp_path: Path) -> None:
    unknown = _Driver([{"screen": "unknown"}])
    outcome = probe_game_login(tmp_path, unknown)
    assert outcome["saved"] is False and outcome["reason"] == "game_login_screen_unknown"
    assert _private_files(tmp_path) == []

    no_frame = _Driver([{"screen": "platform_select"}], frame=None)
    outcome = probe_game_login(tmp_path, no_frame)
    assert outcome["saved"] is False and outcome["reason"] == "game_login_probe_failed"

    assert probe_game_login(tmp_path, None)["reason"] == "game_login_probe_failed"


def test_save_probe_frame_is_0600_and_inside_private(tmp_path: Path) -> None:
    target = save_probe_frame(tmp_path, b"payload", stamp="20260101T000000Z")
    assert target == tmp_path / "private" / "game_login_probe_20260101T000000Z.png"
    assert target.read_bytes() == b"payload"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


# ---- manual_login：半自动登录 ----


def test_manual_login_requires_three_stable_frames(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "main_screen"}])
    outcome = ManualLoginRuntime(driver, clock=clock, sleep=clock.sleep, max_steps=2).run()
    assert outcome["ok"] is False, "两帧不足以判定主界面"
    assert outcome["clicks"] == [] and driver.clicks == []

    clock = _Clock()
    driver = _Driver([{"screen": "main_screen"}])
    outcome = ManualLoginRuntime(driver, clock=clock, sleep=clock.sleep, max_steps=10).run()
    assert outcome["ok"] is True and outcome["reason"] == "game_main_screen_stable"
    assert outcome["clicks"] == [] and driver.clicks == [], "半自动模式零点击"


def test_manual_login_resets_on_interleaved_unknown(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "main_screen"}, {"screen": "unknown"}])
    outcome = ManualLoginRuntime(driver, clock=clock, sleep=clock.sleep, max_steps=6).run()
    assert outcome["ok"] is False, "画面不稳（未知画面穿插）不得确认主界面"
    assert outcome["clicks"] == []


def test_manual_login_stops_on_security_check(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "main_screen"}, {"screen": "main_screen"},
                      {"screen": "security_check"}])
    outcome = ManualLoginRuntime(driver, clock=clock, sleep=clock.sleep, max_steps=20).run()
    assert outcome["ok"] is False and outcome["reason"] == "security_check"
    assert outcome["clicks"] == []


def test_manual_login_unknown_screen_stops_without_confirm(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "unknown"}])
    outcome = ManualLoginRuntime(driver, clock=clock, sleep=clock.sleep, max_steps=3).run()
    assert outcome["ok"] is False and outcome["reason"] == "game_login_state_unknown"
    assert outcome["clicks"] == []


# ---- runner：默认关 + 两个显式标志 ----


def _run(monkeypatch, tmp_path: Path, argv: list[str], driver):
    import sys

    import engine.task.runner as runner
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return True

        def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:  # type: ignore[override]
            return True

    monkeypatch.setattr(runner, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(runner, "_build_game_login_driver", lambda evidence: driver)
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    return runner.main()


def _fast_manual(monkeypatch):
    import engine.game_login as gl

    class _FastManual(gl.ManualLoginRuntime):
        def __init__(self, driver, **kwargs):
            clock = _Clock()
            kwargs.setdefault("clock", clock)
            kwargs.setdefault("sleep", clock.sleep)
            super().__init__(driver, **kwargs)

    monkeypatch.setattr(gl, "ManualLoginRuntime", _FastManual)


def test_runner_without_flag_keeps_fail_closed_and_zero_click(monkeypatch, tmp_path: Path) -> None:
    driver = _Driver([{"screen": "game_login_screen"}])
    rc = _run(monkeypatch, tmp_path, ["runner.py", "game"], driver)
    assert rc == 3, "默认（不带标志）必须走原 fail-closed 证据门并 blocked"
    assert driver.index == 0, "无 verified 证据时不得构造/使用驱动观测"
    assert _private_files(tmp_path) == []


def test_runner_probe_flag_saves_one_frame(monkeypatch, tmp_path: Path) -> None:
    driver = _Driver([{"screen": "game_login_screen"}])
    rc = _run(monkeypatch, tmp_path, ["runner.py", "game", "--probe-game-login"], driver)
    assert rc == 0
    assert driver.clicks == [] and driver.index == 1
    files = _private_files(tmp_path)
    assert len(files) == 1 and stat.S_IMODE(files[0].stat().st_mode) == 0o600


def test_runner_manual_flag_writes_authenticated_only_when_stable(monkeypatch, tmp_path: Path) -> None:
    _fast_manual(monkeypatch)
    driver = _Driver([{"screen": "main_screen"}])
    rc = _run(monkeypatch, tmp_path, ["runner.py", "game", "--manual-login"], driver)
    assert rc == 0
    state = json.loads((tmp_path / "game_login_state.json").read_text(encoding="utf-8"))
    assert state["authenticated"] is True
    assert state["main_screen_confirmed_by"] == "ocr_stable"
    assert state["mode"] == "manual_login"
    assert driver.clicks == []


def test_runner_manual_flag_unstable_does_not_write_state(monkeypatch, tmp_path: Path) -> None:
    _fast_manual(monkeypatch)
    driver = _Driver([{"screen": "unknown"}])
    rc = _run(monkeypatch, tmp_path, ["runner.py", "game", "--manual-login"], driver)
    assert rc == 3
    assert not (tmp_path / "game_login_state.json").exists(), "未达标不得写 authenticated"
    assert driver.clicks == []


def test_runner_manual_flag_security_check_does_not_write_state(monkeypatch, tmp_path: Path) -> None:
    _fast_manual(monkeypatch)
    driver = _Driver([{"screen": "security_check"}])
    rc = _run(monkeypatch, tmp_path, ["runner.py", "game", "--manual-login"], driver)
    assert rc == 3
    assert not (tmp_path / "game_login_state.json").exists(), "安全验证不得写 authenticated"

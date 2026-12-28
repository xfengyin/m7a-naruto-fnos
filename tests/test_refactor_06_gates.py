"""阶段 0 · 切片 0.6 面板特征：S15（request_id 重放）与 S11–S13（登录模式 / 门禁）。

入口均为公开入口：fk.PanelServer HTTP 请求、engine.task.runner.main()、engine.mfa_gate.can_start_mfa()、
engine.game_login.probe_game_login() / ManualLoginRuntime.run()；断言只看外部可观察行为。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

import fake_clock
import freeze_kit as fk
import panel_char_kit as pk
from engine import game_login
from engine.mfa_gate import can_start_mfa
from engine.task import runner as runner_mod
from engine.task.executor import NoopExecutor

RUN_ID = "20261228-090000"


# ---------------------------------------------------------------- S15

def test_s15_write_request_id_replay_status_shape_and_0600_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S15：同 request_id 重放 → 首次/重放状态码、idempotent_replay 标志、write_requests.json 0600。"""
    panel = pk.make_panel(tmp_path, monkeypatch)
    pk.set_password(panel)
    stubs = fk.install(panel, monkeypatch, **{
        "prelogin": lambda: (True, None),
    })
    auth = pk.auth_headers(panel)
    payload = {"mode": "login", "request_id": "qa-s15-replay"}
    with fk.PanelServer(panel) as server:
        status1, _, body1 = server.request("POST", "/api/account/start/login", json.dumps(payload),
                                           {**auth, "Content-Type": "application/json"})
        status2, _, body2 = server.request("POST", "/api/account/start/login", json.dumps(payload),
                                           {**auth, "Content-Type": "application/json"})
        # 负载不同 → 409
        status3, _, body3 = server.request("POST", "/api/account/start/login",
                                           json.dumps({**payload, "mode": "relogin"}),
                                           {**auth, "Content-Type": "application/json"})
    j1, j2, j3 = json.loads(body1), json.loads(body2), json.loads(body3)
    assert status1 == status2 == 200
    assert j1 == {"ok": True}
    assert j2 == {"ok": True, "idempotent_replay": True}
    assert (status3, j3) == (409, {"ok": False, "error": "request_id_payload_mismatch"})
    assert stubs["prelogin"].call_count == 1                 # 重放未重复执行业务动作
    log_path = panel.DATA / "write_requests.json"
    assert log_path.is_file() and log_path.stat().st_mode & 0o777 == 0o600
    log = json.loads(log_path.read_text(encoding="utf-8"))
    assert log["qa-s15-replay"]["action"] == "start_login"
    assert log["qa-s15-replay"]["status"] == 200


# ---------------------------------------------------------------- S11–S13

class _GameReadyExecutor(NoopExecutor):
    """占位执行器 + 登录闸/进游戏已就绪（不碰真实浏览器，供登录模式/门禁用例走公开入口）。"""

    def ensure_start_login(self, **kwargs: Any) -> bool:
        return True

    def enter_game(self, **kwargs: Any) -> bool:
        return True


class _ProbeDriver:
    def __init__(self, obs: dict[str, Any], frame: bytes = b"") -> None:
        self.obs = obs
        self.last_frame = frame
        self.clicks = 0

    def observe(self) -> dict[str, Any]:
        return self.obs

    def click_rel(self, *args: Any) -> bool:
        self.clicks += 1
        return True


def test_s11_probe_game_login_unknown_screen_zero_clicks_no_authenticated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S11：--probe-game-login 命中未知画面 → 零点击、probe_path=None、不写 authenticated、退出码 3。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_EXECUTOR", raising=False)
    fake_clock.install(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["runner.py", "game", "--probe-game-login"])
    driver = _ProbeDriver({"screen": "unknown_screen"}, b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: _GameReadyExecutor())
    monkeypatch.setattr(runner_mod, "_build_game_login_driver", lambda evidence: driver)
    rc = runner_mod.main()
    assert rc == 3
    assert driver.clicks == 0
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["login_mode"] == "probe"
    assert record["clicks"] == 0
    assert record["probe_path"] is None
    assert record["tasks"] == [{"task": "game", "status": "blocked",
                                "phase": "game_login_probe", "reason": "game_login_screen_unknown"}]
    assert not (tmp_path / "game_login_state.json").exists()
    assert list((tmp_path / "private").glob("*.png")) == [] if (tmp_path / "private").exists() else True


def test_s11_probe_game_login_known_screen_saves_frame(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """S11 正控：已知画面 → 零点击、落 0600 单帧、probe_path 指向 private/。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_EXECUTOR", raising=False)
    fake_clock.install(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["runner.py", "game", "--probe-game-login"])
    driver = _ProbeDriver({"screen": "platform_select"}, b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: _GameReadyExecutor())
    monkeypatch.setattr(runner_mod, "_build_game_login_driver", lambda evidence: driver)
    assert runner_mod.main() == 0
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["round"] == "succeeded" and record["clicks"] == 0
    assert record["probe_path"] and Path(record["probe_path"]).is_file()
    assert Path(record["probe_path"]).stat().st_mode & 0o777 == 0o600
    assert driver.clicks == 0


def test_s12_manual_login_three_stable_frames_writes_state(tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """S12：--manual-login 三帧稳定 → login_mode=manual、clicks=0、写 authenticated=true。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_EXECUTOR", raising=False)
    fake_clock.install(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["runner.py", "game", "--manual-login"])
    driver = _ProbeDriver({"screen": "main_screen"})
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: _GameReadyExecutor())
    monkeypatch.setattr(runner_mod, "_build_game_login_driver", lambda evidence: driver)
    clock = fake_clock.Clock(monkeypatch, fake_clock.EPOCH)

    def fast_sleep(sec: float) -> None:
        clock.sleep(max(sec, 0.6))

    monkeypatch.setattr(game_login.time, "sleep", fast_sleep)
    assert runner_mod.main() == 0
    assert driver.clicks == 0
    state = json.loads((tmp_path / "game_login_state.json").read_text(encoding="utf-8"))
    assert state["authenticated"] is True
    assert state["mode"] == "manual_login"
    assert state["main_screen_confirmed_by"] == "ocr_stable"
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["login_mode"] == "manual" and record["clicks"] == 0
    assert record["round"] == "succeeded"


def test_s13_second_gate_without_verified_evidence_is_zero_click_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S13：第二道门无 verified 证据 → 零点击、reason=game_login_evidence_unavailable、不写 authenticated。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_EXECUTOR", raising=False)
    fake_clock.install(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["runner.py", "game"])
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: _GameReadyExecutor())
    rc = runner_mod.main()
    out = capsys.readouterr().out
    assert rc == 3
    assert "BLOCKED: 游戏内登录门未通过 reason=game_login_evidence_unavailable" in out
    assert not (tmp_path / "game_login_state.json").exists()
    assert can_start_mfa(start_login_ok=True, game_login_ok=False, main_screen_stable=True,
                         security=False, screen="main_screen", task="main") == (False, "mfa_blocked_game_login")

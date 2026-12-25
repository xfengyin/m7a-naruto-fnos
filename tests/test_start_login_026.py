"""0.1.26 第一道 START 登录闸：顶部登录入口 + OAuth 刚出现竞态 + login_mode 实际模式。

- 当前详情页顶部 `div.login-btn`（无 `#start-login-box`）可被 entry()/LOGIN_BUTTON_JS/
  LOGIN_CLICK_JS 识别（DOM 夹具在 tests/test_start_dom_020.py，本文件做单元/竞态负控）；
- OAuth iframe 刚出现时 QR_FRAME_JS/QR_ELEMENT_JS/QR_CLIP_JS 返回 pending/ambiguous
  属瞬态：有界等待后重试；超时仍 ambiguous 才 qr_probe_failed，安全验证立即停手；
- login_mode 按实际启动模式（probe/manual/auto）写进运行记录（含登录闸拦截/进游戏失败）。
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller

_OUTER = ["outer", 285, 142, 715, 400]
_RECT = [84, 98, 87, 87]


def _png(width: int = 87, height: int = 87) -> bytes:
    return (b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
            + width.to_bytes(4, "big") + height.to_bytes(4, "big"))


class _RaceDriver:
    """按调用次数/深度回放的假 driver：模拟 iframe 刚出现时的 pending/ambiguous 瞬态。"""

    def __init__(self, ctl, *, frame_fn=None, element_fn=None, clip_fn=None):
        self.ctl = ctl
        self.frame_fn = frame_fn
        self.element_fn = element_fn
        self.clip_fn = clip_fn or (lambda args: list(args[1:5]))
        self.depth = 0
        self.frame_calls = 0
        self.element_calls = 0
        self.clip_calls = 0
        self.events: list[tuple] = []

    @property
    def switch_to(self):
        return self

    def frame(self, f):
        self.depth += 1

    def parent_frame(self):
        self.depth -= 1

    def default_content(self):
        self.depth = 0

    def execute_script(self, js, *args):
        if js == self.ctl.SECURITY_JS or js == self.ctl.OAUTH_SECURITY_JS:
            return "clear"
        if js == self.ctl.QR_FRAME_JS:
            value = self.frame_fn(self.depth, self.frame_calls) if self.frame_fn else None
            self.frame_calls += 1
            return value
        if js == self.ctl.QR_ELEMENT_JS:
            value = self.element_fn(self.depth, self.element_calls) if self.element_fn else None
            self.element_calls += 1
            return value
        if js == self.ctl.QR_CLIP_JS:
            value = self.clip_fn(args)
            self.clip_calls += 1
            return value
        if js == self.ctl.DIALOG_ROOT_JS:
            return None
        return None

    def execute_cdp_cmd(self, cmd, params):
        self.events.append((cmd, params.get("clip")))
        return {"data": base64.b64encode(_png()).decode()}


def _ctl(tmp_path: Path) -> Controller:
    return Controller(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                      log=lambda _: None, browser="/usr/bin/chromium")


def _freeze_clock(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    return clock


def _single_frame(depth: int, _i: int):
    return _OUTER if depth == 0 else "pending"


def _seq(values):
    return lambda _depth, i: values[min(i, len(values) - 1)]


def test_qr_ambiguous_transient_then_ready_succeeds(tmp_path: Path, monkeypatch) -> None:
    """OAuth iframe 刚出现时 QR_ELEMENT_JS 先 ambiguous 两次 → 有界等待后成功。"""
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)
    driver = _RaceDriver(
        ctl, frame_fn=_single_frame,
        element_fn=_seq(["ambiguous", "ambiguous", _RECT]),
    )
    ctl.driver = driver

    png = ctl.extract_qr()

    assert png is not None and ctl.login_block is None
    assert driver.element_calls == 3, "ambiguous 后必须重试（有界等待）"
    assert abs(clock[0] - 0.8) < 1e-6, "两次等待各 0.4s"
    assert driver.events and driver.events[0][0] == "Page.captureScreenshot"


def test_qr_ambiguous_timeout_blocks_qr_probe_failed(tmp_path: Path, monkeypatch) -> None:
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)
    driver = _RaceDriver(ctl, frame_fn=_single_frame, element_fn=_seq(["ambiguous"]))
    ctl.driver = driver

    assert ctl.extract_qr() is None
    assert ctl.login_block == "qr_probe_failed"
    assert driver.element_calls > 1, "必须先有界等待重试，不能第一次就阻断"
    assert abs(clock[0] - ctl.QR_READY_TIMEOUT) < 1e-6


def test_qr_pending_transient_then_ready_succeeds(tmp_path: Path, monkeypatch) -> None:
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)
    driver = _RaceDriver(ctl, frame_fn=_single_frame,
                         element_fn=_seq(["pending", _RECT]))
    ctl.driver = driver

    png = ctl.extract_qr()

    assert png is not None and ctl.login_block is None
    assert driver.element_calls == 2
    assert abs(clock[0] - 0.4) < 1e-6


def test_qr_pending_timeout_returns_none_without_block(tmp_path: Path, monkeypatch) -> None:
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)
    driver = _RaceDriver(ctl, frame_fn=_single_frame, element_fn=_seq(["pending"]))
    ctl.driver = driver

    assert ctl.extract_qr() is None
    assert ctl.login_block is None, "pending 超时交回外层循环，不写 login_block"
    assert abs(clock[0] - ctl.QR_READY_TIMEOUT) < 1e-6


def test_qr_outer_frame_ambiguous_bounded_then_succeeds(tmp_path: Path, monkeypatch) -> None:
    """QR_FRAME_JS 初次返回 ambiguous（iframe 尚在过渡）也属瞬态。"""
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)

    def frame_fn(depth: int, i: int):
        if i == 0:
            return "ambiguous"
        return _OUTER if depth == 0 else "pending"

    driver = _RaceDriver(ctl, frame_fn=frame_fn, element_fn=_seq([_RECT]))
    ctl.driver = driver

    png = ctl.extract_qr()

    assert png is not None and ctl.login_block is None
    assert abs(clock[0] - 0.4) < 1e-6


def test_qr_inner_frame_pending_then_appears(tmp_path: Path, monkeypatch) -> None:
    """外层 iframe 已在、内层登录框还没出现：外层元素判定 ambiguous，等内层出现后成功。"""
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)
    inner_attempts = {"n": 0}

    def frame_fn(depth: int, _i: int):
        if depth == 0:
            return _OUTER
        inner_attempts["n"] += 1
        if inner_attempts["n"] <= 2:
            return "pending"
        return ["inner", 100, 50, 300, 300]

    def element_fn(depth: int, _i: int):
        return _RECT if depth == 2 else "ambiguous"

    driver = _RaceDriver(ctl, frame_fn=frame_fn, element_fn=element_fn)
    ctl.driver = driver

    png = ctl.extract_qr()

    assert png is not None and ctl.login_block is None
    assert abs(clock[0] - 0.8) < 1e-6, "两次瞬态各等 0.4s"


def test_qr_security_check_still_blocks_immediately(tmp_path: Path, monkeypatch) -> None:
    clock = _freeze_clock(monkeypatch)
    ctl = _ctl(tmp_path)
    driver = _RaceDriver(ctl, frame_fn=_single_frame, element_fn=_seq(["security_check"]))
    ctl.driver = driver

    assert ctl.extract_qr() is None
    assert ctl.login_block == "security_check"
    assert clock[0] == 0.0, "安全验证不得等待/重试"


# ---- login_mode 按实际模式记录 ----


def _latest_record(tmp_path: Path) -> dict:
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    assert files, "surface_run 未写运行记录"
    return json.loads(sorted(files)[-1].read_text(encoding="utf-8"))


class _GateFailExecutor:
    """ensure_start_login 失败/成功的占位执行器（不需要真实浏览器）。"""

    def __init__(self, *, login_ok: bool, enter_ok: bool = True) -> None:
        self.login_ok = login_ok
        self.enter_ok = enter_ok
        self.login_failure = "qr_probe_failed"

    def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:
        return self.login_ok

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        return self.enter_ok

    @property
    def last_enter(self):
        return {"phase": "window", "reason": "no_window_unknown"}


@pytest.mark.parametrize("flags,expected", [
    (["--manual-login"], "manual"),
    (["--probe-game-login"], "probe"),
    ([], "auto"),
])
def test_login_gate_block_records_actual_login_mode(
    monkeypatch, tmp_path: Path, flags, expected
) -> None:
    """0.1.25 真机 `runner.py game --manual-login` 被登录闸拦截却写 auto；必须写 manual。"""
    import sys

    import engine.task.runner as runner

    monkeypatch.setattr(runner, "resolve_executor",
                        lambda **kw: _GateFailExecutor(login_ok=False))
    monkeypatch.setattr(sys, "argv", ["runner.py", "game", *flags])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")

    assert runner.main() == 3
    record = _latest_record(tmp_path)
    assert record["login_mode"] == expected, record
    assert record["tasks"][0]["phase"] == "pre_click"


def test_enter_game_failure_records_manual_mode(monkeypatch, tmp_path: Path) -> None:
    import sys

    import engine.task.runner as runner

    monkeypatch.setattr(runner, "resolve_executor",
                        lambda **kw: _GateFailExecutor(login_ok=True, enter_ok=False))
    monkeypatch.setattr(sys, "argv", ["runner.py", "game", "--manual-login"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")

    assert runner.main() == 3
    assert _latest_record(tmp_path)["login_mode"] == "manual"

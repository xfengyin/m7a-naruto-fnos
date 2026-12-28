"""阶段 0 · 切片 0.5：登录闸与二维码特征测试（S1–S5、C01–C17、C28–C31）。

入口均为公开入口 StartCloudExecutor.ensure_start_login()、StartCloudController.enter_game()、
runner.main()；断言只看外部可观察行为（返回值、stdout 行、logs/runs/<id>.json 键值、
private/ 文件副作用、真实点击/切框/截屏次数），不绑定行号与私有函数名。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

import fake_clock
import fake_driver
import refactor_05_kit as kit
from engine.start_cloud import (
    ENGINE_MARKER,
    FORBIDDEN_MARKERS,
    GAME_ENTRY_URL,
    START_URL,
    assert_no_bypass,
    resolve_browser,
)
from engine.task import runner as runner_mod
from engine.task.executor import QR_REFRESH_SECONDS, StartCloudExecutor

RUN_ID = "20261228-090000"
FRAME = kit.FRAME
QR_RECT = kit.QR_RECT


class LoginRig:
    """执行器 + 登录闸 driver：默认详情页已登录，可按需切换到扫码/过期剧本。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.data_dir = tmp_path
        self.qr_file = tmp_path / "private" / "qrcode_login.png"
        self.clock = fake_clock.install(monkeypatch)
        self.t0 = self.clock.now()
        self.lines: list[str] = []
        self.driver = kit.LoginDriver(clock=self.clock)
        self.driver.windows["h-detail"].url = kit.DETAIL_URL
        self.driver.on("LOGIN_OK_JS", True)
        self.driver.on("LOGIN_PENDING_JS", True)
        self.ctl = self._new_controller(tmp_path)
        self.ctl.driver = self.driver
        self.executor = StartCloudExecutor(data_dir=tmp_path, qr_file=self.qr_file,
                                           browser="/usr/bin/chromium")
        self.executor._controller = self.ctl
        self.executor._log = self.lines.append
        self.progress_calls = 0
        self.executor.progress_callback = lambda: self._progress()

    def _progress(self) -> None:
        self.progress_calls += 1

    def _new_controller(self, tmp_path: Path):
        from engine.start_cloud import StartCloudController

        ctl = StartCloudController(data_dir=tmp_path, qr_file=self.qr_file,
                                   browser="/usr/bin/chromium", log=self.lines.append)
        ctl.driver = self.driver
        return ctl

    def session_state(self) -> dict[str, Any]:
        return json.loads((self.data_dir / "start_session_state.json").read_text(encoding="utf-8"))

    def qr_bytes(self) -> bytes | None:
        return self.qr_file.read_bytes() if self.qr_file.is_file() else None

    def scan_now(self, *, dialog_open: bool = False) -> None:
        """虚拟时刻到点后扫码成功（LOGIN_OK_JS → True，弹层自然关闭）。"""
        def answer(d: kit.LoginDriver, _args: tuple) -> Any:
            if d.clock.now() >= self.t0 + 2:
                return True
            return False
        self.driver.on("LOGIN_OK_JS", answer)
        if dialog_open:
            self.driver.on("CLOSE_DIALOG_BTN_JS", "clear")

    def expired_scenario(self, monkeypatch: pytest.MonkeyPatch, *, refresh_ok: bool = True,
                         recover: bool = True):
        """码过期剧本：首提即命中过期层 → 点一次刷新控件 → 恢复可扫（或继续过期）。

        `refresh_ok=False` 表示 QR_REFRESH_JS 前置不满足、从未发生真实点击。
        `recover=False` 表示点击成功但码未恢复；整轮只点一次后停手。
        """
        calls = {"refresh_click": 0, "qr_save": 0}

        def element(d: kit.LoginDriver, _args: tuple) -> Any:
            if calls["refresh_click"] and recover:
                return QR_RECT
            return "qr_expired"

        def refresh_js(d: kit.LoginDriver, _args: tuple) -> Any:
            return [100, 100, 88, 30] if refresh_ok else None

        def save_spy(png: bytes) -> None:
            calls["qr_save"] += 1
            orig_save(png)

        orig_save = self.ctl.save_qr
        monkeypatch.setattr(self.ctl, "save_qr", save_spy)

        def click(d: kit.LoginDriver, _args: tuple) -> Any:
            calls["refresh_click"] += 1
            return True

        def clip(d: kit.LoginDriver, a: tuple) -> Any:
            if calls["refresh_click"] and recover:
                return [a[1], a[2], a[3], a[4]]
            return None

        kit.qr_dialog(self.driver, expired=True, clip_ok=False)
        self.driver.on("QR_ELEMENT_JS", element)
        self.driver.on("QR_REFRESH_JS", refresh_js)
        self.driver.on("QR_REFRESH_CLICK_JS", click)
        self.driver.on("QR_CLIP_JS", clip)
        return calls


# ---------------------------------------------------------------- S1 / S2 / S3 / S4 / S5

def test_s1_login_gate_reuses_logged_in_session_without_qr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S1：登录闸一次通过 → login 任务 round=succeeded、零点击、不生成二维码、日志行序。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(sys, "argv", ["runner.py", "login"])
    rig = LoginRig(monkeypatch, tmp_path)
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: rig.executor)

    rc = runner_mod.main()
    out = capsys.readouterr().out.splitlines()
    assert rc == 0
    assert "[runner] 登录闸：检查 START 会话" in out
    assert "[login] 仅登录任务完成，不启动游戏/不执行任务" in out
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["round"] == "succeeded"
    assert record["tasks"] == [{"task": "login", "status": "succeeded"}]
    assert record["clicks"] == 0
    assert rig.driver.clicks() == 0
    assert rig.qr_bytes() is None
    assert rig.executor.login_reused is True
    assert rig.session_state()["status"] == "logged_in"
    assert rig.session_state()["reused"] is True


def test_s2_qr_scan_timeout_exits_3_with_qr_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S2：扫码超时 → phase=pre_click reason=login_timeout、substage=qr_blocked、退出码 3、码作废。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    kit.qr_dialog(rig.driver)
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: rig.executor)

    rc = runner_mod.main()
    out = capsys.readouterr().out.splitlines()
    assert rc == 3
    assert "BLOCKED: 登录闸未放行 phase=pre_click reason=login_timeout" in out
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["phase"] == "qr" and record["substage"] == "qr_blocked"
    assert record["qr_issued"] is True and record["qr_count"] == 1
    assert record["tasks"][0]["reason"] == "login_timeout"
    assert rig.qr_bytes() is None                       # 超时作废旧码
    assert (tmp_path / "private" / "qrcode_login.png.valid").is_file() is False
    assert rig.driver.clicks() == 0


def test_s3_security_check_after_qr_issued_is_zero_click(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S3：出码后命中安全验证 → reason=security_check、clicks=0、qr_issued 真值。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    kit.qr_dialog(rig.driver)

    def security_after_qr(d: kit.LoginDriver, _args: tuple) -> Any:
        return "security_check" if rig.executor._qr_saved else "clear"

    rig.driver.on("SECURITY_JS", security_after_qr)
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: rig.executor)

    rc = runner_mod.main()
    out = capsys.readouterr().out.splitlines()
    assert rc == 3
    assert "BLOCKED: 登录闸未放行 phase=pre_click reason=security_check" in out
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["qr_issued"] is True
    assert record["clicks"] == 0
    assert record["tasks"][0]["reason"] == "security_check"
    assert rig.driver.clicks() == 0


def test_s4_oauth_frame_security_check_blocks_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S4：OAuth 子框安全挑战 → security_check，零点击，不写 confirmed。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    kit.qr_dialog(rig.driver)
    rig.driver.on("OAUTH_SECURITY_JS", "security_check")
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: rig.executor)

    rc = runner_mod.main()
    out = capsys.readouterr().out.splitlines()
    assert rc == 3
    assert "BLOCKED: 登录闸未放行 phase=pre_click reason=security_check" in out
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["tasks"][0]["reason"] == "security_check"
    assert rig.driver.clicks() == 0
    assert rig.ctl.login_block == "security_check"


def test_s5_expired_qr_refreshes_once_then_times_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S5：码过期 → 点一次刷新换码 → 等待扫码超时收口；刷新只点一次。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    calls = rig.expired_scenario(monkeypatch, recover=False)
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: rig.executor)

    rc = runner_mod.main()
    out = capsys.readouterr().out.splitlines()
    assert rc == 3
    assert "[qr] 二维码已过期，已点一次刷新控件换码" in "\n".join(rig.lines)
    assert "BLOCKED: 登录闸未放行 phase=pre_click reason=login_timeout" in out
    assert calls["refresh_click"] == 1
    assert "[qr] 二维码已过期，已点一次刷新控件换码" in rig.lines
    record = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert record["qr_expired"] is True and record["qr_refresh_clicked"] is True
    assert record["tasks"][0]["reason"] == "login_timeout"


# ---------------------------------------------------------------- C01–C04：ensure_start_login 分支

def test_c01_expired_then_refresh_success_resaves_qr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """C01：码过期 → 点一次刷新成功 → 重提码存盘；qr_expired / qr_refresh_clicked 顺序与进度回调次数。"""
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    calls = rig.expired_scenario(monkeypatch)
    assert rig.executor.ensure_start_login(scan_timeout=20) is False
    assert rig.executor.login_failure == "login_timeout"   # 换码成功，等待人工扫码到时
    assert calls["refresh_click"] == 1
    assert (rig.executor.qr_expired, rig.executor.qr_refresh_clicked) == (True, True)
    assert isinstance(rig.executor._qr_saved_at, float)
    assert "[qr] 已取到刷新后的新二维码" in rig.lines
    assert rig.progress_calls >= 2                       # 首提 + 刷新重提各通知一次
    assert len(rig.driver.capture_calls) >= 1            # 提取码图区域截屏
    assert rig.driver.capture_calls
    assert rig.session_state()["status"] == "signed_out"


def test_c02_already_clicked_and_still_expired_waits_for_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C02：已点过刷新仍过期 → 不再点，等超时收口；进度回调只在点刷新时触发。"""
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    calls = rig.expired_scenario(monkeypatch, recover=False)
    assert rig.executor.ensure_start_login(scan_timeout=8) is False
    assert rig.executor.login_failure == "login_timeout"
    assert (rig.executor.qr_expired, rig.executor.qr_refresh_clicked) == (True, True)
    assert calls["refresh_click"] == 1
    assert "[qr] 刷新后未取到新二维码，不再重试" in rig.lines


def test_c03_refresh_click_fails_without_prerequisites(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C03：刷新控件前置不满足（QR_REFRESH_JS 返回 None）→ 零点击、不存新码、按超时收口。"""
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    calls = rig.expired_scenario(monkeypatch, refresh_ok=False, recover=False)
    assert rig.executor.ensure_start_login(scan_timeout=8) is False
    assert rig.executor.login_failure == "login_timeout"
    assert calls["refresh_click"] == 0
    assert (rig.executor.qr_expired, rig.executor.qr_refresh_clicked) == (True, True)
    assert "[qr] 二维码已过期，已点一次刷新控件换码" not in rig.lines
    assert rig.driver.capture_calls == []
    assert rig.qr_bytes() is None


def test_c04_periodic_qr_refresh_overwrites_without_reopening_dialog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C04：出码满 90 秒只重提码覆盖、不重开弹层；保存次数与进度回调各 +1。"""
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    kit.qr_dialog(rig.driver)
    saves: list[bytes] = []
    orig_save = rig.ctl.save_qr

    def spy_save(png: bytes) -> None:
        saves.append(png)
        orig_save(png)

    monkeypatch.setattr(rig.ctl, "save_qr", spy_save)
    assert rig.executor.ensure_start_login(scan_timeout=120) is False
    assert rig.executor.login_failure == "login_timeout"
    assert len(saves) == 2                               # 首提 + 90s 定期覆盖
    assert rig.progress_calls == 2
    assert rig.driver.count("LOGIN_CLICK_JS") == 0       # 弹层已开，不重开不重点
    assert rig.driver.count("QR_IFRAME_JS") >= 1
    assert rig.executor.qr_refresh_clicked is False


def test_c04b_relaunch_failure_continues_waiting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C04b：浏览器重启失败后继续等；不把死连接假报为「未找到登录按钮」，按超时收口。"""
    rig = LoginRig(monkeypatch, tmp_path)
    rig.driver.on("LOGIN_OK_JS", False)
    kit.qr_dialog(rig.driver)
    monkeypatch.setattr(rig.ctl, "driver_alive", lambda: False)
    monkeypatch.setattr(rig.ctl, "relaunch", lambda: False)
    assert rig.executor.ensure_start_login(scan_timeout=6) is False
    assert rig.executor.login_failure == "login_timeout"
    assert "[login] 浏览器进程可能已退出，准备重启（第 1 次）" in rig.lines
    assert "[login] 浏览器进程可能已退出，准备重启（第 3 次）" in rig.lines
    assert rig.executor.login_failure == "login_timeout"
    assert "未找到登录按钮" not in "\n".join(rig.lines)
    assert rig.qr_bytes() is None

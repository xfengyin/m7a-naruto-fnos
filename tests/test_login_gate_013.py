"""0.1.13 修复单测：latest_log 指向 DATA/task.log、登录闸死连接重启、页面诊断 dump、红线。

0.1.12 真机两断点：①面板「等待输出…」= latest_log 只扫 LOGS/ 与 SRC/logs，读不到
DATA/task.log（runner 实时输出）；②「未找到登录按钮」无限轮询 = 浏览器进程已退出，
runner 对着死连接每 2 秒假报未命中。本测试锁死修法。
"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path


def load_panel(tmp: Path) -> object:
    import os

    os.environ["NARUTO_DATA_DIR"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_latest_run_preserves_start_failure(tmp_path: Path) -> None:
    from engine.task.runner import surface_run

    panel = load_panel(tmp_path)
    tasks = [dict(task='main', status='blocked', phase='dispatch', reason='click_error')]
    surface_run(tmp_path, dict(round='blocked', clicks=0, tasks=tasks))
    assert panel.latest_run()['tasks'] == tasks


def test_latest_log_prefers_task_log(tmp_path: Path) -> None:
    """/api/logs 必须优先读 DATA/task.log（start_task 实时写），不再停在「等待输出…」。"""
    panel = load_panel(tmp_path)
    # 模拟：LOGS/ 里也有旧 .log，但 runner 实时输出在 DATA/task.log
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    old = tmp_path / "logs" / "install.log"
    old.write_text("install done\n", encoding="utf-8")
    task = tmp_path / "task.log"
    task.write_text("[19:09:02] [login] 找到登录按钮\n", encoding="utf-8")
    got = panel.latest_log()
    assert got is not None and got == task, "latest_log 必须优先返回 DATA/task.log"


def test_latest_log_falls_back_to_logs_dir(tmp_path: Path) -> None:
    """无 task.log 时退回 LOGS/ 扫描（安装/升级日志仍可显示）。"""
    panel = load_panel(tmp_path)
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    old = tmp_path / "logs" / "install.log"
    old.write_text("install done\n", encoding="utf-8")
    got = panel.latest_log()
    assert got is not None and got == old


def test_login_gate_restarts_dead_browser(monkeypatch, tmp_path: Path) -> None:
    """登录闸遇死连接：健康检查失败 → 重启浏览器（限 3 次），不再无限假报未命中。"""
    from engine.task.executor import StartCloudExecutor

    calls = {"relaunch": 0, "login_ok": 0, "dialog": 0}

    class DeadThenAlive:
        def __init__(self) -> None:
            self._alive = False
            self._relaunched = 0

        def driver_alive(self) -> bool:
            # 前 2 次死，重启后活
            return self._relaunched >= 2

        def relaunch(self, *, headless: bool = True) -> bool:
            calls["relaunch"] += 1
            self._relaunched += 1
            return True

        def login_ok(self) -> bool:
            calls["login_ok"] += 1
            # 0.1.19：死连接上无法求值登录态——重启活过来后才可能登录成功
            return self._relaunched >= 2

        def close_login_dialog(self) -> bool:
            return True

        def ensure_login_dialog(self) -> bool:
            calls["dialog"] += 1
            return True

        def extract_qr(self) -> bytes | None:
            return b"\x89PNG"

        def save_qr(self, png: bytes) -> None:
            pass

    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ctl = DeadThenAlive()
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    ok = ex.ensure_start_login(scan_timeout=10)
    assert ok is True, "浏览器重启后应恢复并完成登录闸"
    assert calls["relaunch"] == 2, "死连接应先重启再轮询"


def test_login_gate_gives_up_after_3_relaunches(monkeypatch, tmp_path: Path) -> None:
    """浏览器反复失效：重启限 3 次，之后本轮 blocked（不再刷屏）。"""
    from engine.task.executor import StartCloudExecutor

    calls = {"relaunch": 0}

    class AlwaysDead:
        def driver_alive(self) -> bool:
            return False

        def relaunch(self, *, headless: bool = True) -> bool:
            calls["relaunch"] += 1
            return True

        def login_ok(self) -> bool:
            return False  # 死连接无法求值登录态（0.1.19 入口判登录态不短路重启路径）

    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ctl = AlwaysDead()
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    ok = ex.ensure_start_login(scan_timeout=10)
    assert ok is False, "连续重启失败应本轮 blocked"
    assert calls["relaunch"] == 3, "重启次数必须封顶 3"


def test_page_diag_dump_after_misses(tmp_path: Path) -> None:
    """连续 ~20s 未命中登录按钮 → dump 页面诊断（title/host/按钮候选/iframe hosts），红线不记码值。"""
    lines: list[str] = []

    class FakeDriver:
        def execute_script(self, js: str, *args: object) -> object:
            if js == StartCloudController.LOGIN_OK_JS:
                return False
            if js == StartCloudController.PAGE_DIAG_JS:
                return {"title": "START云游戏", "host": "start.qq.com",
                        "path": "/webgame/gamedetail/700724",
                        "start": True, "buttons": 2, "frames": 0, "iframe_hosts": ["private-account"]}
            if js == StartCloudController.LOGIN_BUTTON_JS:  # LOGIN_BUTTON_JS → 未命中
                return None
            return None  # LOGIN_OK_JS → 未登录

    from engine.start_cloud import StartCloudController

    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "qrcode_login.png",
                               log=lines.append, browser="/usr/bin/chromium")
    ctl.driver = FakeDriver()
    for _ in range(11):  # 10 次 miss 触发 dump，第 11 次再走一轮
        ctl.ensure_login_dialog()
    joined = "\n".join(lines)
    assert '页面诊断: host=start.qq.com 按钮候选=2 iframe=0' in joined
    assert not any(s in joined for s in ('START云游戏', '/webgame/', 'private-account', '下载'))
    for banned in ("?tk=", "expire=", "二维码图像", "login-platform/mobile.html"):
        assert banned not in joined, f"页面诊断不得含码值/URL token：{banned}"


def test_browser_flags_include_disable_infobars_and_window_size() -> None:
    """无头必需集：--disable-infobars + --window-size（窄布局折叠 login-btn 的防护）。"""
    from engine.start_cloud import BROWSER_FLAGS

    assert "--disable-infobars" in BROWSER_FLAGS
    assert any(f.startswith("--window-size=") for f in BROWSER_FLAGS)


def test_controller_has_relaunch_and_driver_alive() -> None:
    """0.1.13：StartCloudController 提供 driver_alive/relaunch（登录闸死连接重启）。"""
    from engine.start_cloud import StartCloudController

    assert callable(getattr(StartCloudController, "driver_alive", None))
    assert callable(getattr(StartCloudController, "relaunch", None))
    assert "PAGE_DIAG_JS" in dir(StartCloudController)


def test_execute_script_js_have_return_prefix() -> None:
    """0.1.13 根因回归：selenium execute_script 会把脚本包进函数执行，
    IIFE 不带 `return ` 前缀返回值全部丢失（恒 None）→ 假报「未找到登录按钮」。
    真机实证（19:35 出码闭环）：必须 `return (() => {...})()` 形式。"""
    from engine.start_cloud import StartCloudController

    for name in ("LOGIN_BUTTON_JS", "QR_IFRAME_JS", "LOGIN_OK_JS", "PAGE_DIAG_JS"):
        js = getattr(StartCloudController, name)
        assert js.lstrip().startswith("return ("), (
            f"{name} 必须以 `return (` 开头（否则 execute_script 返回值丢失，登录闸假报未命中）")

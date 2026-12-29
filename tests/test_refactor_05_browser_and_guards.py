"""阶段 0 · 切片 0.5：死代码负向断言、切窗、cookie 与浏览器启动边界（C28–C31）。

C28 为阶段 0 负向断言：app/ 内 _relaunch_in_place 零调用（函数此时仍存在，不得要求删除）；
阶段 2b·1 按 CHIEF-rulings §5.28 删除死代码后反转为「全树无定义、无引用」。
C29 / C30 / C31 走公开入口并断言外部可观察行为，不绑定行号与私有函数名。
"""
from __future__ import annotations

import ast
import json
import os
import sys
import types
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
    StartCloudController,
    assert_no_bypass,
    resolve_browser,
)

APP_DIR = Path(__file__).resolve().parents[1] / "app"


# ---------------------------------------------------------------- C28：死代码零调用负向断言

def test_c28_relaunch_in_place_removed_no_def_no_refs() -> None:
    """C28（2b·1 反转）：死代码 _relaunch_in_place 已删除——全 app/ 树不得再出现定义或引用。

    阶段 0 起本用例断言「定义恰 1 + 零调用」；阶段 2b·1 按 CHIEF-rulings §5.28 删除后
    反转为负向断言：FunctionDef/AsyncFunctionDef 定义、Name/Attribute 形态引用任一出现即红。
    """
    defs: list[tuple[str, int]] = []
    refs: list[tuple[str, int]] = []
    for path in sorted(APP_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_relaunch_in_place":
                defs.append((str(path.relative_to(APP_DIR)), node.lineno))
            if isinstance(node, ast.Name) and node.id == "_relaunch_in_place":
                refs.append((str(path.relative_to(APP_DIR)), node.lineno))
            if isinstance(node, ast.Attribute) and node.attr == "_relaunch_in_place":
                refs.append((str(path.relative_to(APP_DIR)), node.lineno))
    assert defs == [], f"2b·1 已删除死代码，不得再定义 _relaunch_in_place：{defs}"
    assert refs == [], f"app/ 内不得引用 _relaunch_in_place：{refs}"


# ---------------------------------------------------------------- C29：同标签跳转 / 多候选窗口

def _enter_rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[StartCloudController, kit.LoginDriver, list[str]]:
    lines: list[str] = []
    clock = fake_clock.install(monkeypatch)
    driver = kit.LoginDriver(clock=clock)
    driver.windows["h-detail"].url = START_URL
    driver.on("LOGIN_OK_JS", True)
    driver.on("ENTER_BUTTON_JS", [200, 300, 88, 30])
    driver.on("ENTER_DIAG_JS", {"ready": "complete", "candidates": 1})
    driver.on("HIT_TEST_JS", {"hit": "button", "tag": "DIV", "full": True,
                              "fixed": False, "modal": False})
    driver.on("READY_STATE_JS", "complete")
    driver.on("SECURITY_JS", "clear")
    driver.on("QUEUE_TEXT_JS", None)
    driver.on("CANVAS_READY_JS", True)
    driver.on_click = lambda d: d.open_game_window(fake_driver.Page(canvas=True))
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               browser="/usr/bin/chromium", log=lines.append)
    ctl.driver = driver
    return ctl, driver, lines


def test_c29_same_tab_navigation_to_game_url_is_accepted(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    """C29：同标签跳转（无新句柄）→ 只认 /game/ URL，不切窗、不新增窗口。"""
    ctl, driver, _ = _enter_rig(monkeypatch, tmp_path)
    driver.on_click = lambda d: setattr(d.windows[d.current], "url", GAME_ENTRY_URL + "?from=same-tab")
    assert ctl.enter_game(timeout=60, ready_timeout=60) is True
    assert ctl.last_enter["ok"] is True
    assert len(driver.windows) == 1
    assert driver.switch_calls == []
    assert driver.new_windows == []


def test_c29_url_without_game_path_is_rejected_as_timeout(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    """C29：URL 不含 /game/ → 不判进游戏；按 ready_timeout 收场。"""
    ctl, driver, _ = _enter_rig(monkeypatch, tmp_path)
    driver.on_click = lambda d: setattr(d.windows[d.current], "url", "https://start.qq.com/webgame/home")
    driver.on("CANVAS_READY_JS", False)
    assert ctl.enter_game(timeout=20, ready_timeout=20) is False
    assert ctl.last_enter["reason"] == "no_window_unknown"
    assert driver.new_windows == []


def test_c29_multiple_new_windows_switches_to_game_handle(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    """C29：多个新句柄时只切到 URL 含 /game/ 的那个，并保持在该窗口。"""
    ctl, driver, _ = _enter_rig(monkeypatch, tmp_path)
    other = fake_driver.Window("https://start.qq.com/webgame/home", fake_driver.Page(), "h-ad")

    def click(d: kit.LoginDriver) -> None:
        d.open_game_window(fake_driver.Page(canvas=True))
        d.windows[other.handle] = other

    driver.on_click = click
    assert ctl.enter_game(timeout=60, ready_timeout=60) is True
    assert driver.current == "h-game"
    assert "h-game" in driver.switch_calls


# ---------------------------------------------------------------- C30：cookie 落盘与读回

def test_c30_save_cookies_writes_private_0600_and_load_restores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C30：save_cookies 写 private/0700 下 0600 文件；load_cookies 读回后 driver 收到同一列表。"""
    ctl, driver, _ = _enter_rig(monkeypatch, tmp_path)
    driver.cookies = [{"name": "skey", "value": "abc", "domain": "start.qq.com"},
                      {"name": "p_uin", "value": "123", "domain": "qq.com"}]
    assert ctl.save_cookies() is True
    path = ctl.profile_dir / "start-cookies.json"
    assert path.is_file()
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text(encoding="utf-8")) == driver.cookies
    driver.added_cookies.clear()
    assert ctl.load_cookies() is True
    assert driver.added_cookies == driver.cookies


def test_c30_load_cookies_skips_bad_entry_and_handles_corrupt_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C30：无效 cookie 跳过、坏 JSON 返回 False，不抛异常。"""
    ctl, driver, _ = _enter_rig(monkeypatch, tmp_path)
    path = ctl.profile_dir / "start-cookies.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"name": "ok", "value": "1"}, {"bad": True}]), encoding="utf-8")
    driver.add_cookie_fail = True
    assert ctl.load_cookies() is True
    assert driver.added_cookies == []
    path.write_text("{not-json", encoding="utf-8")
    assert ctl.load_cookies() is False


# ---------------------------------------------------------------- C31：浏览器启动边界打桩

def test_c31_launch_golden_args_and_relaunch_quit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C31：在 selenium 边界打桩，金样化可执行文件、参数白名单、profile、调试端口、重启 quit。"""
    calls: list[dict[str, Any]] = []
    driver = kit.LoginDriver()

    class _Options:
        def __init__(self) -> None:
            self.binary_location = ""
            self.arguments: list[str] = []

        def add_argument(self, a: str) -> None:
            self.arguments.append(a)

    class _Service:
        def __init__(self, executable_path: str | None, log_output: Any) -> None:
            calls.append({"service": executable_path, "log_output": log_output})

    def chrome(service: Any, options: Any) -> kit.LoginDriver:
        calls.append({"binary": options.binary_location, "args": list(options.arguments)})
        return driver

    selenium = types.ModuleType("selenium")
    webdriver = types.ModuleType("selenium.webdriver")
    chrome_mod = types.ModuleType("selenium.webdriver.chrome")
    options_mod = types.ModuleType("selenium.webdriver.chrome.options")
    service_mod = types.ModuleType("selenium.webdriver.chrome.service")
    options_mod.Options = _Options
    service_mod.Service = _Service
    chrome_mod.options = options_mod
    chrome_mod.service = service_mod
    webdriver.Chrome = chrome
    selenium.webdriver = webdriver
    for name, mod in (("selenium", selenium), ("selenium.webdriver", webdriver),
                      ("selenium.webdriver.chrome", chrome_mod),
                      ("selenium.webdriver.chrome.options", options_mod),
                      ("selenium.webdriver.chrome.service", service_mod)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setenv("NARUTO_BROWSER", "/usr/bin/chromium")
    monkeypatch.setenv("NARUTO_DRIVER", "/usr/bin/chromedriver")
    monkeypatch.delenv("NARUTO_NO_SANDBOX", raising=False)

    lines: list[str] = []
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               browser="/usr/bin/chromium", log=lines.append)
    ctl.launch(headless=True)
    assert ctl.driver is driver and ctl._launched is True
    launch_call = [c for c in calls if "args" in c][0]
    assert launch_call["binary"] == "/usr/bin/chromium"
    argv = launch_call["args"]
    assert_no_bypass(argv)
    for bad in FORBIDDEN_MARKERS:
        assert not any(bad in a.lower() for a in argv)
    assert ENGINE_MARKER in argv
    assert f"--user-data-dir={ctl.profile_dir}" in argv
    assert f"--remote-debugging-port={ctl.debug_port}" in argv
    assert f"--app={START_URL}" in argv
    assert "--headless=new" in argv and "--no-sandbox" in argv
    assert "--force-device-scale-factor=1" in argv
    assert ctl.profile_dir.stat().st_mode & 0o777 == 0o700
    import subprocess as _sp
    assert calls[0] == {"service": "/usr/bin/chromedriver", "log_output": _sp.DEVNULL}

    assert ctl.relaunch(headless=True) is True
    assert driver.quits == 1
    assert "[login] 浏览器已重启" in lines


def test_c31_launch_failure_is_wrapped_and_relaunch_returns_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C31：webdriver.Chrome 抛异常 → launch 报「浏览器启动失败」，relaunch 返回 False 并留日志。"""
    calls: list[int] = []

    class _Options:
        def __init__(self) -> None:
            self.binary_location = ""

        def add_argument(self, a: str) -> None:
            pass

    class _Service:
        def __init__(self, **kw: Any) -> None:
            pass

    def chrome(service: Any, options: Any) -> Any:
        calls.append(1)
        if len(calls) <= 2:
            raise RuntimeError("chromedriver crashed")
        return kit.LoginDriver()

    selenium = types.ModuleType("selenium")
    webdriver = types.ModuleType("selenium.webdriver")
    chrome_mod = types.ModuleType("selenium.webdriver.chrome")
    options_mod = types.ModuleType("selenium.webdriver.chrome.options")
    service_mod = types.ModuleType("selenium.webdriver.chrome.service")
    options_mod.Options = _Options
    service_mod.Service = _Service
    chrome_mod.options = options_mod
    chrome_mod.service = service_mod
    webdriver.Chrome = chrome
    selenium.webdriver = webdriver
    for name, mod in (("selenium", selenium), ("selenium.webdriver", webdriver),
                      ("selenium.webdriver.chrome", chrome_mod),
                      ("selenium.webdriver.chrome.options", options_mod),
                      ("selenium.webdriver.chrome.service", service_mod)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setenv("NARUTO_BROWSER", "/usr/bin/chromium")

    lines: list[str] = []
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               browser="/usr/bin/chromium", log=lines.append)
    with pytest.raises(RuntimeError, match="浏览器启动失败"):
        ctl.launch()
    assert ctl.relaunch() is False
    assert "[login] 浏览器重启失败" in lines
    assert ctl.driver is None


def test_c31_resolve_browser_env_and_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """C31：环境变量优先且必须可执行；无浏览器时返回 None（不臆造路径）。"""
    fake = tmp_path / "my-chrome"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("NARUTO_BROWSER", str(fake))
    assert resolve_browser() == str(fake)
    fake.chmod(0o644)
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert resolve_browser() is None

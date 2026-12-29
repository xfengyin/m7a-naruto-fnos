"""浏览器页面协议（阶段 2a 起）：与 selenium Web Driver 同名的协议声明，以及
浏览器生命周期混入 LaunchGate（阶段 2b-2a 从 start_cloud.py 逐字搬入）。

用途：
  - BrowserPage / SwitchTo：把「登录闸真实用到的 driver 成员面」变成可引用的常量与类型，
    供分层门禁/自测作唯一出处；不是运行时适配层，也不做 isinstance 检查（假 driver 无需
    改动即满足）。
  - LaunchGate：browser_args / launch / relaunch，与 start_cloud.py 的同名门面保持同签名；
    start_cloud.py 持有同名委托壳，parity 方法面不变。自身不 import engine.*（L1 保持干净）。
命名约定：`tests/fake_driver.py` 已有裸名 `Page`/`Window`/`_SwitchTo`，故协议类型不叫
`Page`（CHIEF-rulings §5.20 第 5 条）。
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any, Protocol


# ---------------------------------------------------------------- 浏览器启动常量（从 start_cloud.py 逐字搬入）
# 阶段 2b-2a：browser_args / launch / relaunch 的常量与配套函数本地化，
# 使 LaunchGate 混入不依赖 engine.start_cloud（L1 保持干净）。
START_URL = "https://start.qq.com/webgame/gamedetail/700724"
GAME_ENTRY_URL = "https://start.qq.com/game/arm-game/"
GAME_PATH = "/game/"  # 进游戏页 URL 判据（arm-game 同标签/新 tab 都含此路径）

# 面板 _debug_port() 按 cmdline 含 "naruto" + --remote-debugging-port= 找引擎浏览器抓帧。
ENGINE_MARKER = "--naruto-daily-engine"
BROWSER_ENV = "NARUTO_BROWSER"
PROFILE_ENV = "NARUTO_PROFILE_DIR"

# 浏览器启动参数（安全白名单：不含任何绕过检测项；与旧方案 flags 红线同思路）。
BROWSER_FLAGS = (
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-infobars",
    "--mute-audio",
    "--window-size=1280,720",
    "--lang=zh-CN",
)

FORBIDDEN_MARKERS = (
    "automationcontrolled",
    "excludeswitches",
    "enable-automation",
    "stealth",
    "disable-web-security",
    "user-agent=",
)


class ForbiddenFlagError(ValueError):
    """浏览器参数里出现绕过/不安全项。"""


def assert_no_bypass(argv: list[str]) -> None:
    for arg in argv:
        low = str(arg).lower()
        for marker in FORBIDDEN_MARKERS:
            if marker in low:
                raise ForbiddenFlagError(f"禁止的浏览器参数：{arg}")


def resolve_browser() -> str | None:
    """浏览器：环境变量优先，其次系统 chromium/chromium-browser/chrome。"""
    env = os.environ.get(BROWSER_ENV)
    if env and Path(env).is_file() and os.access(env, os.X_OK):
        return env
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class LaunchGate:
    """浏览器生命周期混入（阶段 2b-2a）：browser_args / launch / relaunch。

    与 start_cloud.py 的同名门面保持同签名，start_cloud.py 持有同名委托壳，
    parity 方法面不变。自身不 import engine.*（L1 保持干净），依赖宿主
    提供的实例属性：data_dir、qr_file、browser、profile_dir、debug_port、
    driver、_launched、_dialog_root、_log。
    """

    def browser_args(self, *, headless: bool = True) -> list[str]:
        """安全参数：白名单 + 引擎标记 + 调试端口 + profile（面板靠它抓帧）。"""
        argv = list(BROWSER_FLAGS)
        argv += [
            ENGINE_MARKER,
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.debug_port}",
            f"--app={START_URL}",
        ]
        if os.environ.get("NARUTO_NO_SANDBOX") != "0":
            # FNOS 环境无 SUID chrome-sandbox 且禁 user namespaces：不加秒退（旧方案真机实证）。
            argv.append("--no-sandbox")
        if headless:
            argv.append("--headless=new")
        # DPR 固定 1：getBoundingClientRect 是 CSS px，截图是设备 px，错位会让二维码裁剪落空
        argv.append("--force-device-scale-factor=1")
        assert_no_bypass(argv)
        return argv

    def launch(self, *, headless: bool = True) -> None:
        """启动浏览器并挂起 driver（selenium 在方法内惰性导入）。"""
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium import webdriver

        if self.browser is None:
            raise RuntimeError("找不到浏览器：设置 NARUTO_BROWSER 或安装系统 chromium")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.profile_dir, 0o700)
        # 0.1.11：清掉本 profile 的残留锁（快速重试/前一轮崩溃残留），避免启动即失败
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lock = self.profile_dir / name
            try:
                if lock.exists() or lock.is_symlink():
                    lock.unlink()
            except OSError:
                pass
        options = Options()
        browser_bin = os.environ.get("NARUTO_BROWSER") or self.browser
        options.binary_location = browser_bin
        for flag in self.browser_args(headless=headless):
            options.add_argument(flag)
        # chromedriver：NARUTO_DRIVER（step_browser 已从 npmmirror 下载并写入 browser_env.json）；
        # 缺省交 selenium-manager（可能联网失败——0.1.9 起生产必带 NARUTO_DRIVER）
        driver_path = os.environ.get("NARUTO_DRIVER") or None
        service = Service(executable_path=driver_path, log_output=subprocess.DEVNULL)
        try:
            self.driver = webdriver.Chrome(service=service, options=options)
        except Exception:
            raise RuntimeError('浏览器启动失败') from None
        self._launched = True

    def relaunch(self, *, headless: bool = True) -> bool:
        """浏览器进程退出后重启（0.1.13：避免对死连接无限轮询刷屏）。"""
        try:
            if self.driver is not None:
                self.driver.quit()
        except Exception:  # noqa: BLE001 - 死连接 quit 可能报错，忽略
            pass
        self.driver = None
        self._dialog_root = None
        self._launched = False
        try:
            self.launch(headless=headless)
            self._log('[login] 浏览器已重启')
            return True
        except Exception:  # noqa: BLE001
            self._log("[login] 浏览器重启失败")
            return False


class SwitchTo(Protocol):
    """`driver.switch_to` 的子方法面（名字与 selenium 一致）。"""

    def default_content(self) -> None: ...
    def frame(self, reference: Any) -> None: ...
    def parent_frame(self) -> None: ...
    def new_window(self, type_hint: str) -> Any: ...
    def window(self, window_name: str) -> None: ...


class BrowserPage(Protocol):
    """登录/进游戏路径会用到的 driver 成员面（selenium 同名）。"""

    @property
    def current_url(self) -> str: ...
    @property
    def current_window_handle(self) -> str: ...
    @property
    def window_handles(self) -> list[str]: ...

    switch_to: SwitchTo

    def execute_script(self, script: str, *args: Any) -> Any: ...
    def execute_cdp_cmd(self, cmd: str, cmd_args: dict[str, Any]) -> dict[str, Any]: ...
    def get(self, url: str) -> None: ...
    def quit(self) -> None: ...
    def get_cookies(self) -> list[dict[str, Any]]: ...
    def add_cookie(self, cookie_dict: dict[str, Any]) -> None: ...


#: `driver.switch_to` 的子方法全量（与 app 树实际调用面一致）。
SWITCH_SUBS: tuple[str, ...] = (
    'default_content', 'frame', 'parent_frame', 'new_window', 'window',
)

#: 登录闸（LoginGate）真实调用到的最小集合——协议面只能声明这些，不得让 LoginGate 依赖
#: current_url/get/window_handles/quit，否则缺这些方法的假 driver 会直接 AttributeError
#: （红线：不写适配层）。
REQUIRED_BY_LOGIN_GATE: tuple[str, ...] = ('execute_script', 'switch_to', 'execute_cdp_cmd')

#: selenium 全量面（声明用，不代表登录闸会调用）。
SELENIUM_SURFACE: tuple[str, ...] = (
    'execute_script', 'switch_to', 'execute_cdp_cmd', 'current_url', 'get',
    'current_window_handle', 'window_handles', 'quit', 'get_cookies', 'add_cookie',
)


def _self_check() -> None:
    """导入期自检：REQUIRED_BY_LOGIN_GATE ⊆ SELENIUM_SURFACE。"""
    missing = [name for name in REQUIRED_BY_LOGIN_GATE if name not in SELENIUM_SURFACE]
    if missing:
        raise AssertionError(f"REQUIRED_BY_LOGIN_GATE 不在 SELENIUM_SURFACE 内: {missing}")


_self_check()

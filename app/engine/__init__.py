"""火影日常小助手 · 引擎层（START 云游戏协议层，L1 批 1）。

随包分发到 $APPDEST/engine/；面板/任务层经 `from engine.start_cloud import …` 使用
（APPDEST 在 sys.path 上，scheduler.py 同款机制）。
"""

from engine.browser.page import (  # 阶段 2b-2a：浏览器生命周期与安全参数
    BROWSER_ENV,
    BROWSER_FLAGS,
    ENGINE_MARKER,
    ForbiddenFlagError,
    GAME_ENTRY_URL,
    GAME_PATH,
    LaunchGate,
    PROFILE_ENV,
    START_URL,
    assert_no_bypass,
    resolve_browser,
)
from engine.start_cloud import (  # noqa: F401
    StartCloudController,
)

__all__ = [
    "BROWSER_ENV",
    "BROWSER_FLAGS",
    "ENGINE_MARKER",
    "GAME_ENTRY_URL",
    "GAME_PATH",
    "LaunchGate",
    "PROFILE_ENV",
    "START_URL",
    "StartCloudController",
    "assert_no_bypass",
    "resolve_browser",
]

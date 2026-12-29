"""火影日常小助手 · 引擎层（START 云游戏协议层，L1 批 1）。

随包分发到 $APPDEST/engine/；面板/任务层经 `from engine.start_cloud import …` 使用
（APPDEST 在 sys.path 上，scheduler.py 同款机制）。

阶段 2b-2a 起，浏览器生命周期常量/校验函数定义在 `engine.browser.page`；本包继续
re-export 与基线完全相同的 6 个公开符号（公开 API 不增不减）。
`LaunchGate` 是实现用 mixin（其方法体由 StartCloudController 的门面委托壳调用），
不属公开 API，故不在此导出——需要引用时直接 `from engine.browser.page import LaunchGate`。
"""

from engine.browser.page import (  # noqa: F401
    ForbiddenFlagError,
    GAME_ENTRY_URL,
    START_URL,
    assert_no_bypass,
    resolve_browser,
)
from engine.start_cloud import (  # noqa: F401
    StartCloudController,
)

__all__ = [
    "ForbiddenFlagError",
    "GAME_ENTRY_URL",
    "START_URL",
    "StartCloudController",
    "assert_no_bypass",
    "resolve_browser",
]

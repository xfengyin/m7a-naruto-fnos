"""替换 MFA 上游会写截图的 RetryFailed，并提供最小 StopTaskList。"""

from __future__ import annotations

try:  # CI 未安装 maafw 时仍可导入（真实执行只在 MFA job / 装机环境）
    from maa.context import Context
    from maa.custom_action import CustomAction
except ImportError:  # pragma: no cover - 仅无 maafw 的纯单测环境
    from typing import Any as Context  # type: ignore[assignment]

    class CustomAction:  # type: ignore[no-redef]
        class RunArg:
            pass

        class RunResult:
            def __init__(self, success: bool = True) -> None:
                self.success = success


class StopTaskList(CustomAction):
    """对应 SharedNode.json 的 back_main_screen_failed。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        self.calls += 1
        context.tasker.post_stop()
        return CustomAction.RunResult(success=False)


class RetryFailed(CustomAction):
    """上游会 save_screenshot()/校验配置；spike 改为纯安全失败，不写图不点击。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        self.calls += 1
        return CustomAction.RunResult(success=False)

"""MaaFramework 5.15 CustomController 薄适配；本轮不接 CDP 真机点击。"""

from __future__ import annotations

from typing import Any, Protocol

try:  # CI 未安装 maafw 时仍可导入用于纯状态测试
    from maa.controller import CustomController
except ImportError:  # pragma: no cover - 仅无 maafw 的纯单测环境
    class CustomController:  # type: ignore[no-redef]
        def __init__(self) -> None:
            pass

        def set_screenshot_use_raw_size(self, flag: bool = True) -> bool:
            return True

        def post_connection(self):
            class _Job:
                def wait(self) -> None:
                    return None

            return _Job()

from .geometry import FrameGeometry, GeometryError
from .sources import FrameSource


class ClickSink(Protocol):
    def click(self, x: int, y: int) -> bool:
        ...


class SwipeSink(Protocol):
    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        ...


class DisabledClickSink:
    def click(self, x: int, y: int) -> bool:
        return False


class DisabledSwipeSink:
    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        return False


class RecordingClickSink:
    """离线回放用：只记录反变换后的 raw 坐标，不向浏览器发任何事件。"""

    def __init__(self, source_width: int, source_height: int) -> None:
        self.source_width = source_width
        self.source_height = source_height
        self.points: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> bool:
        if not (0 <= x < self.source_width and 0 <= y < self.source_height):
            return False
        self.points.append((x, y))
        return True


class RecordingSwipeSink:
    def __init__(self, source_width: int, source_height: int) -> None:
        self.source_width = source_width
        self.source_height = source_height
        self.points: list[tuple[int, int, int, int, int]] = []

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        if duration < 0:
            return False
        if not (0 <= x1 < self.source_width and 0 <= x2 < self.source_width
                and 0 <= y1 < self.source_height and 0 <= y2 < self.source_height):
            return False
        self.points.append((x1, y1, x2, y2, duration))
        return True


class StartCloudCustomController(CustomController):
    """把 1280x720 的 MFA 坐标反变换为 raw 截图坐标；所有 Android 启停动作被拒绝。"""

    def __init__(
        self,
        *,
        geometry: FrameGeometry,
        frame_source: FrameSource,
        click_sink: ClickSink | None = None,
        swipe_sink: SwipeSink | None = None,
    ) -> None:
        super().__init__()
        if not isinstance(geometry, FrameGeometry):
            raise TypeError("geometry must be FrameGeometry")
        self.geometry = geometry
        self.frame_source = frame_source
        self.click_sink = click_sink or DisabledClickSink()
        self.swipe_sink = swipe_sink or DisabledSwipeSink()
        self.events: list[str] = []
        self.screencap_count = 0
        self.click_count = 0
        self.swipe_count = 0
        self.last_frame_shape: tuple[int, ...] | None = None
        self.last_error: str | None = None

    def connect(self) -> bool:
        self.events.append("connect")
        return True

    def connected(self) -> bool:
        return True

    def request_uuid(self) -> str:
        return "start-cloud-mfa-spike"

    def get_features(self) -> int:
        # 0 = 不要求 touch_down/move/up 特性，走 click/swipe 回调。
        return 0

    def start_app(self, intent: str) -> bool:
        self.events.append("start_app_blocked")
        return False

    def stop_app(self, intent: str) -> bool:
        self.events.append("stop_app_blocked")
        return False

    def screencap(self) -> Any:
        try:
            raw = self.frame_source.capture()
            normalized = self.geometry.normalize_frame(raw)
        except Exception as exc:
            self.last_error = type(exc).__name__
            raise
        self.screencap_count += 1
        self.last_frame_shape = tuple(int(v) for v in normalized.shape)
        return normalized

    def _advance(self) -> None:
        advance = getattr(self.frame_source, "advance", None)
        if callable(advance):
            advance()

    def click(self, x: int, y: int) -> bool:
        try:
            raw_x, raw_y = self.geometry.map_target_to_source(x, y)
        except GeometryError:
            self.events.append("click_rejected_geometry")
            return False
        ok = bool(self.click_sink.click(raw_x, raw_y))
        if ok:
            self.click_count += 1
            self._advance()
        else:
            self.events.append("click_blocked")
        return ok

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        try:
            raw = (
                *self.geometry.map_target_to_source(x1, y1),
                *self.geometry.map_target_to_source(x2, y2),
                int(duration),
            )
        except GeometryError:
            self.events.append("swipe_rejected_geometry")
            return False
        ok = bool(self.swipe_sink.swipe(*raw))
        if ok:
            self.swipe_count += 1
            self._advance()
        else:
            self.events.append("swipe_blocked")
        return ok

    def touch_down(self, contact: int, x: int, y: int, pressure: int) -> bool:
        self.events.append("touch_blocked")
        return False

    def touch_move(self, contact: int, x: int, y: int, pressure: int) -> bool:
        return False

    def touch_up(self, contact: int) -> bool:
        return False

    def click_key(self, keycode: int) -> bool:
        return False

    def input_text(self, text: str) -> bool:
        return False

    def key_down(self, keycode: int) -> bool:
        return False

    def key_up(self, keycode: int) -> bool:
        return False

    def scroll(self, dx: int, dy: int) -> bool:
        return False

    def relative_move(self, dx: int, dy: int) -> bool:
        return False

    def shell(self, cmd: str, timeout: int) -> str | None:
        return None

    def inactive(self) -> bool:
        return True

    def get_custom_info(self) -> dict[str, Any]:
        return {
            "kind": "start-cloud-mfa-spike",
            "normalized": [self.geometry.target_width, self.geometry.target_height],
            "clicks": self.click_count,
        }

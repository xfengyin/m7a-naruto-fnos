"""START 云游戏原始画面到 MFA 1280x720 坐标系的确定性映射。

不猜测黑边/缩放：content_rect 必须由探针实测，或在明确给出 video 元素矩形和
video 内部尺寸时按 object-fit: contain 计算；宽高比不符合目标画布时直接拒绝。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any


class GeometryError(ValueError):
    """画面几何不满足 16:9 / 边界条件，必须安全停止。"""


def _int(value: Any, name: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise GeometryError(f"{name} 必须是整数")
    if minimum is not None and value < minimum:
        raise GeometryError(f"{name} 不能小于 {minimum}")
    return value


@dataclass(frozen=True)
class FrameGeometry:
    """raw 截图坐标系 → MFA 目标坐标系（默认 1280x720）的裁剪和反变换。"""

    source_width: int
    source_height: int
    content_x: int
    content_y: int
    content_width: int
    content_height: int
    target_width: int = 1280
    target_height: int = 720
    aspect_tolerance: float = 0.01

    def __post_init__(self) -> None:
        for name in ("source_width", "source_height", "content_x", "content_y",
                     "content_width", "content_height", "target_width", "target_height"):
            _int(getattr(self, name), name)
        if not (0 < self.source_width < 65536 and 0 < self.source_height < 65536):
            raise GeometryError("source 尺寸超出范围")
        if self.content_x < 0 or self.content_y < 0:
            raise GeometryError("content 起点不能为负")
        if self.content_width <= 0 or self.content_height <= 0:
            raise GeometryError("content 尺寸必须为正")
        if self.content_x + self.content_width > self.source_width:
            raise GeometryError("content 横向超出 source")
        if self.content_y + self.content_height > self.source_height:
            raise GeometryError("content 纵向超出 source")
        if not (0 < self.target_width < 65536 and 0 < self.target_height < 65536):
            raise GeometryError("target 尺寸超出范围")
        target_ratio = self.target_width / self.target_height
        if abs(target_ratio - 16 / 9) / (16 / 9) > self.aspect_tolerance:
            raise GeometryError(f"target 不是 16:9: {self.target_width}x{self.target_height}")
        content_ratio = self.content_width / self.content_height
        if abs(content_ratio - target_ratio) / target_ratio > self.aspect_tolerance:
            raise GeometryError(
                f"content 不是 16:9: {self.content_width}x{self.content_height}，禁止盲目拉伸")

    @classmethod
    def from_mapping(cls, source_size: tuple[int, int], content_rect: tuple[int, int, int, int],
                     target_size: tuple[int, int] = (1280, 720)) -> "FrameGeometry":
        sw, sh = source_size
        x, y, w, h = content_rect
        tw, th = target_size
        return cls(sw, sh, x, y, w, h, tw, th)

    @classmethod
    def from_video_element(cls, source_size: tuple[int, int],
                           element_rect: tuple[int, int, int, int],
                           video_size: tuple[int, int],
                           *, fit: str = "contain",
                           target_size: tuple[int, int] = (1280, 720)) -> "FrameGeometry":
        """按 <video> 的 CSS 显示框和 videoWidth/videoHeight 求 16:9 内容区。

        仅显式支持 contain。浏览器实际 object-fit 或平台裁切方式不明时必须先用
        探针量出 content_rect 再调用 from_mapping，不能把 1280x633 直接拉伸。
        """
        if fit != "contain":
            raise GeometryError("仅支持 contain；其他 fit 方式请提供实测 content_rect")
        sw, sh = source_size
        ex, ey, ew, eh = element_rect
        vw, vh = video_size
        for name, value in (("source_width", sw), ("source_height", sh), ("element_x", ex),
                            ("element_y", ey), ("element_width", ew), ("element_height", eh)):
            _int(value, name)
        if ew <= 0 or eh <= 0 or ex < 0 or ey < 0 or ex + ew > sw or ey + eh > sh:
            raise GeometryError("video 元素矩形超出 source")
        if not (0 < vw < 65536 and 0 < vh < 65536):
            raise GeometryError("video 内部尺寸超出范围")
        scale = min(ew / vw, eh / vh)
        cw = int(round(vw * scale))
        ch = int(round(vh * scale))
        if cw <= 0 or ch <= 0:
            raise GeometryError("video 内容区尺寸无效")
        x = int(round(ex + (ew - cw) / 2))
        y = int(round(ey + (eh - ch) / 2))
        if x < ex:
            x = ex
        if y < ey:
            y = ey
        tw, th = target_size
        return cls(sw, sh, x, y, cw, ch, tw, th)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FrameGeometry":
        return cls(
            source_width=data["source_width"], source_height=data["source_height"],
            content_x=data["content_x"], content_y=data["content_y"],
            content_width=data["content_width"], content_height=data["content_height"],
            target_width=data.get("target_width", 1280), target_height=data.get("target_height", 720),
        )

    def to_dict(self) -> dict[str, int]:
        data = asdict(self)
        data.pop("aspect_tolerance", None)
        return data

    def crop_box(self) -> tuple[int, int, int, int]:
        return self.content_x, self.content_y, self.content_width, self.content_height

    def map_target_to_source(self, x: float, y: float) -> tuple[int, int]:
        """MFA 目标坐标（click/swipe 回调坐标）反变换到原始截图坐标。"""
        if not (isinstance(x, (int, float)) and isinstance(y, (int, float))):
            raise GeometryError("坐标必须是数字")
        if not (math.isfinite(x) and math.isfinite(y)):
            raise GeometryError("坐标必须是有限数")
        if not (0 <= x < self.target_width and 0 <= y < self.target_height):
            raise GeometryError(f"目标坐标越界: ({x}, {y})")
        sx = self.content_x + x * self.content_width / self.target_width
        sy = self.content_y + y * self.content_height / self.target_height
        rx = int(math.floor(sx + 0.5))
        ry = int(math.floor(sy + 0.5))
        if not (self.content_x <= rx < self.content_x + self.content_width):
            raise GeometryError("反变换后横向越界")
        if not (self.content_y <= ry < self.content_y + self.content_height):
            raise GeometryError("反变换后纵向越界")
        return rx, ry

    def normalize_frame(self, frame: Any) -> Any:
        """裁剪并缩放到 target，返回 BGR uint8 ndarray；任何尺寸不符直接拒绝。"""
        try:
            import numpy as np
            from PIL import Image
        except ImportError as exc:
            raise GeometryError("normalize_frame 需要 numpy 与 Pillow（仅在 MFA CI/运行环境安装）") from exc
        arr = np.asarray(frame)
        if arr.ndim != 3 or arr.shape[2] not in (3, 4):
            raise GeometryError(f"画面通道数不符: {arr.shape}")
        if arr.shape[0] != self.source_height or arr.shape[1] != self.source_width:
            raise GeometryError(
                f"画面尺寸不符: got {arr.shape[1]}x{arr.shape[0]}, "
                f"expect {self.source_width}x{self.source_height}")
        bgr = np.array(arr[:, :, :3], dtype=np.uint8, copy=True)
        if (self.content_x == 0 and self.content_y == 0
                and self.content_width == self.source_width
                and self.content_height == self.source_height
                and self.target_width == self.source_width
                and self.target_height == self.source_height):
            return bgr
        rgb = bgr[:, :, ::-1]
        image = Image.fromarray(rgb, mode="RGB")
        x, y, w, h = self.crop_box()
        image = image.crop((x, y, x + w, y + h))
        image = image.resize((self.target_width, self.target_height), Image.Resampling.LANCZOS)
        out = np.asarray(image, dtype=np.uint8)[:, :, ::-1]
        return np.ascontiguousarray(out)

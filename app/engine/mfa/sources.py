"""离线帧来源：只从调用方给定的 private 帧文件读取，不落盘、不写日志内容。"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Protocol, Sequence

try:  # CI 无 numpy 的纯状态测试可导入本模块；真正取帧时才需要 numpy
    import numpy as np
except ImportError:  # pragma: no cover - 仅无 numpy 的单测环境
    np = None  # type: ignore[assignment]


class FrameSourceError(RuntimeError):
    pass


class FrameSource(Protocol):
    def capture(self) -> np.ndarray:
        ...


class StaticFrameSource:
    def __init__(self, frame: np.ndarray) -> None:
        self._frame = np.array(frame, copy=True)

    def capture(self) -> np.ndarray:
        return np.array(self._frame, copy=True)


def load_bgr(path: Path) -> np.ndarray:
    try:
        from PIL import Image
    except ImportError as exc:
        raise FrameSourceError("读取离线帧需要 Pillow（仅在 MFA CI/运行环境安装）") from exc
    try:
        with Image.open(path) as image:
            rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    except Exception as exc:
        raise FrameSourceError("离线帧读取失败") from exc
    return np.ascontiguousarray(rgb[:, :, ::-1])


class ImageSequenceSource:
    """按文件顺序回放离线截图；每次成功点击/滑动后可推进到下一帧。"""

    SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp")

    def __init__(self, paths: Sequence[Path], *, advance_on_action: bool = True) -> None:
        self._paths = [Path(p) for p in paths]
        if not self._paths:
            raise FrameSourceError("离线帧列表为空")
        for path in self._paths:
            if not path.is_file():
                raise FrameSourceError("离线帧文件不存在")
        self._index = 0
        self.advance_on_action = advance_on_action

    @classmethod
    def from_directory(cls, directory: Path, *, advance_on_action: bool = True) -> "ImageSequenceSource":
        base = Path(directory)
        if not base.is_dir():
            raise FrameSourceError("离线帧目录不存在")
        if stat.S_IMODE(base.stat().st_mode) & 0o077:
            raise FrameSourceError("离线帧目录必须是 private/0700（不允许组/其他人可读）")
        paths = sorted(p for p in base.iterdir()
                       if p.is_file() and p.suffix.lower() in cls.SUFFIXES)
        return cls(paths, advance_on_action=advance_on_action)

    def capture(self) -> np.ndarray:
        return load_bgr(self._paths[self._index])

    def advance(self) -> None:
        if self.advance_on_action:
            self._index = min(self._index + 1, len(self._paths) - 1)

    @property
    def frame_count(self) -> int:
        return len(self._paths)

    @property
    def current_index(self) -> int:
        return self._index

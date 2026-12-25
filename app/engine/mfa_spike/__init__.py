"""MFA-1 最小 spike：只复用 MFA 的 mail pipeline，不含 CDP 真机点击。

模块导入不依赖 maafw；需要 MaaFramework 的部分在 controller/runner 中懒导入。
"""

from .geometry import FrameGeometry, GeometryError

__all__ = ["FrameGeometry", "GeometryError"]

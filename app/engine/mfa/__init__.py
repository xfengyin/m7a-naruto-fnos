"""MFA 三任务执行层（mail / chest / sign）：复用 MaaFramework 5.15 与 MaaAutoNaruto 闭包。

模块导入不依赖 maafw（纯状态/几何单测可在无 maafw 环境运行）；真正执行在
controller/runner 内懒导入 maafw。第二道自动点击不进关键路径。
"""

from .geometry import FrameGeometry, GeometryError

__all__ = ["FrameGeometry", "GeometryError"]

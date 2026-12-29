"""引擎进游戏与回页层（阶段 2b-2b）：enter_game / back_nav 两组方法体。

方法体从 `app/engine/start_cloud.py` 逐字搬入（结构不变，行为逐字节等价）；
`StartCloudController` 保留同名委托壳（parity 方法面），并通过 mixin 继承本包实现。
分层：与 `engine.start_auth.controller` 同为 L3（闸门层），只依赖 L1/L2。
"""
from __future__ import annotations

__all__ = ["back_nav", "launch"]

"""面板 host 命名空间桥（阶段 3a / CHIEF-rulings §5.34 第 1 条）。

兄弟模块（`panel_kit/*.py`）不 `import panel`，而是经 `host.<name>` 晚绑定读取入口
`panel.py` 的全局（26 个被打桩的入口名字与后续搬出的常量）。

约束：
- `bind_host` 只接受命名空间**字典**——入口传 `globals()`，**不碰 `sys.modules`**。
  面板有三种加载方式（pytest 正常 import / `spec_from_file_location` 无包加载 / `__main__` 脚本），
  其中按路径加载**不会**把模块注册进 `sys.modules`，`sys.modules[__name__]` 会 KeyError；
  模块的 `__dict__` 就是 `globals()`，绑定字典同样保留晚绑定语义。
- 读取是晚绑定的：`host.now_text` 每次访问都回落到入口命名空间当前值，
  因此测试对 `panel.<name>` 的 monkeypatch 天然可见（无需重绑）。
- 名字不存在时抛 `AttributeError`（不得抛 KeyError）。
- 动态分派用 `resolve(name)`（阶段 3b / §5.46 第 4 条）：与 `getattr(host, name)` 同义，
  供 `Handler.do_GET`/`do_POST` 按表里的 handler 名取入口函数，替代原 `globals()[name]`。
- 本模块只有常量与纯函数，模块级零 I/O、零环境变量读取（方案 §2.3 规则 ② 的前置口径）。
"""
from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

#: 入口命名空间（`panel.py` 的 `globals()`）；未绑定时为空字典。
_NS: MutableMapping[str, Any] = {}

def bind_host(namespace: MutableMapping[str, Any]) -> None:
    """绑定入口命名空间（入口调用 `bind_host(globals())`）。

    同一进程多次加载入口时以最后一次为准（每份入口加载完各自绑定自己的 `globals()`）。
    """
    global _NS
    if not isinstance(namespace, MutableMapping):
        raise TypeError("bind_host 需要命名空间字典（传 globals()），收到 %s" % type(namespace).__name__)
    _NS = namespace

def bound() -> bool:
    """是否已绑定入口命名空间（自证用例与排查用）。"""
    return bool(_NS)

def resolve(name: str) -> Any:
    """按名字取入口命名空间的绑定（动态分派用，等价于 `getattr(host, name)`）：找不到抛 AttributeError。"""
    try:
        return _NS[name]
    except KeyError:
        raise AttributeError("panel_kit.host 未解析到入口名字：%s" % name) from None

def __getattr__(name: str) -> Any:
    """模块属性回落到入口命名空间（晚绑定）；不存在抛 AttributeError。"""
    if name.startswith("__"):
        raise AttributeError(name)
    try:
        return _NS[name]
    except KeyError:
        raise AttributeError("panel_kit.host 未绑定或入口命名空间缺此名字：%s" % name) from None

"""浏览器页面协议（阶段 2a）：与 selenium Web Driver 同名的最小协议声明。

用途：把「登录闸真实用到的 driver 成员面」变成可引用的常量与类型，供分层门禁/自测作
唯一出处；**不是**运行时适配层，也**不做** isinstance 检查（假 driver 无需改动即满足）。
命名约定：`tests/fake_driver.py` 已有裸名 `Page`/`Window`/`_SwitchTo`，故协议类型不叫
`Page`（CHIEF-rulings §5.20 第 5 条）。
"""
from __future__ import annotations

from typing import Any, Protocol


class SwitchTo(Protocol):
    """`driver.switch_to` 的子方法面（名字与 selenium 一致）。"""

    def default_content(self) -> None: ...
    def frame(self, reference: Any) -> None: ...
    def parent_frame(self) -> None: ...
    def new_window(self, type_hint: str) -> Any: ...
    def window(self, window_name: str) -> None: ...


class BrowserPage(Protocol):
    """登录/进游戏路径会用到的 driver 成员面（selenium 同名）。"""

    @property
    def current_url(self) -> str: ...
    @property
    def current_window_handle(self) -> str: ...
    @property
    def window_handles(self) -> list[str]: ...

    switch_to: SwitchTo

    def execute_script(self, script: str, *args: Any) -> Any: ...
    def execute_cdp_cmd(self, cmd: str, cmd_args: dict[str, Any]) -> dict[str, Any]: ...
    def get(self, url: str) -> None: ...
    def quit(self) -> None: ...
    def get_cookies(self) -> list[dict[str, Any]]: ...
    def add_cookie(self, cookie_dict: dict[str, Any]) -> None: ...


#: `driver.switch_to` 的子方法全量（与 app 树实际调用面一致）。
SWITCH_SUBS: tuple[str, ...] = (
    'default_content', 'frame', 'parent_frame', 'new_window', 'window',
)

#: 登录闸（LoginGate）真实调用到的最小集合——协议面只能声明这些，不得让 LoginGate 依赖
#: current_url/get/window_handles/quit，否则缺这些方法的假 driver 会直接 AttributeError
#: （红线：不写适配层）。
REQUIRED_BY_LOGIN_GATE: tuple[str, ...] = ('execute_script', 'switch_to', 'execute_cdp_cmd')

#: selenium 全量面（声明用，不代表登录闸会调用）。
SELENIUM_SURFACE: tuple[str, ...] = (
    'execute_script', 'switch_to', 'execute_cdp_cmd', 'current_url', 'get',
    'current_window_handle', 'window_handles', 'quit', 'get_cookies', 'add_cookie',
)


def _self_check() -> None:
    """导入期自检：REQUIRED_BY_LOGIN_GATE ⊆ SELENIUM_SURFACE。"""
    missing = [name for name in REQUIRED_BY_LOGIN_GATE if name not in SELENIUM_SURFACE]
    if missing:
        raise AssertionError(f"REQUIRED_BY_LOGIN_GATE 不在 SELENIUM_SURFACE 内: {missing}")


_self_check()

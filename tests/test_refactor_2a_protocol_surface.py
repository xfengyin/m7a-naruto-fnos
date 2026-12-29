"""阶段 2a 守卫 L8：Page 协议实采面必须与 LoginGate 真实调用面一致。

背景（CHIEF-rulings §5.20 第 2 条）：协议只声明登录组真实用到的 driver 成员，
**不得**让 LoginGate 依赖 current_url / get / window_handles / quit——19 个假 driver
里有 5 个根本没有这些成员，一旦新增即 AttributeError（红线：不写适配层）。

本文件是「运行时/结构」侧守卫，与门禁 `scripts/check_layering.py` 的 L-1/L-3 独立：
门禁守分层方向，本文件守协议面本身。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "app" / "engine" / "start_auth" / "controller.py"
PAGE = ROOT / "app" / "engine" / "browser" / "page.py"


def _class(tree: ast.Module, name: str) -> ast.ClassDef:
    return next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)


def _gate_usage() -> tuple[set[str], set[str]]:
    """LoginGate 内 self.driver.<成员> 与 self.driver.switch_to.<子法> 的实采集合。"""
    cls = _class(ast.parse(CONTROLLER.read_text(encoding="utf-8")), "LoginGate")
    members: set[str] = set()
    subs: set[str] = set()
    for n in ast.walk(cls):
        if not (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Attribute)):
            continue
        mid, leaf = n.value, n.attr
        # self.driver.<member>
        if isinstance(mid, ast.Attribute) and isinstance(mid.value, ast.Name) \
                and mid.value.id == "self" and mid.attr == "driver":
            members.add(leaf)
        # self.driver.switch_to.<sub>
        if isinstance(mid, ast.Attribute) and isinstance(mid.value, ast.Attribute) \
                and isinstance(mid.value.value, ast.Name) and mid.value.value.id == "self" \
                and mid.value.attr == "driver" and mid.attr == "switch_to":
            subs.add(leaf)
    return members, subs


@pytest.mark.parametrize("const", ["REQUIRED_BY_LOGIN_GATE", "SWITCH_SUBS", "SELENIUM_SURFACE"])
def test_protocol_constants_are_tuples_of_str(const: str) -> None:
    ns: dict = {}
    exec(PAGE.read_text(encoding="utf-8"), ns)  # 模块含导入期自检
    value = ns[const]
    assert isinstance(value, tuple) and all(isinstance(x, str) for x in value)


def test_required_by_login_gate_equals_real_usage() -> None:
    """协议最小集合 == LoginGate 实采成员面（不多不少）。"""
    from engine.browser.page import REQUIRED_BY_LOGIN_GATE

    members, _ = _gate_usage()
    assert members == set(REQUIRED_BY_LOGIN_GATE)


def test_switch_subs_cover_real_usage() -> None:
    """SWITCH_SUBS 覆盖 LoginGate 实采的 switch_to 子法。"""
    from engine.browser.page import SWITCH_SUBS

    _, subs = _gate_usage()
    assert subs <= set(SWITCH_SUBS)


def test_forbidden_surface_absent_from_login_gate() -> None:
    """禁止面：LoginGate 不得调用这些 selenium 成员（部分假 driver 没有它们）。"""
    members, subs = _gate_usage()
    forbidden = {"current_url", "get", "window_handles", "quit", "current_window_handle",
                 "get_cookies", "add_cookie"}
    assert members.isdisjoint(forbidden), f"LoginGate 新增了禁止面成员: {members & forbidden}"
    assert subs <= {"default_content", "frame", "parent_frame", "new_window", "window"}


def test_selenium_surface_is_superset_of_required() -> None:
    from engine.browser.page import REQUIRED_BY_LOGIN_GATE, SELENIUM_SURFACE

    assert set(REQUIRED_BY_LOGIN_GATE) <= set(SELENIUM_SURFACE)


def test_no_shim_or_adapter_in_page_module() -> None:
    """协议模块只允许 Protocol 声明：方法体必须是 `...`，不得继承 selenium。

    F4（§5.27 第 3 条）：此前「禁函数实现体」实际未断言（注入 shim 仍绿）；
    现逐一断言协议类内每个 FunctionDef 的 body 恰为 [Expr(Constant(Ellipsis))]，
    基类判断同时覆盖 ast.Name 与 ast.Attribute（如 selenium.webdriver.Chrome）形态。
    """
    tree = ast.parse(PAGE.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef):
            for b in n.bases:
                src = ast.unparse(b)
                assert "selenium" not in src.lower() and not src.endswith("WebDriver"), \
                    f"page.py 不得继承 selenium 类型（{src}，那是适配层）"
            for m in n.body:
                if isinstance(m, ast.FunctionDef):
                    body = m.body
                    is_ellipsis = (len(body) == 1 and isinstance(body[0], ast.Expr)
                                  and isinstance(body[0].value, ast.Constant)
                                  and body[0].value.value is Ellipsis)
                    assert is_ellipsis or n.name == "LaunchGate", \
                        f"page.py 协议方法 {n.name}.{m.name} 出现实现体（协议只允许 `...`；LaunchGate 混入除外，实现即委托 wall）"

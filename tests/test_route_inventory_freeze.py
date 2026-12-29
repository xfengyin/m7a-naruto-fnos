"""红线「不新增任何 HTTP 路由」的守卫补充（§5.39 M2 / §5.40 M3）。

背景：红线 8 原本由 `tests/snapshots/test_snapshot_routes.py` 的
`assert len(routes) == META["count"] == 65` 在 CI **panel 片**守着（`run_test_shard.py --list` 可核）。
本文件的增量是：4 条内存变异负控 + 明示 GET 表 / POST AST 两个来源 + 顶层可见性；
不是「首次加守卫」，既有快照守卫仍然存在并生效。

口径：
- 路由清单由 `freeze_kit.extract_routes` 统一提取，**两个来源都计入**：
  GET 段来自显式分发表 `_GET_ROUTES`，POST 段来自分发表 `_POST_ROUTES`（表外分支 fail-loud）；
- 阶段 3b 起 `Handler` 与分发表已搬出 `panel.py`（首个是 `panel_kit/http.py`），
  故扫描集改为 `freeze_kit.panel_sources()`（`panel.py` 优先 + 全部 `panel_kit/**/*.py`）；
- 总数必须 65（GET 33 + POST 32），且与 `tests/snapshots/golden/routes.json` 逐条相等（含顺序）；
- 负控：GET 表新增一条 / do_GET 出现表外手写分支 / POST 新增一条 / POST 表新增一条，四种注入都必须变红。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

GOLDEN = fk.REPO / "tests" / "snapshots" / "golden" / "routes.json"
SOURCES = fk.panel_sources()
# 承载 `Handler` 与两张分发表的那一份源码（3b 起是 panel_kit/http.py；负控注入在它上面做）。
HTTP_IDX = next(i for i, src in enumerate(SOURCES)
                if "class Handler" in src and "_GET_ROUTES" in src and "_POST_ROUTES" in src)


def _mutate(old: str, new: str) -> list[str]:
    """在承载锚点的那份源码里做一次替换（锚点必须唯一，否则判失效）。"""
    mutated = list(SOURCES)
    assert mutated[HTTP_IDX].count(old) == 1, "注入锚点失效"
    mutated[HTTP_IDX] = mutated[HTTP_IDX].replace(old, new, 1)
    return mutated


def _golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_route_inventory_is_65_get33_post32() -> None:
    """路由总数固定 65 = GET 33 + POST 32（两个来源都被数到）。"""
    routes = fk.extract_routes(SOURCES)
    assert len(routes) == 65, routes
    by_method = {}
    for method, _op, _path in routes:
        by_method[method] = by_method.get(method, 0) + 1
    assert by_method == {"GET": 33, "POST": 32}


def test_route_inventory_equals_frozen_golden() -> None:
    """路由清单与阶段 0 冻结的 goldens/routes.json 逐条相等（含顺序）。"""
    assert fk.extract_routes(SOURCES) == _golden()["routes"]


def test_negative_control_get_table_extra_entry_turns_red() -> None:
    """负控①：往 `_GET_ROUTES` 表加一条路由 → 清单变 66 条、与金样不等（断言必红）。"""
    mutated = _mutate(
        '    ("/logout", "get_logout", True),\n',
        '    ("/logout", "get_logout", True),\n    ("/sneaky", "get_sneaky", True),\n',
    )
    routes = fk.extract_routes(mutated)
    assert len(routes) == 66
    assert routes != _golden()["routes"]


def test_negative_control_handwritten_get_branch_turns_red() -> None:
    """负控②：`do_GET` 出现分发表之外的手写分支 → fail-loud（AssertionError，不再静默丢失）。"""
    mutated = _mutate(
        "        path = urlparse(self.path).path\n        route = _match_get(path)",
        '        path = urlparse(self.path).path\n'
        '        if path == "/sneaky-handwritten":\n'
        '            self.send_text(200, "x")\n'
        "            return\n"
        "        route = _match_get(path)",
    )
    with pytest.raises(AssertionError) as excinfo:
        fk.extract_routes(mutated)
    assert "sneaky-handwritten" in str(excinfo.value)


def test_negative_control_post_branch_turns_red() -> None:
    """负控③：`do_POST` 出现分发表之外的手写分支 → fail-loud（与 GET 同口径）。"""
    mutated = _mutate(
        '    def do_POST(self):\n        path = urlparse(self.path).path\n',
        '    def do_POST(self):\n'
        "        path = urlparse(self.path).path\n"
        '        if path == "/sneaky-post":\n'
        '            self.send_json(200, {"ok": True})\n'
        "            return\n",
    )
    with pytest.raises(AssertionError) as excinfo:
        fk.extract_routes(mutated)
    assert "sneaky-post" in str(excinfo.value)


def test_negative_control_post_table_extra_entry_turns_red() -> None:
    """负控④：往 `_POST_ROUTES` 表加一条路由 → 清单变 66 条、与金样不等。"""
    mutated = _mutate(
        '    ("/api/update", "post_api_update", True),\n',
        '    ("/api/update", "post_api_update", True),\n    ("/api/sneaky", "post_api_sneaky", True),\n',
    )
    routes = fk.extract_routes(mutated)
    assert len(routes) == 66
    assert routes != _golden()["routes"]

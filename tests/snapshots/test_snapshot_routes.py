"""快照：路由表 65 条 = GET 33 + POST 32，不增不减、顺序不变（切片 0.2 交付 4）。

提取口径：do_GET / do_POST 内所有 `if path == "X"` / `if path.startswith("X")` 分支（含嵌套在
`if not self.is_authed()` 里的 `/api/` 前缀分支），按源码顺序，不存行号。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import freeze_kit as fk  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "golden" / "routes.json"
META = json.loads(GOLDEN.read_text(encoding="utf-8"))


def _routes():
    return fk.extract_routes(fk.PANEL_PY.read_text(encoding="utf-8"))


def test_route_table_is_frozen():
    assert _routes() == META["routes"]


def test_route_counts_are_65_get33_post32():
    routes = _routes()
    assert len(routes) == META["count"] == 65
    by_method = {}
    for method, _, _ in routes:
        by_method[method] = by_method.get(method, 0) + 1
    assert by_method == META["by_method"] == {"GET": 33, "POST": 32}


def test_route_table_has_no_duplicate_branch():
    routes = _routes()
    pairs = [(method, op, path) for method, op, path in routes]
    assert len(set(pairs)) == len(pairs)
    for method, op, path in routes:
        assert method in ("GET", "POST")
        assert op in ("==", "startswith")
        assert path.startswith("/")

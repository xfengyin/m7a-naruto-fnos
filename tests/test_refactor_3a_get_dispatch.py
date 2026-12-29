"""阶段 3a · PR-3a-4 守卫：`do_GET` 分派的顺序、前缀优先级与 `/api/` 只判 401。

依据：清单 `stage3a-extraction-list.md` §4.2 注（三条必须逐字核的等价点）、裁定 §5.37 第 4 条。

- 分发表 `_GET_ROUTES` 必须与 `panel_kit.routes.ROUTES` 的 GET 段逐条相等（顺序 + 值）；
- `_match_get` 按源码顺序匹配，前缀路由只有 `/assets/poses/`；
- `/api/` 只用于未登录 401 判定，**不参与分派**（负控：把它放回分派会把 `/api/status` 错配成 `get_api`）；
- `do_GET` ≤ 40 行；33 个 handler 全部存在且可调用。
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

PANEL = fk.PANEL_PY


def _load_panel(tmp_path: Path):
    return fk.load_panel(tmp_path)


def _routes_module():
    spec = importlib.util.spec_from_file_location("routes_probe_3a4", PANEL.parent / "panel_kit" / "routes.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _ro_get_routes(panel):
    return [(p, h, a) for m, p, h, a, _i in _routes_module().ROUTES if m == "GET"]


def test_get_table_matches_routes_get_slice(tmp_path: Path) -> None:
    """分发表与 ROUTES 的 GET 段逐条相等（顺序与值），共 33 条。"""
    panel = _load_panel(tmp_path)
    expected = tuple(_ro_get_routes(panel))
    assert panel._GET_ROUTES == expected
    assert len(panel._GET_ROUTES) == 33


def test_get_table_has_one_prefix_route_and_api_is_not_dispatched(tmp_path: Path) -> None:
    """前缀路由只有 `/assets/poses/`；`/api/` 在表中但被排除在分派之外。"""
    panel = _load_panel(tmp_path)
    prefixes = [r[0] for r in panel._GET_ROUTES if r[0].endswith("/") and r[0] != "/"]
    assert prefixes == ["/api/", "/assets/poses/"]
    assert panel._GET_NON_DISPATCH == frozenset({"/api/"})


def test_match_get_order_and_prefix_priority(tmp_path: Path) -> None:
    """精确路由不被前缀吞掉；前缀路由按 startswith 命中；`/api/` 不参与分派。"""
    panel = _load_panel(tmp_path)
    assert panel._match_get("/assets/avatar.png") == ("get_assets_avatar_png", True)
    assert panel._match_get("/assets/poses/maid.webp") == ("get_assets_poses", True)
    assert panel._match_get("/") == ("get_index", True)
    assert panel._match_get("/healthz") == ("get_healthz", False)
    # `/api/status` 走精确路由，而不是 `/api/` 前缀
    assert panel._match_get("/api/status") == ("get_api_status", True)
    # 未知 /api/ 路径不命中任何分派（后续由未登录 401 / 已登录 404 处理）
    assert panel._match_get("/api/not-a-route") is None
    assert panel._match_get("/not-a-route") is None


def test_api_prefix_in_dispatch_would_misroute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """负控（顺序/优先级打乱即红）：把 `/api/` 放回分派，`/api/status` 会被错配成 `get_api`。"""
    panel = _load_panel(tmp_path)
    assert panel._match_get("/api/status") == ("get_api_status", True)
    monkeypatch.setattr(panel, "_GET_NON_DISPATCH", frozenset())
    misrouted = panel._match_get("/api/status")
    assert misrouted == ("get_api", False), misrouted
    assert misrouted != ("get_api_status", True), "负控未生效：/api/ 未被视为前缀"


def test_all_get_handlers_exist_and_are_callable(tmp_path: Path) -> None:
    """33 条 GET 路由的处理函数都存在（`/api/` 无分支、不要求 handler 存在）。"""
    panel = _load_panel(tmp_path)
    missing = [h for p, h, _a in panel._GET_ROUTES
               if p not in panel._GET_NON_DISPATCH and not callable(getattr(panel, h, None))]
    assert missing == []


def test_do_get_is_short() -> None:
    """`do_GET` 方法体 ≤ 40 行（清单 §4.2 目标）。"""
    tree = ast.parse(PANEL.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "do_GET")
    lines = fn.end_lineno - fn.lineno + 1
    assert lines <= 40, f"do_GET 仍为 {lines} 行"

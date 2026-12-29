"""阶段 3a · PR-3a-5 守卫：`do_POST` 分派表、鉴权闸顺序、8 条幂等路由与 ≤40 行。

依据：清单 §4.1/§4.2、裁定 §5.40（M1/M2 口径复用）、§5.41（POST 对称扩展 `extract_routes`）。

- `_POST_ROUTES` 与 `panel_kit.routes.ROUTES` 的 POST 段逐条相等（32 条，`/login` 唯一 needs_auth=False）；
- 32 个 handler 全部存在且可调用；
- `do_POST` ≤ 40 行；
- 8 条幂等路由（ROUTES 的 idempotent=True）全部在表内，且搬移后调用形态不变（由 `run_idempotent` 运行时用例覆盖）。
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

PANEL = fk.PANEL_PY


def _routes_module():
    spec = importlib.util.spec_from_file_location("routes_probe_3a5", PANEL.parent / "panel_kit" / "routes.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _ro_post_routes():
    return [(p, h, a) for m, p, h, a, _i in _routes_module().ROUTES if m == "POST"]


def test_post_table_matches_routes_post_slice(tmp_path: Path) -> None:
    panel = fk.load_panel(tmp_path)
    expected = tuple(_ro_post_routes())
    assert panel._POST_ROUTES == expected
    assert len(panel._POST_ROUTES) == 32
    assert [p for p, _h, a in panel._POST_ROUTES if not a] == ["/login"]


def test_post_by_path_is_index_of_table(tmp_path: Path) -> None:
    panel = fk.load_panel(tmp_path)
    assert panel._POST_BY_PATH["/login"] == ("post_login", False)
    assert panel._POST_BY_PATH["/api/task/start"] == ("post_api_task_start", True)
    assert panel._POST_BY_PATH.get("/not-a-post-route") is None


def test_post_handlers_exist_and_are_callable(tmp_path: Path) -> None:
    panel = fk.load_panel(tmp_path)
    missing = [h for _p, h, _a in panel._POST_ROUTES if not callable(getattr(panel, h, None))]
    assert missing == []


def test_idempotent_routes_are_in_table(tmp_path: Path) -> None:
    """8 条幂等路由（ROUTES 标记）全部登记在 POST 分发表里，一条不少。"""
    panel = fk.load_panel(tmp_path)
    idem = [p for m, p, _h, _a, i in _routes_module().ROUTES if m == "POST" and i]
    assert len(idem) == 8, idem
    table_paths = {p for p, _h, _a in panel._POST_ROUTES}
    assert set(idem) <= table_paths


def test_do_post_is_short() -> None:
    tree = ast.parse(PANEL.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "do_POST")
    lines = fn.end_lineno - fn.lineno + 1
    assert lines <= 40, f"do_POST 仍为 {lines} 行"

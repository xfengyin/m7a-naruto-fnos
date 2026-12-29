"""阶段 3b-0 · B2 负控：4 个门禁自测夹具在「目标函数挪到另一文件」后仍须工作。

背景：3b 会把 `panel.py` 的函数搬到 `panel_kit/views/*`、`services/*`、`http.py`；
对偶夹具若还钉 `app/panel/panel.py`，搬移后会静默失效（PR #80 的 M1 同型）。
本用例把目标定义从原文件挪到新文件，先确认门禁判定不受搬移影响，
再调用该门禁的注入夹具，确认仍能定位到新文件并把判定打红。
"""
from __future__ import annotations

import ast
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import _gate_kit as kit  # noqa: E402
import check_bind_default as gate_bind  # noqa: E402
import check_collect_mutex as gate_mutex  # noqa: E402
import check_log_source as gate_log  # noqa: E402
import check_qr_robustness as gate_qr  # noqa: E402

CASES = [
    ("bind_default/allow_lan", gate_bind, "allow_lan", "_inject_lan_false", False),
    ("bind_default/BIND", gate_bind, "BIND", "_inject_bind_nolan", True),
    ("collect_mutex/get_api_status", gate_mutex, "get_api_status", "_inject_nostatus", False),
    ("log_source/latest_log", gate_log, "latest_log", "_inject_break_real", False),
    ("qr_robustness/start_task", gate_qr, "start_task", "_inject_popen_no_u", False),
    ("qr_robustness/cleanup_browser", gate_qr, "cleanup_browser", "_inject_cleanup_no_private", False),
]


def _move_definition(root: Path, name: str, *, assignment: bool) -> tuple[Path, Path]:
    """把名为 name 的函数/赋值从原文件搬到 app/panel/panel_kit/moved_<name>.py。"""
    tree = kit.Tree(root)
    source = None
    for py in tree.files:
        mod, _ = tree.parsed(py)
        for node in ast.walk(mod):
            hit = (isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets)) if assignment \
                else (isinstance(node, ast.FunctionDef) and node.name == name)
            if hit:
                text = py.read_text(encoding="utf-8")
                segment = ast.get_source_segment(text, node)
                assert segment, "取不到源码片段: %s" % name
                source = (py, text, segment)
                break
        if source:
            break
    assert source is not None, "全树找不到 %s" % name
    py, text, segment = source
    assert text.count(segment) == 1, "源码片段不唯一"
    py.write_text(text.replace(segment, "", 1), encoding="utf-8")
    dest = root / "app" / "panel" / "panel_kit" / ("moved_%s.py" % name.lstrip("_"))
    dest.write_text(segment + "\n", encoding="utf-8")
    return py, dest


@pytest.mark.parametrize("label,gate,name,fixture,assignment", CASES, ids=[c[0] for c in CASES])
def test_fixture_still_works_after_moving_definition(label, gate, name, fixture, assignment) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        shutil.copytree(REPO / "app", root / "app",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for extra in ("cmd", "packaging"):
            if (REPO / extra).is_dir():
                shutil.copytree(REPO / extra, root / extra)
        origin, dest = _move_definition(root, name, assignment=assignment)
        assert dest.is_file()
        assert gate.findings(root) == [], f"仅搬移 {name} 不应改变门禁判定：{gate.findings(root)}"
        getattr(gate, fixture)(root)
        after = gate.findings(root)
        assert after, f"{label}: 函数搬到 {dest.name} 后夹具 {fixture} 失效（应仍打红）"

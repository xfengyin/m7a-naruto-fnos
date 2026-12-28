"""守卫（测试计划 1.4-4）：app/panel/** 不得出现相对导入；兄弟模块不得从自身 __file__ 派生路径。

- 相对导入（level > 0 的 ImportFrom）在「按路径加载 panel.py」的 16 个测试文件里会失效，
  所以拆分后的兄弟模块只能用绝对名字导入。
- 兄弟模块 app/panel/panel_kit/** 内不得出现 __file__：数据目录等路径只能由入口 panel.py 传入，
  否则模块被别的入口加载时会指向错误位置。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

KIT_DIR = fk.PANEL_DIR / "panel_kit"


def kit_files() -> list[Path]:
    return sorted(KIT_DIR.rglob("*.py")) if KIT_DIR.is_dir() else []


def relative_import_violations(tree: ast.AST) -> list[str]:
    return ["%d: from %s%s import ..." % (node.lineno, "." * node.level, node.module or "")
            for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level > 0]


def dunder_file_violations(tree: ast.AST) -> list[str]:
    return ["%d: 使用 __file__" % node.lineno
            for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "__file__"]


def panel_python_files() -> list[str]:
    return sorted(str(p.relative_to(fk.REPO)) for p in fk.PANEL_DIR.rglob("*.py"))


def test_guard_covers_panel_and_scheduler_entries():
    files = panel_python_files()
    assert "app/panel/panel.py" in files
    assert "app/panel/scheduler.py" in files


@pytest.mark.parametrize("rel", panel_python_files())
def test_no_relative_import(rel):
    tree = ast.parse((fk.REPO / rel).read_text(encoding="utf-8"))
    assert relative_import_violations(tree) == [], "%s 使用了相对导入" % rel


@pytest.mark.parametrize("rel", [str(p.relative_to(fk.REPO)) for p in kit_files()])
def test_panel_kit_module_does_not_derive_paths_from_dunder_file(rel):
    tree = ast.parse((fk.REPO / rel).read_text(encoding="utf-8"))
    assert dunder_file_violations(tree) == [], "%s 不得从自身 __file__ 派生路径" % rel


def test_checker_self_test():
    bad = ast.parse("from . import x\nfrom ..panel import DATA\nfrom panel_kit import y\nimport os\n")
    assert relative_import_violations(bad) == ["1: from . import ...", "2: from ..panel import ..."]
    assert relative_import_violations(ast.parse("from pathlib import Path\nimport panel\n")) == []
    assert dunder_file_violations(ast.parse("from pathlib import Path\nDATA = Path(__file__).resolve().parent\n")) \
        == ["2: 使用 __file__"]
    assert dunder_file_violations(ast.parse("import os\nHERE = os.path.dirname(os.path.abspath(__file__))\n")) \
        == ["2: 使用 __file__"]
    assert dunder_file_violations(ast.parse("DATA = None\n")) == []

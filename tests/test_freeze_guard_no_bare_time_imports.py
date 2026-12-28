"""守卫（测试计划 1.4-1 / 1.4-2）：app/**/*.py 在导入期不得把被桩的名字绑定成裸名字。

今天测试对 panel.time.sleep / panel.subprocess.Popen / panel.subprocess.run /
panel.urllib.request.urlopen / panel.os.killpg / sys.argv 打桩，产品代码全部是模块属性形态。
重构若写成 `from time import sleep`，桩失效但测试不会红、只会真等待（假绿）。
规则只看导入期会执行的语句：函数体内的延迟导入每次调用重新绑定，桩仍然有效，不在其列
（基线 app/engine/task/runner.py 的函数内 `import time as _time` 因此不报）。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

# from <module> import <name>：None 表示该模块的任何名字都禁止
FROM_RULES = {
    "time": None,
    "sys": {"argv"},
    "subprocess": {"Popen", "run"},
    "os": {"killpg"},
    "urllib.request": {"urlopen"},
}
# import <module> as <别名>
ALIAS_RULES = {"time"}


def import_time_nodes(tree: ast.AST):
    """导入期会执行的节点：不进入函数体 / lambda 体。"""
    stack = [tree]
    while stack:
        node = stack.pop(0)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def violations(tree: ast.AST) -> list[str]:
    out = []
    for node in import_time_nodes(tree):
        if isinstance(node, ast.ImportFrom) and node.module in FROM_RULES:
            banned = FROM_RULES[node.module]
            for alias in node.names:
                if banned is None or alias.name in banned:
                    out.append("%d: from %s import %s" % (node.lineno, node.module, alias.name))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ALIAS_RULES and alias.asname:
                    out.append("%d: import %s as %s" % (node.lineno, alias.name, alias.asname))
    return out


def app_python_files() -> list[str]:
    return sorted(str(p.relative_to(fk.REPO)) for p in fk.APP_DIR.rglob("*.py"))


def test_guard_scans_the_whole_app_tree():
    files = app_python_files()
    assert "app/panel/panel.py" in files
    assert "app/engine/start_cloud.py" in files


@pytest.mark.parametrize("rel", app_python_files())
def test_no_bare_stubbed_imports(rel):
    tree = ast.parse((fk.REPO / rel).read_text(encoding="utf-8"))
    assert violations(tree) == [], "%s 在导入期绑定了被桩的名字" % rel


@pytest.mark.parametrize("src, hit", [
    ("from time import sleep\n", "from time import sleep"),
    ("from time import monotonic as m\n", "from time import monotonic"),
    ("import time as _t\n", "import time as _t"),
    ("from sys import argv\n", "from sys import argv"),
    ("from subprocess import Popen\n", "from subprocess import Popen"),
    ("from subprocess import run as r\n", "from subprocess import run"),
    ("from os import killpg\n", "from os import killpg"),
    ("from urllib.request import urlopen\n", "from urllib.request import urlopen"),
    ("import os\ntry:\n    from time import sleep\nexcept ImportError:\n    pass\n", "from time import sleep"),
])
def test_checker_flags_import_time_bindings(src, hit):
    found = violations(ast.parse(src))
    assert found and all(hit in line for line in found), found


@pytest.mark.parametrize("src", [
    "import time\nimport subprocess\nimport os\ntime.sleep(1)\n",
    "from urllib import request\nrequest.urlopen('x')\n",
    "from os import path\n",
    "from datetime import datetime\n",
    "def f():\n    import time as _time\n    from time import sleep\n    _time.sleep(1)\n",
    "class A:\n    pass\n",
])
def test_checker_accepts_attribute_form_and_lazy_imports(src):
    assert violations(ast.parse(src)) == []

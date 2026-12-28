"""守卫（测试计划 1.4-2）：兄弟模块 app/panel/panel_kit/** 内对被桩标准库名字的引用必须是属性访问。

今天测试打的是 panel.subprocess.Popen / panel.subprocess.run / panel.urllib.request.urlopen /
panel.os.killpg / panel.time.sleep|monotonic；拆出的兄弟模块若裸调用 Popen()/run()/urlopen()/
killpg()/sleep()/monotonic()，这些桩就打不到。基线上 panel_kit/ 尚不存在，守卫随第一个
兄弟模块出现即生效；自检用例证明检查器本身能检出坏样本。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

KIT_DIR = fk.PANEL_DIR / "panel_kit"
BARE_CALLS = {"Popen", "run", "urlopen", "killpg", "sleep", "monotonic"}


def kit_files(root: Path = KIT_DIR) -> list[Path]:
    return sorted(root.rglob("*.py")) if root.is_dir() else []


def bare_call_violations(tree: ast.AST) -> list[str]:
    return ["%d: 裸调用 %s()" % (node.lineno, node.func.id)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in BARE_CALLS]


def test_panel_kit_modules_use_attribute_access_for_stubbed_stdlib():
    problems = {}
    for path in kit_files():
        found = bare_call_violations(ast.parse(path.read_text(encoding="utf-8")))
        if found:
            problems[str(path.relative_to(fk.REPO))] = found
    assert problems == {}, "兄弟模块必须写成 subprocess.Popen / urllib.request.urlopen / os.killpg / time.sleep 等属性形态"


def test_checker_flags_bare_calls_but_not_attribute_access():
    bad = ast.parse("from subprocess import Popen\nPopen(['x'])\nrun(['y'])\nurlopen('z')\nkillpg(1, 2)\nsleep(0)\n")
    found = bare_call_violations(bad)
    assert [line.split("裸调用 ")[1] for line in found] == ["Popen()", "run()", "urlopen()", "killpg()", "sleep()"]
    good = ast.parse(
        "import subprocess, time, os\nimport urllib.request\n"
        "subprocess.Popen(['x'])\nsubprocess.run(['y'])\nurllib.request.urlopen('z')\n"
        "os.killpg(1, 2)\ntime.sleep(0)\ntime.monotonic()\n"
        "run = panel.latest_run()\nreturn run\n")
    assert bare_call_violations(good) == []

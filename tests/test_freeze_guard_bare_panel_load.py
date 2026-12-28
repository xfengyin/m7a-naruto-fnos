"""守卫：裸导入——按路径加载 app/panel/panel.py 的 16 个测试文件在 CI 等价上下文下都能加载（切片 0.2 交付 5）。

「无包上下文」取 CI test 作业的等价口径（.github/workflows/ci.yml：Python 3.12、只装 pytest、
PYTHONPATH=app）：cwd 在别处、不经 conftest、无任何 NARUTO_* 环境变量、PYTHONPATH=<repo>/app。

三层证据：
1. 测试模块本身能 import：16 个全部通过；其中 6 个在导入期 `from engine... import`，必须靠
   PYTHONPATH=app；另外 10 个不设 PYTHONPATH 也能加载。两组名单冻结。
2. 加载时机（给 0.6 决策用）：16 个文件都是在函数 / 夹具里按路径 exec_module panel.py，
   没有一个在模块导入期加载；函数名与所用模块名在此冻结。
3. 真正加载：按每个文件用的模块名，在子进程里 spec_from_file_location + exec_module panel.py
   （NARUTO_DATA_DIR 指向临时目录，与这些测试的用法一致），必须成功且模块带 start_task/stop_task。
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

SELF_CONTAINED_10 = [
    "tests/test_account_auth_020.py",
    "tests/test_chromedriver_fix.py",
    "tests/test_collecting_mutex_017.py",
    "tests/test_driver_robustness.py",
    "tests/test_dual_login_contract_020.py",
    "tests/test_idempotency_mfa_gate_020_qa.py",
    "tests/test_login_gate_013.py",
    "tests/test_nav_audit_019.py",
    "tests/test_nav_click_015.py",
    "tests/test_update_fallback_019.py",
]
NEEDS_APP_PATH_6 = [
    "tests/test_diagnostics_contract_020.py",
    "tests/test_login_field_024_qa.py",
    "tests/test_login_guard_qr_invalidation_020.py",
    "tests/test_qr_element_ready_014.py",
    "tests/test_state_writeback_020_qa.py",
    "tests/test_write_idempotency_020.py",
]
BASELINE_16 = sorted(SELF_CONTAINED_10 + NEEDS_APP_PATH_6)
# 加载时机：文件 -> (所在函数, spec_from_file_location 的模块名)。全部在函数内，无一在导入期。
LOAD_TIMING = {
    "tests/test_account_auth_020.py": ("_load_panel", "panel_account_auth_020"),
    "tests/test_chromedriver_fix.py": ("load_panel", "panel_mod"),
    "tests/test_collecting_mutex_017.py": ("load_panel", "panel_mod"),
    "tests/test_diagnostics_contract_020.py": ("_load_panel", "panel_diag_contract_020"),
    "tests/test_driver_robustness.py": ("load_panel", "panel_mod"),
    "tests/test_dual_login_contract_020.py": ("_load_panel", "panel_020_contract"),
    "tests/test_idempotency_mfa_gate_020_qa.py": ("_load_panel", "panel_020_idem"),
    "tests/test_login_field_024_qa.py": ("test_panel_start_reused_reads_snapshot", "panel_login_field_024"),
    "tests/test_login_gate_013.py": ("load_panel", "panel_mod"),
    "tests/test_login_guard_qr_invalidation_020.py": ("load_panel", "panel_mod"),
    "tests/test_nav_audit_019.py": ("load_panel", "panel_mod"),
    "tests/test_nav_click_015.py": ("load_panel", "panel_mod"),
    "tests/test_qr_element_ready_014.py": ("load_panel", "panel_mod"),
    "tests/test_state_writeback_020_qa.py": ("_load_panel", "panel_state_write_020_qa"),
    "tests/test_update_fallback_019.py": ("_load_panel", "naruto_panel_update_under_test"),
    "tests/test_write_idempotency_020.py": ("_load_panel", "panel_idem_020"),
}
IMPORT_TEST_MODULE = (
    "import importlib.util, sys\n"
    "spec = importlib.util.spec_from_file_location('qa_bare_load', sys.argv[1])\n"
    "module = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(module)\n"
)
LOAD_PANEL = (
    "import importlib.util, os, sys\n"
    "os.environ['NARUTO_DATA_DIR'] = sys.argv[2]\n"
    "spec = importlib.util.spec_from_file_location(sys.argv[3], sys.argv[1])\n"
    "module = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(module)\n"
    "assert callable(module.start_task) and callable(module.stop_task), 'panel 缺少 start_task/stop_task'\n"
)


def panel_load_sites(rel: str) -> list[tuple[str | None, str]]:
    """返回 [(所在函数名或 None=模块级), spec_from_file_location 的模块名)]，只算加载 panel.py 的调用。"""
    src = (fk.REPO / rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    module_constants = {t.id: ast.get_source_segment(src, n)
                        for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    sites = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "spec_from_file_location"):
            continue
        if len(node.args) < 2:
            continue
        path_arg = node.args[1]
        # 路径参数：字面量，或引用模块级常量（如 PANEL_PATH = ... / "panel.py"）；函数参数不算
        texts = [ast.get_source_segment(src, path_arg)] + [module_constants[n.id] for n in ast.walk(path_arg)
                                                           if isinstance(n, ast.Name) and n.id in module_constants]
        if not any("panel.py" in text for text in texts):
            continue
        enclosing = [fn.name for fn in functions if fn.lineno < node.lineno <= fn.end_lineno]
        sites.append((enclosing[-1] if enclosing else None, node.args[0].value))
    return sorted(sites)


def path_loading_test_files() -> list[str]:
    """扫描 tests/*.py：用了 spec_from_file_location 且引用 panel.py 的文件。"""
    found = []
    for path in sorted((fk.REPO / "tests").glob("*.py")):
        src = path.read_text(encoding="utf-8")
        if "spec_from_file_location(" in src and re.search(r"panel\.py|['\"]panel['\"]", src):
            found.append(str(path.relative_to(fk.REPO)))
    return found


def subprocess_env(cwd: Path, with_app_path: bool) -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), "PYTHONDONTWRITEBYTECODE": "1"}
    if with_app_path:
        env["PYTHONPATH"] = str(fk.APP_DIR)
    return env


def run_clean(code: str, argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str, bool]:
    before = sorted(p.name for p in cwd.iterdir())
    proc = subprocess.run([sys.executable, "-c", code, *argv], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=180)
    return proc.returncode, proc.stderr.strip()[-600:], sorted(p.name for p in cwd.iterdir()) != before


def import_test_module_problems(rel: str, cwd: Path, with_app_path: bool) -> list[str]:
    rc, stderr, created = run_clean(IMPORT_TEST_MODULE, [str(fk.REPO / rel)], cwd, subprocess_env(cwd, with_app_path))
    problems = []
    if rc != 0:
        problems.append("加载 %s 失败 (rc=%d): %s" % (rel, rc, stderr))
    if created:
        problems.append("加载 %s 在工作目录创建了文件" % rel)
    return problems


# ------------------------------------------------------------------ 1. 名单与划分

def test_baseline_16_files_still_load_panel_by_path():
    scanned = path_loading_test_files()
    assert len(BASELINE_16) == 16
    assert [rel for rel in scanned if rel in BASELINE_16] == BASELINE_16


@pytest.mark.parametrize("rel", path_loading_test_files())
def test_file_imports_in_ci_equivalent_context(rel, tmp_path):
    """CI test 作业的等价上下文：PYTHONPATH=app、无 NARUTO_*、cwd 在别处、不经 conftest。"""
    assert import_test_module_problems(rel, tmp_path, with_app_path=True) == []


@pytest.mark.parametrize("rel", SELF_CONTAINED_10)
def test_self_contained_file_imports_without_pythonpath(rel, tmp_path):
    assert import_test_module_problems(rel, tmp_path, with_app_path=False) == []


@pytest.mark.parametrize("rel", NEEDS_APP_PATH_6)
def test_engine_importer_fails_without_app_path(rel, tmp_path):
    """冻结事实：这 6 个文件在导入期 from engine... import，没有 app 路径就加载不了。"""
    problems = import_test_module_problems(rel, tmp_path, with_app_path=False)
    assert len(problems) == 1 and "No module named 'engine'" in problems[0], problems


# ------------------------------------------------------------------ 2. 加载时机（给 0.6）

@pytest.mark.parametrize("rel", BASELINE_16)
def test_panel_is_loaded_inside_a_function_not_at_import(rel):
    sites = panel_load_sites(rel)
    assert sites, "%s 没有按路径加载 panel.py 的调用" % rel
    assert all(function is not None for function, _ in sites), "%s 在模块导入期加载了 panel.py" % rel
    assert sites == [LOAD_TIMING[rel]], "加载位置变了（0.6 的加载时机决策依据）"


# ------------------------------------------------------------------ 3. 真正加载 panel.py

def distinct_module_names() -> list[str]:
    return sorted({name for _, name in LOAD_TIMING.values()})


def test_module_names_cover_every_distinct_name_in_the_16_files():
    assert sorted({name for rel in BASELINE_16 for _, name in panel_load_sites(rel)}) == distinct_module_names()


@pytest.mark.parametrize("module_name", distinct_module_names())
def test_panel_loads_by_path_in_ci_equivalent_context(module_name, tmp_path):
    """按 16 个文件的方式（按路径、无包、NARUTO_DATA_DIR=临时目录）真正 exec_module panel.py。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    rc, stderr, created = run_clean(LOAD_PANEL, [str(fk.PANEL_DIR / "panel.py"), str(data_dir), module_name],
                                    tmp_path, subprocess_env(tmp_path, with_app_path=True))
    assert rc == 0, "按路径加载 panel.py 失败 (rc=%d): %s" % (rc, stderr)
    assert not created, "加载 panel.py 在工作目录创建了文件"

"""守卫（测试计划 1.4-4）：兄弟模块 app/panel/panel_kit/** 导入纯净。

在未设 NARUTO_DATA_DIR 的子进程里逐个 import 兄弟模块，必须成功，且工作目录前后文件清单相同
（导入期不创建任何文件）。入口 panel.py / scheduler.py（cron 入口，自身要求 NARUTO_DATA_DIR）
的导入期语义不受此守卫约束，由既有用例守住。基线上 panel_kit/ 尚不存在：守卫随第一个兄弟模块
出现即生效；自检用例证明检查器本身能检出坏样本。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

KIT_DIR = fk.PANEL_DIR / "panel_kit"
IMPORT_CODE = "import importlib, sys\nimportlib.import_module(sys.argv[1])\n"


def kit_files() -> list[Path]:
    return sorted(KIT_DIR.rglob("*.py")) if KIT_DIR.is_dir() else []


def kit_modules() -> list[str]:
    return [str(path.relative_to(fk.PANEL_DIR))[:-3].replace("/", ".") for path in kit_files()]


def import_purity_problems(module: str, cwd: Path, pythonpath: Path) -> list[str]:
    """在子进程里 import 模块，返回问题清单（空列表 = 纯净）。环境里刻意不带任何 NARUTO_*。"""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd),
        "PYTHONPATH": str(pythonpath),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    before = sorted(str(p.relative_to(cwd)) for p in cwd.rglob("*"))
    proc = subprocess.run([sys.executable, "-c", IMPORT_CODE, module], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=120)
    after = sorted(str(p.relative_to(cwd)) for p in cwd.rglob("*"))
    problems = []
    if proc.returncode != 0:
        problems.append("import %s 失败 (rc=%d): %s" % (module, proc.returncode, proc.stderr.strip()[-400:]))
    if after != before:
        problems.append("import %s 改变了工作目录文件清单: %r -> %r" % (module, before, after))
    return problems


def test_kit_guard_is_anchored_at_panel_kit():
    """守卫落点固定：兄弟模块只认 app/panel/panel_kit/。"""
    assert KIT_DIR == fk.REPO / "app" / "panel" / "panel_kit"
    assert all(name.startswith("panel_kit.") for name in kit_modules())


@pytest.mark.parametrize("module", kit_modules())
def test_sibling_module_imports_cleanly(module, tmp_path):
    assert import_purity_problems(module, tmp_path, fk.PANEL_DIR) == []


def test_purity_checker_detects_import_failure_and_file_creation(tmp_path):
    kit = tmp_path / "kit"
    kit.mkdir()
    (tmp_path / "cwd").mkdir()
    (kit / "bad_files.py").write_text("open('created-at-import.txt', 'w').close()\n", encoding="utf-8")
    (kit / "bad_env.py").write_text("import os\nraise SystemExit('NARUTO_DATA_DIR not set')\n", encoding="utf-8")
    (kit / "good.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert import_purity_problems("good", tmp_path / "cwd", kit) == []
    files = import_purity_problems("bad_files", tmp_path / "cwd", kit)
    assert len(files) == 1 and "created-at-import.txt" in files[0]
    env = import_purity_problems("bad_env", tmp_path / "cwd", kit)
    assert len(env) == 1 and "import bad_env 失败" in env[0]

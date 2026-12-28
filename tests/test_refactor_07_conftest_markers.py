"""阶段 0 · 切片 0.7：tests/conftest.py 的 mfa / dom 标记契约（按文件名归类，不改既有测试）。

只通过 pytest 的公开选择行为断言：`-m mfa` 恰好选中 test_mfa_*.py，`-m dom` 恰好选中 5 个
带 Chrome 夹具的文件，`-m "not mfa and not dom"` 不剩任何被标记文件；不绑定行号与实现细节。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOM_FILES = {
    "tests/characterization/test_index_page_dom.py",
    "tests/test_qr_element_027.py",
    "tests/test_qr_element_027_qa.py",
    "tests/test_qr_expired_028_qa.py",
    "tests/test_start_gate_026_qa.py",
}


def _selected_files(expr: str) -> set[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "app") + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "--collect-only", "-q", "-p", "no:cacheprovider",
         "-m", expr],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    files: set[str] = set()
    for line in proc.stdout.splitlines():
        if "::" in line and line.startswith("tests/"):
            files.add(line.split("::", 1)[0])
    return files


def test_mfa_marker_selects_exactly_test_mfa_files() -> None:
    files = _selected_files("mfa")
    assert files, "mfa 标记没有选中任何文件（conftest 未生效？）"
    assert all(Path(f).name.startswith("test_mfa_") for f in files), sorted(files)
    expected = {p.relative_to(REPO).as_posix() for p in (REPO / "tests").glob("test_mfa_*.py")}
    # test_mfa_replay.py 在无 maafw 的环境里 importorskip 收集为 0 条，不要求出现在选择结果中
    assert expected - files <= {"tests/test_mfa_replay.py"}, sorted(expected - files)


def test_dom_marker_selects_exactly_the_chrome_fixture_files() -> None:
    assert _selected_files("dom") == DOM_FILES


def test_unmarked_selection_excludes_mfa_and_dom_files() -> None:
    selected = _selected_files("not mfa and not dom")
    assert selected
    assert not any(Path(f).name.startswith("test_mfa_") for f in selected)
    assert selected.isdisjoint(DOM_FILES)

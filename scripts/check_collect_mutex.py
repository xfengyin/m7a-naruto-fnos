#!/usr/bin/env python3
"""G16 采集互斥断言门禁：collect 运行时 start_task 必须拒 run、防顶掉采集浏览器。

0.1.16 真机教训：采集期间用户误触「开始完整运行」→ 另起 chromium 抢同一 profile →
采集浏览器被顶掉、第 1/3 轮中断（0 有效帧，须如实重开）。0.1.17 起双保险：
collect 写 collecting.lock（pid）+ panel collecting_active()（锁+pid 存活）+ start_task 拒 run
（且不执行 cleanup_browser）+ /api/status 暴露 collecting。本门禁锁死该接线。

断言：
  1. 全树存在 _acquire_collecting_lock()（体内引用 "collecting.lock"）与 _release_collecting_lock()；
  2. 全树存在 collecting_active()（体内引用 DATA / "collecting.lock"）；
  3. 全树每个 start_task() 体内都调用 collecting_active()，且其 AST 行号早于同体内任何 cleanup_browser() 调用；
  4. app/** 整树任意 .py 含 STATUS_KEY（/api/status 暴露项；3b-5 起打桩名走 `host.`）。

阶段 0 · 0.3 去路径化：按 ast.FunctionDef 在 app/**/*.py 全树按名定位（原钉 collect.py / panel.py + text.split 禁用）。
顺序断言改用 AST lineno（原用 index 字符串位置）。

对偶（--self-test）：复制真实树，分别注入 ①时序错（cleanup 先于检查）②start_task 不检查 ③status 不暴露 → 必检出。
用法：python3 scripts/check_collect_mutex.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import (Requirement, Tree, body_has, calls_in, emit, iter_py, locate_definition,
                       read, rel, run_selftest, strings_in)  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "COLLECT-MUTEX"
LOCK = "collecting.lock"
STATUS_KEY = '"collecting": host.collecting_active()'  # 3b-5：/api/status 搬到 views/system.py，打桩名走 host.


def _acq_ok(py: Path, fn: ast.FunctionDef) -> bool:
    return any(LOCK in s for _, s in strings_in(fn))


def _active_ok(py: Path, fn: ast.FunctionDef) -> bool:
    return body_has(py, fn, f'DATA / "{LOCK}"')


def _start_ok(py: Path, fn: ast.FunctionDef) -> tuple[bool, str]:
    checks = calls_in(fn, "collecting_active")
    if not checks:
        return False, "未检查 collecting_active（不拒 run，采集会被顶掉）"
    cleans = calls_in(fn, "cleanup_browser")
    if cleans and min(c.lineno for c in cleans) < max(c.lineno for c in checks):
        return False, "采集检查在 cleanup_browser 之后（会先顶掉采集浏览器）"
    return True, ""


def findings(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for name, pred, msg in (
        ("_acquire_collecting_lock", _acq_ok, "collect 缺 collecting.lock 写入（含 pid 0600）"),
        ("_release_collecting_lock", lambda py, fn: True, "collect 缺锁清理（finally）"),
        ("collecting_active", _active_ok, "panel 缺 collecting_active（锁+pid 存活）"),
    ):
        f, _ = Requirement(name, name, pred, msg).check(tree)
        out += f
    cands = tree.functions("start_task")
    if not cands:
        out.append("缺 start_task 定义")
    for py, fn in cands:
        ok, why = _start_ok(py, fn)
        if not ok:
            out.append(f"{tree.locate(py, fn)}: start_task {why}")
    # 4) /api/status 暴露项：整树任意 .py 含该表达式（原钉 panel.py）
    if not any(STATUS_KEY in read(p) for p in iter_py(root, "app")):
        out.append("/api/status 未暴露 collecting")
    return out


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for py, fn in tree.functions("_acquire_collecting_lock"):
        if _acq_ok(py, fn):
            out.append(f"_acquire_collecting_lock={tree.locate(py, fn)}")
    for py, fn in tree.functions("_release_collecting_lock"):
        out.append(f"_release_collecting_lock={tree.locate(py, fn)}")
    for py, fn in tree.functions("collecting_active"):
        if _active_ok(py, fn):
            out.append(f"collecting_active={tree.locate(py, fn)}")
    for py, fn in tree.functions("start_task"):
        if _start_ok(py, fn)[0]:
            out.append(f"start_task={tree.locate(py, fn)}")
    for p in iter_py(root, "app"):
        for i, line in enumerate(read(p).splitlines(), 1):
            if STATUS_KEY in line:
                out.append(f"status={rel(root, p)}:{i}")
    return out


def _inject_order(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "services" / "tasks.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "def start_task(body):\n"
        "    cleanup_browser()  # 先清，再检查（时序错）\n"
        "    if collecting_active():\n"
        "        raise RuntimeError('busy')\n", encoding="utf-8")


def _inject_nockeck(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "services" / "tasks.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "def start_task(body):\n"
        "    cleanup_browser()\n"
        "    subprocess.Popen(['x'])\n", encoding="utf-8")


def _inject_nostatus(tmp: Path) -> None:
    panel, _fn = locate_definition(tmp, "get_api_status", "app/panel", "app/engine")
    src = panel.read_text(encoding="utf-8")
    assert STATUS_KEY in src, "真实树不含 status 暴露项，自测夹具失效"
    panel.write_text(src.replace(STATUS_KEY, '"collecting": False'), encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [
            ("start_task 时序错（cleanup 先于检查）", _inject_order),
            ("start_task 不检查 collecting_active", _inject_nockeck),
            ("/api/status 不暴露 collecting", _inject_nostatus),
        ])
    return emit(LABEL, findings(ROOT), anchors(ROOT),
                "collect 写锁/清理、start_task 拒 run 在 cleanup 前、status 暴露 collecting",
                "采集互斥被破坏")


if __name__ == "__main__":
    sys.exit(main())

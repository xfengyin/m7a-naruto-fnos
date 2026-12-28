#!/usr/bin/env python3
"""G12 运行前惰性补驱动断言门禁：NARUTO_DRIVER 缺失时 start 路径必须自动补装。

0.1.9 真机教训：chromedriver 下载逻辑只在 step_browser（安装引擎步），升级路径不重跑
→ NARUTO_DRIVER 空 → selenium-manager 联网悬死。0.1.10 起运行路径惰性补装（ensure_chromedriver）。
本门禁锁死该接线，防「运行路径仍依赖安装步/联网」回归。

断言：
  1. 全树存在 ensure_chromedriver()：函数体内调用 download_chromedriver( 且引用 browser_env.json；
  2. 全树每个 start_task() 函数体内都调用 ensure_chromedriver(。

阶段 0 · 0.3 去路径化：按 ast.FunctionDef 在 app/**/*.py 全树按名收集（原 text.split("def X") 禁用）。
谓词 =「全树所有同名函数中至少一个的函数体满足」；候选 文件:行 进 PASS 锚点。

对偶（--self-test）：复制真实树，在 app/panel/panel_kit/services/tasks.py 放一个不调
ensure_chromedriver 的 start_task → 必检出并 exit 1。
用法：python3 scripts/check_driver_lazy.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Requirement, Tree, calls_in, emit, run_selftest, strings_in  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "DRIVER-LAZY"


def _has_download_and_env(py: Path, fn: ast.FunctionDef) -> bool:
    return bool(calls_in(fn, "download_chromedriver")) and any("browser_env.json" in s for _, s in strings_in(fn))


def findings(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    # 1) ensure_chromedriver：至少一个同名函数体满足
    r = Requirement("ensure_chromedriver", "ensure_chromedriver", _has_download_and_env,
                    "ensure_chromedriver 未调用 download_chromedriver / 未写 browser_env.json")
    f, a = r.check(tree)
    out += f
    # 2) start_task：每个同名函数体都必须调用 ensure_chromedriver（拆分后若出现多个 start_task，全部要接线）
    cands = tree.functions("start_task")
    if not cands:
        out.append("缺 start_task 定义")
    for py, fn in cands:
        if not calls_in(fn, "ensure_chromedriver"):
            out.append(f"{tree.locate(py, fn)}: start_task 未调用 ensure_chromedriver（运行路径仍依赖安装步/联网）")
    return out


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for py, fn in tree.functions("ensure_chromedriver"):
        if _has_download_and_env(py, fn):
            out.append(f"ensure_chromedriver={tree.locate(py, fn)}")
    for py, fn in tree.functions("start_task"):
        if calls_in(fn, "ensure_chromedriver"):
            out.append(f"start_task={tree.locate(py, fn)}")
    return out


def _inject(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "services" / "tasks.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "def start_task(body):\n"
        "    env = {}\n"
        "    subprocess.Popen(['x'], env=env)  # 无 ensure_chromedriver\n",
        encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [("panel_kit/services/tasks.py 的 start_task 不调 ensure_chromedriver", _inject)])
    return emit(LABEL, findings(ROOT), anchors(ROOT), "运行前惰性补装接线在位，不依赖安装步重跑",
                "运行路径补驱动接线被破坏")


if __name__ == "__main__":
    sys.exit(main())

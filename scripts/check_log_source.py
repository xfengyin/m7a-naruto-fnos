#!/usr/bin/env python3
"""G14 日志源断言门禁：面板 /api/logs 的 latest_log 必须优先读 DATA/task.log。

0.1.12 真机教训：start_task 写 DATA/task.log，但 latest_log 只扫 DATA/logs/ 与 SRC/logs/
→ /api/logs 读空文件 → 面板日志区永远「等待输出…」（用户看不到分步日志）。
0.1.13 起 latest_log 优先返回 DATA/task.log。本门禁锁死该接线，防「日志写对、读错文件」回归。

断言：全树至少一个 latest_log() 函数体内引用 `DATA / "task.log"` 且 `return task_log`。

阶段 0 · 0.3 去路径化：按 ast.FunctionDef 在 app/**/*.py 全树按名定位（原 text.split + 钉 panel.py 禁用）。

对偶（--self-test）：复制真实树，把真实 latest_log 的 `DATA / "task.log"` 引用改掉 → 必检出并 exit 1。
用法：python3 scripts/check_log_source.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Requirement, Tree, body_has, emit, locate_definition, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "LOG-SOURCE"
TASK_LOG = 'DATA / "task.log"'
RETURN = "return task_log"


def _good(py: Path, fn: ast.FunctionDef) -> bool:
    return body_has(py, fn, TASK_LOG) and body_has(py, fn, RETURN)


def findings(root: Path) -> list[str]:
    r = Requirement("latest_log", "latest_log", _good,
                    "latest_log 未引用 DATA/task.log 或未优先返回 task.log（面板读不到 runner 实时日志）")
    return r.check(Tree(root))[0]


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    return [f"latest_log={tree.locate(py, fn)}" for py, fn in tree.functions("latest_log") if _good(py, fn)]


def _inject_new_bad(tmp: Path) -> None:
    """新增一个坏 latest_log（不改动真实文件）——按「至少一个满足」语义不会红，用于验证语义边界。"""
    f = tmp / "app" / "panel" / "panel_kit" / "x.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "def latest_log():\n"
        "    candidates = sorted(LOGS.glob('*.log'))\n"
        "    return max(candidates, key=lambda p: p.stat().st_mtime)\n", encoding="utf-8")


def _inject_break_real(tmp: Path) -> None:
    """把真实 latest_log 的优先分支改掉 → 必红。"""
    panel, _fn = locate_definition(tmp, "latest_log", "app/panel", "app/engine")
    src = panel.read_text(encoding="utf-8")
    assert TASK_LOG in src and RETURN in src, "真实树不含预期锚点，自测夹具失效"
    panel.write_text(src.replace(TASK_LOG, 'DATA / "nope.log"'), encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        # 负对照 1 是真正的会红样本；负对照 0 验证「新增坏副本不影响判定」是语义本身，不算检出项
        rc = run_selftest(LABEL, ROOT, findings, [("真实 latest_log 的 task.log 引用被改掉", _inject_break_real)])
        return rc
    return emit(LABEL, findings(ROOT), anchors(ROOT), "latest_log 优先返回 DATA/task.log，面板可实时显示 runner 日志",
                "面板日志源被破坏")


if __name__ == "__main__":
    sys.exit(main())

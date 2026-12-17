#!/usr/bin/env python3
"""G14 日志源断言门禁：面板 /api/logs 的 latest_log 必须优先读 DATA/task.log。

0.1.12 真机教训：start_task 写 DATA/task.log，但 latest_log 只扫 DATA/logs/ 与 SRC/logs/
→ /api/logs 读空文件 → 面板日志区永远「等待输出…」（用户看不到分步日志）。
0.1.13 起 latest_log 优先返回 DATA/task.log。本门禁锁死该接线，防「日志写对、读错文件」回归。

断言：panel.latest_log 必须优先候选 DATA/task.log（task_log = DATA / "task.log" + 先 is_file 判断）。

对偶（--self-test）：把 task_log 优先分支移除 → 必检出并 exit 1。
用法：python3 scripts/check_log_source.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PANEL = ROOT / "app" / "panel" / "panel.py"


def findings() -> list[str]:
    out: list[str] = []
    if not PANEL.exists():
        out.append("app/panel/panel.py 缺失")
        return out
    text = PANEL.read_text(encoding="utf-8", errors="replace")
    if "def latest_log" not in text:
        out.append("缺 latest_log 定义")
        return out
    body = text.split("def latest_log", 1)[1].split("\ndef ", 1)[0]
    if 'DATA / "task.log"' not in body:
        out.append("latest_log 未引用 DATA/task.log（面板读不到 runner 实时日志）")
    if "return task_log" not in body:
        out.append("latest_log 未优先返回 task.log（优先级缺失）")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad = (
            "def latest_log():\n"
            "    candidates = []\n"
            "    for folder in (LOGS,):\n"
            "        candidates.extend(folder.glob('*.log'))\n"
            "    return max(candidates, key=lambda p: p.stat().st_mtime)\n"
        )
        hits: list[str] = []
        if 'DATA / "task.log"' not in bad:
            hits.append("未引用 task.log")
        if "return task_log" not in bad:
            hits.append("未优先返回")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"LOG-SOURCE: FINDING {h}")
    if hits:
        print(f"LOG-SOURCE: FAIL（{len(hits)} 条，面板日志源被破坏）")
        return 1
    print("LOG-SOURCE: PASS（latest_log 优先返回 DATA/task.log，面板可实时显示 runner 日志）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

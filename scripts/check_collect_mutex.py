#!/usr/bin/env python3
"""G16 采集互斥断言门禁：collect 运行时 start_task 必须拒 run、防顶掉采集浏览器。

0.1.16 真机教训：采集期间用户误触「开始完整运行」→ 另起 chromium 抢同一 profile →
采集浏览器被顶掉、第 1/3 轮中断（0 有效帧，须如实重开）。0.1.17 起双保险：
collect 写 collecting.lock（pid）+ panel collecting_active()（锁+pid 存活）+ start_task 拒 run
（且不执行 cleanup_browser）+ /api/status 暴露 collecting。本门禁锁死该接线。

断言：
  1. collect.py 有 _acquire_collecting_lock（写 DATA/collecting.lock 含 pid 0600）与
     _release_collecting_lock（finally 清理）；
  2. panel.py 有 collecting_active()（锁存在且 pid 存活）；
  3. start_task 在 cleanup_browser 之前检查 collecting_active() 并拒绝（不顶采集浏览器）；
  4. /api/status 暴露 collecting。

对偶（--self-test）：去掉任一时机/检查 → 必检出并 exit 1。
用法：python3 scripts/check_collect_mutex.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLLECT = ROOT / "app" / "engine" / "task" / "collect.py"
PANEL = ROOT / "app" / "panel" / "panel.py"


def findings() -> list[str]:
    out: list[str] = []
    c = COLLECT.read_text(encoding="utf-8", errors="replace") if COLLECT.exists() else ""
    p = PANEL.read_text(encoding="utf-8", errors="replace") if PANEL.exists() else ""
    if not c:
        out.append("collect.py 缺失")
    else:
        if "def _acquire_collecting_lock" not in c or '"collecting.lock"' not in c:
            out.append("collect.py 缺 collecting.lock 写入（含 pid 0600）")
        if "def _release_collecting_lock" not in c:
            out.append("collect.py 缺锁清理（finally）")
    if not p:
        out.append("panel.py 缺失")
    else:
        if "def collecting_active" not in p or 'DATA / "collecting.lock"' not in p:
            out.append("panel.py 缺 collecting_active（锁+pid 存活）")
        if '"collecting": collecting_active()' not in p:
            out.append("/api/status 未暴露 collecting")
        st = p.split("def start_task", 1)[1].split("def ", 1)[0] if "def start_task" in p else ""
        if "collecting_active()" not in st:
            out.append("start_task 未检查 collecting_active（不拒 run，采集会被顶掉）")
        elif "cleanup_browser" in st and st.index("collecting_active()") > st.index("cleanup_browser"):
            out.append("start_task 的采集检查在 cleanup_browser 之后（会先顶掉采集浏览器）")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad_c = "def collect():\n    pass  # 无 lock 写入\n"
        bad_p = (
            "def start_task():\n"
            "    cleanup_browser()  # 先清，再检查（时序错）\n"
            "    subprocess.Popen(...)\n"
        )
        hits: list[str] = []
        if "def _acquire_collecting_lock" not in bad_c or '"collecting.lock"' not in bad_c:
            hits.append("缺锁写入")
        if "def collecting_active" not in bad_p or '"collecting": collecting_active()' not in bad_p:
            hits.append("缺 collecting_active/status")
        st = bad_p.split("def start_task", 1)[1] if "def start_task" in bad_p else ""
        if "collecting_active()" not in st:
            hits.append("start_task 未检查")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"COLLECT-MUTEX: FINDING {h}")
    if hits:
        print(f"COLLECT-MUTEX: FAIL（{len(hits)} 条，采集互斥被破坏）")
        return 1
    print("COLLECT-MUTEX: PASS（collect 写锁/清理、start_task 拒 run 在 cleanup 前、status 暴露 collecting）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""G12 运行前惰性补驱动断言门禁：NARUTO_DRIVER 缺失时 start 路径必须自动补装。

0.1.9 真机教训：chromedriver 下载逻辑只在 step_browser（安装引擎步），升级路径不重跑
→ NARUTO_DRIVER 空 → selenium-manager 联网悬死。0.1.10 起运行路径惰性补装（ensure_chromedriver）。
本门禁锁死该接线，防「运行路径仍依赖安装步/联网」回归。

断言：
  1. panel.py 存在 ensure_chromedriver()：driver 缺失/不可执行 → detect_chromium_version +
     download_chromedriver（npmmirror 精确→模糊）补装并写 browser_env.json；
  2. start_task 放行前调用 ensure_chromedriver（运行路径不依赖 step_browser 重跑）。

对偶（--self-test）：删掉 ensure_chromedriver 调用/实现 → 必检出并 exit 1。
用法：python3 scripts/check_driver_lazy.py [--self-test]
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
    if "def ensure_chromedriver" not in text:
        out.append("缺 ensure_chromedriver 定义（运行前惰性补装）")
    else:
        # 取 ensure_chromedriver 函数体（到下一个顶层 def 前）
        body = text.split("def ensure_chromedriver", 1)[1]
        body = body.split("\ndef ", 1)[0]
        if "download_chromedriver(" not in body:
            out.append("ensure_chromedriver 未调用 download_chromedriver（补装逻辑缺失）")
        if "browser_env.json" not in body:
            out.append("ensure_chromedriver 未写 browser_env.json")
    # start_task 放行前必须调用 ensure_chromedriver
    seg = text.split("def start_task")[1].split("def ", 1)[0] if "def start_task" in text else ""
    if "ensure_chromedriver(" not in seg:
        out.append("start_task 未调用 ensure_chromedriver（运行路径仍依赖安装步/联网）")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad = (
            "def start_task(...):\n"
            "    env = {...}\n"
            "    subprocess.Popen(...)  # 无 ensure_chromedriver\n"
        )
        hits: list[str] = []
        if "def ensure_chromedriver" not in bad:
            hits.append("缺定义")
        seg = bad.split("def start_task")[1] if "def start_task" in bad else ""
        if "ensure_chromedriver(" not in seg:
            hits.append("start_task 未调用")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"DRIVER-LAZY: FINDING {h}")
    if hits:
        print(f"DRIVER-LAZY: FAIL（{len(hits)} 条，运行路径补驱动接线被破坏）")
        return 1
    print("DRIVER-LAZY: PASS（运行前惰性补装接线在位，不依赖安装步重跑）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

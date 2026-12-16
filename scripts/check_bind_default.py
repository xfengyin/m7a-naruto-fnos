#!/usr/bin/env python3
"""G7 BIND 对偶门禁：面板必须默认绑 0.0.0.0（port 形态入口直连 LAN IP）。

0.1.0 事故：cmd/main allow_lan 默认被改 false → NARUTO_BIND=127.0.0.1，
port 形态门户直连 192.168.31.101:18765 → 拒绝连接。本门禁锁死默认行为。

断言（照三月七壳双处一致）：
  1. cmd/main：network.json 的 allow_lan 读取默认 True；true→NARUTO_BIND=0.0.0.0、
     false→127.0.0.1（显式关 LAN 才回本机）；
  2. panel.py：allow_lan() 默认 True（get("allow_lan", True)）；
     BIND = NARUTO_BIND or ("0.0.0.0" if allow_lan() else "127.0.0.1")。

对偶（--self-test）：把默认改 False / 去掉 0.0.0.0 分支必须检出并 exit 1。
用法：python3 scripts/check_bind_default.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CMD_MAIN = ROOT / "cmd" / "main"
PANEL = ROOT / "app" / "panel" / "panel.py"


def findings() -> list[str]:
    out: list[str] = []
    cmd = CMD_MAIN.read_text(encoding="utf-8", errors="replace")
    if 'get("allow_lan", True)' not in cmd:
        out.append("cmd/main: network.json allow_lan 默认不是 True")
    if "NARUTO_BIND=0.0.0.0" not in cmd:
        out.append("cmd/main: 缺少 allow→NARUTO_BIND=0.0.0.0 分支")
    if "NARUTO_BIND=127.0.0.1" not in cmd:
        out.append("cmd/main: 缺少 !allow→NARUTO_BIND=127.0.0.1 分支")
    py = PANEL.read_text(encoding="utf-8", errors="replace")
    if 'get("allow_lan", True)' not in py:
        out.append("panel.py: allow_lan() 默认不是 True")
    bind_lines = [l for l in py.splitlines() if l.lstrip().startswith("BIND")]
    if not any("0.0.0.0" in l and "allow_lan()" in l for l in bind_lines):
        out.append("panel.py: BIND 缺 0.0.0.0(allow_lan) 默认分支")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad_cmd = 'ALLOW_LAN="$(python3 -c ... get("allow_lan", False) ...)"\nexport NARUTO_BIND=127.0.0.1\n'
        bad_py = 'def allow_lan():\n    return bool(json.load(handle).get("allow_lan", False))\nBIND = os.environ.get("NARUTO_BIND") or "127.0.0.1"\n'
        hits: list[str] = []
        if 'get("allow_lan", True)' not in bad_cmd:
            hits.append("cmd/main 默认非 True")
        if "NARUTO_BIND=0.0.0.0" not in bad_cmd:
            hits.append("cmd/main 缺 0.0.0.0 分支")
        if 'get("allow_lan", True)' not in bad_py:
            hits.append("panel.py 默认非 True")
        if not any("0.0.0.0" in l and "allow_lan()" in l for l in bad_py.splitlines() if l.lstrip().startswith("BIND")):
            hits.append("panel.py BIND 缺 0.0.0.0 分支")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"BIND-DEFAULT: FINDING {h}")
    if hits:
        print(f"BIND-DEFAULT: FAIL（{len(hits)} 条，默认绑定漂移→入口拒绝回归）")
        return 1
    print("BIND-DEFAULT: PASS（cmd/main 与 panel.py 默认均绑 0.0.0.0，allow_lan 可显式关回本机）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

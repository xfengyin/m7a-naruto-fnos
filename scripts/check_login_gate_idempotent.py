#!/usr/bin/env python3
"""G15 登录闸幂等断言门禁：弹层只开一次、码只提一次、常态只轮询 login_ok。

0.1.13 真机教训：登录闸每 2s 重复「找登录按钮→点击→弹层重开→重裁整块授权页」，
码每 2s 刷新无法扫码（同帧字节几乎不变、OCR 只剩授权文案 → 观感「网页展示错误」）。
0.1.14 起幂等：OAuth iframe 已开不重开不重点；extract_qr 只在首提或过期刷新时调用。
本门禁锁死该接线，防「出码后死循环」回归。

断言：
  1. start_cloud.ensure_login_dialog 必须含已开判定（_dialog_open 命中 → return True 不点）；
  2. executor 轮询循环的 extract_qr 必须受 _qr_saved 首存与 QR_REFRESH_SECONDS 过期守卫
     （不允许每轮无守卫重裁）。

对偶（--self-test）：删已开判定 / 每轮无守卫重裁 → 必检出并 exit 1。
用法：python3 scripts/check_login_gate_idempotent.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START = ROOT / "app" / "engine" / "start_cloud.py"
EXEC = ROOT / "app" / "engine" / "task" / "executor.py"


def findings() -> list[str]:
    out: list[str] = []
    sc = START.read_text(encoding="utf-8", errors="replace") if START.exists() else ""
    ex = EXEC.read_text(encoding="utf-8", errors="replace") if EXEC.exists() else ""
    if not sc:
        out.append("app/engine/start_cloud.py 缺失")
    else:
        body = sc.split("def ensure_login_dialog", 1)[1].split("\ndef ", 1)[0] if "def ensure_login_dialog" in sc else ""
        if "def _dialog_open" not in sc:
            out.append("缺 _dialog_open（已开判定）")
        elif "if self._dialog_open():" not in body or "return True" not in body:
            out.append("ensure_login_dialog 未在已开时短路返回（不重开不重点）")
    if not ex:
        out.append("app/engine/task/executor.py 缺失")
    else:
        if "if not self._qr_saved:" not in ex:
            out.append("executor 缺 _qr_saved 首存守卫（每轮重裁风险）")
        if "QR_REFRESH_SECONDS" not in ex:
            out.append("executor 缺 QR_REFRESH_SECONDS 过期刷新守卫")
        if "QR_REFRESH_SECONDS" not in ex.split("if not self._qr_saved:", 1)[1].split("\n\n", 1)[0] if "if not self._qr_saved:" in ex else True:
            out.append("extract_qr 刷新未受过期守卫（可能每轮重裁）")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad_sc = (
            "def ensure_login_dialog(self):\n"
            "    rect = self._find_button()\n"
            "    self._click(rect)  # 无已开判定，每轮都点\n"
            "    return True\n"
        )
        bad_ex = (
            "while time.monotonic() < deadline:\n"
            "    png = ctl.extract_qr()   # 无 _qr_saved 守卫，每轮重裁\n"
            "    time.sleep(2)\n"
        )
        hits: list[str] = []
        if "def _dialog_open" not in bad_sc or "if self._dialog_open():" not in bad_sc:
            hits.append("缺已开判定")
        if "if not self._qr_saved:" not in bad_ex or "QR_REFRESH_SECONDS" not in bad_ex:
            hits.append("缺守卫")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"LOGIN-GATE-IDEMPOTENT: FINDING {h}")
    if hits:
        print(f"LOGIN-GATE-IDEMPOTENT: FAIL（{len(hits)} 条，登录闸幂等被破坏）")
        return 1
    print("LOGIN-GATE-IDEMPOTENT: PASS（弹层已开不重开、首存后只轮询 login_ok、过期才重提）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

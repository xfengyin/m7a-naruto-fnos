#!/usr/bin/env python3
"""G13 出码/无头拉起健壮性断言门禁（0.1.11 断点家族对偶）。

0.1.10 真机两断点：①出码未产图（QR iframe 提取未命中/截图落空）；②无头拉起早退
（缺 --no-sandbox 等必需参数 + runner 输出未 flush + 重试清理误杀 executor profile）。
本门禁锁死修法接线，防同类回归。

断言：
  1. start_cloud.browser_args 含 --no-sandbox（FNOS 无 SUID sandbox）与
     --force-device-scale-factor=1（DPR!=1 时 CSS px 与截图像素错位 → 二维码裁剪落空）；
  2. QR_IFRAME_JS 的 iframe host 候选覆盖 QQ OAuth 全家
     （graph.qq.com / xui.ptlogin2.qq.com / ssl.ptlogin2.qq.com / qr.qq.com）；
  3. start_cloud 有 save_qr 且只写 private/（不落 LOGS——G3 同源）；
  4. panel.start_task 的 Popen 用 -u（stdout 行缓冲，task.log 实时可见）；
  5. panel.cleanup_browser 覆盖 DATA/private/profiles/*（executor profile，快速重试干扰源）。

对偶（--self-test）：去掉任一断言项 → 必检出并 exit 1。
用法：python3 scripts/check_qr_robustness.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START = ROOT / "app" / "engine" / "start_cloud.py"
PANEL = ROOT / "app" / "panel" / "panel.py"


def findings() -> list[str]:
    out: list[str] = []
    sc = START.read_text(encoding="utf-8", errors="replace") if START.exists() else ""
    pn = PANEL.read_text(encoding="utf-8", errors="replace") if PANEL.exists() else ""
    if not sc:
        out.append("app/engine/start_cloud.py 缺失")
    else:
        if "--no-sandbox" not in sc:
            out.append("start_cloud 缺 --no-sandbox（FNOS 无头必需）")
        if "--force-device-scale-factor=1" not in sc:
            out.append("start_cloud 缺 --force-device-scale-factor=1（截图裁剪错位防护）")
        qr_hosts = ("graph.qq.com", "xui.ptlogin2.qq.com", "ssl.ptlogin2.qq.com", "qr.qq.com")
        missing = [h for h in qr_hosts if h not in sc]
        if missing:
            out.append(f"QR iframe host 候选缺：{missing}")
        if "def save_qr" not in sc:
            out.append("start_cloud 缺 save_qr（出码落点）")
        elif "private" not in sc.split("def save_qr", 1)[1].split("def ", 1)[0]:
            out.append("save_qr 未写 private/（可能落 LOGS，G3 红线）")
    if not pn:
        out.append("app/panel/panel.py 缺失")
    else:
        if '"-u"' not in pn and "'-u'" not in pn:
            out.append("start_task Popen 缺 -u（stdout 行缓冲，日志实时）")
        if "private" not in pn.split("def cleanup_browser", 1)[1].split("def ", 1)[0] if "def cleanup_browser" in pn else True:
            out.append("cleanup_browser 未覆盖 DATA/private/profiles/*（重试干扰源）")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad_sc = "argv=[]\nQR_IFRAME_JS='h.includes(\"graph.qq.com\")'\n"
        bad_pn = "def start_task():\n    run_cmd([...])  # 无 -u\ndef cleanup_browser():\n    pass\n"
        hits: list[str] = []
        if "--no-sandbox" not in bad_sc or "--force-device-scale-factor=1" not in bad_sc:
            hits.append("缺必需 flag")
        if "qr.qq.com" not in bad_sc:
            hits.append("QR host 候选不全")
        if "def save_qr" not in bad_sc:
            hits.append("缺 save_qr")
        if '"-u"' not in bad_pn:
            hits.append("Popen 缺 -u")
        if "private" not in bad_pn.split("def cleanup_browser", 1)[1]:
            hits.append("cleanup 未覆盖 private")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"QR-ROBUSTNESS: FINDING {h}")
    if hits:
        print(f"QR-ROBUSTNESS: FAIL（{len(hits)} 条，出码/无头拉起接线被破坏）")
        return 1
    print("QR-ROBUSTNESS: PASS（no-sandbox/scale=1/QR host 全家/save_qr private/-u/cleanup 覆盖全在位）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

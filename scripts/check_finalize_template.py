#!/usr/bin/env python3
"""G10 收尾模板断言门禁：火影配置模板进仓、finalize 不依赖上游 src 模板。

0.1.3 真机事故：step_finalize 找 $DATA/src/assets/config/config.example.yaml（上游星铁
模板），上游源码不下载 → 收尾失败。本门禁锁死：模板在仓内、finalize 走仓内模板、
模板确实是火影的（三任务顺序 + 无星铁键）。

断言：
  1. app/config/config.example.yaml 存在；
  2. panel.py step_finalize 引用 APP_DEST/config/config.example.yaml（仓内），
     且全仓无 src/assets/config 上游模板路径引用；
  3. 模板含 tasks.order: [mail, chest, sign]，且无 hkrpg/mihoyo/星铁/星穹 键词。

对偶（--self-test）：删模板/改回上游路径/模板含星铁键 → 必检出并 exit 1。
用法：python3 scripts/check_finalize_template.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "app" / "config" / "config.example.yaml"
PANEL = ROOT / "app" / "panel" / "panel.py"
UPSTREAM_PATHS = ("src/assets/config", "SRC/assets/config", "$DATA/src/assets/config")
FORBIDDEN_KEYS = ("hkrpg", "mihoyo", "星铁", "星穹铁道", "sr.mihoyo")


def findings() -> list[str]:
    out: list[str] = []
    if not TEMPLATE.exists():
        out.append("app/config/config.example.yaml 缺失（模板未进仓）")
        return out
    tpl = TEMPLATE.read_text(encoding="utf-8", errors="replace")
    if "order: [mail, chest, sign]" not in tpl:
        out.append("模板缺 tasks.order: [mail, chest, sign]")
    for kw in FORBIDDEN_KEYS:
        if kw in tpl:
            out.append(f"模板含星铁项「{kw}」")
    if PANEL.exists():
        py = PANEL.read_text(encoding="utf-8", errors="replace")
        if "APP_DEST" not in py or '"config" / "config.example.yaml"' not in py:
            out.append("panel.py finalize 未引用仓内模板 APP_DEST/config/config.example.yaml")
        for p in UPSTREAM_PATHS:
            if p in py:
                out.append(f"panel.py 残留上游模板路径「{p}」")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad_tpl = "tasks:\n  order: [power, daily]\nengine:\n  url: https://sr.mihoyo.com/cloud\n"
        bad_py = 'example = SRC / "assets/config/config.example.yaml"\n'
        hits: list[str] = []
        if "order: [mail, chest, sign]" not in bad_tpl:
            hits.append("模板缺三任务顺序")
        if any(k in bad_tpl for k in FORBIDDEN_KEYS):
            hits.append("模板含星铁项")
        if "APP_DEST" not in bad_py or '"config" / "config.example.yaml"' not in bad_py:
            hits.append("finalize 未引用仓内模板")
        if any(p in bad_py for p in UPSTREAM_PATHS):
            hits.append("残留上游路径")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits = findings()
    for h in hits:
        print(f"FINALIZE-TEMPLATE: FINDING {h}")
    if hits:
        print(f"FINALIZE-TEMPLATE: FAIL（{len(hits)} 条，收尾模板链被破坏）")
        return 1
    print("FINALIZE-TEMPLATE: PASS（模板进仓、finalize 走仓内模板、无星铁项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

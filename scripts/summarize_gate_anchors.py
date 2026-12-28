#!/usr/bin/env python3
"""锚点汇总：运行各静态门禁，把 PASS 行里打印的「文件:行」锚点汇成机器可读产物（切片 0.7；测试计划 §5.2 R6）。

用法：
  python scripts/summarize_gate_anchors.py --out ci-artifacts/gate-anchors.json
  python scripts/summarize_gate_anchors.py --compare ci-artifacts/prev.json [--strict]
        与上一次的汇总比对：锚点新增 / 消失 / 行号移动；--strict 时「消失」判 FAIL

解析对象：门禁脚本不带 --self-test 运行时的 stdout。PASS 行格式（切片 0.3 的 scripts/_gate_kit.py）：
    G7: PASS（…） anchors allow_lan=app/panel/panel.py:47 BIND=app/panel/panel.py:57
    G4: PASS（…）  NOTE baseline_exempt=app/engine/mfa/actions.py:21
锚点 = 「名字=相对路径.py:行号」。0.3 合并前的旧门禁不打印锚点，此时产物为空并给 NOTE，不判失败
（「必须出现类断言 ≥1 锚点」由门禁自己 FAIL）。任一门禁脚本 rc≠0 本脚本 rc=1。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 与 ci.yml 的门禁步骤一一对应（G11 需下载 Chrome，不在这里重跑；0.2 的 facade/size 脚本不是读源码门禁）
GATES = [
    ("G3", "scripts/check_qr_disk_write.py"),
    ("G4", "scripts/check_panel_static.py"),
    ("G5", "scripts/check_manifest_config.py"),
    ("G7", "scripts/check_bind_default.py"),
    ("G8", "scripts/check_install_source.py"),
    ("G10", "scripts/check_finalize_template.py"),
    ("G12", "scripts/check_driver_lazy.py"),
    ("G13", "scripts/check_qr_robustness.py"),
    ("G14", "scripts/check_log_source.py"),
    ("G15", "scripts/check_login_gate_idempotent.py"),
    ("G16", "scripts/check_collect_mutex.py"),
    ("L1", "scripts/check_layering.py"),
]
ANCHOR = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)=((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.py):(\d+)\b")


def collect() -> dict:
    gates = []
    for label, script in GATES:
        proc = subprocess.run([sys.executable, script], cwd=ROOT, capture_output=True, text=True)
        anchors, notes, status = [], [], "PASS"
        for line in (proc.stdout + "\n" + proc.stderr).splitlines():
            if "SELF-TEST" in line:
                continue
            for m in ANCHOR.finditer(line):
                item = {"name": m.group(1), "file": m.group(2), "line": int(m.group(3))}
                if line.lstrip().startswith(("NOTE", f"{label}: NOTE")) or "NOTE " in line:
                    notes.append(item)
                elif "PASS" in line:
                    anchors.append(item)
            if "FAIL" in line:
                status = "FAIL"
        gates.append({
            "gate": label, "script": script, "rc": proc.returncode, "status": status,
            "anchors": anchors, "notes": notes,
        })
    return {
        "_comment": "各静态门禁 PASS 行打印的「文件:行」锚点汇总，供后续阶段比对；由 scripts/summarize_gate_anchors.py 在 CI 生成",
        "generated_by": "scripts/summarize_gate_anchors.py",
        "gates": gates,
        "totals": {
            "gates": len(gates),
            "gates_pass": sum(1 for g in gates if g["rc"] == 0 and g["status"] == "PASS"),
            "anchors": sum(len(g["anchors"]) for g in gates),
            "notes": sum(len(g["notes"]) for g in gates),
        },
    }


def key(a: dict) -> tuple:
    return (a["name"], a["file"])


def compare(cur: dict, prev: dict, strict: bool) -> int:
    now = {(g["gate"],) + key(a): a["line"] for g in cur["gates"] for a in g["anchors"]}
    old = {(g["gate"],) + key(a): a["line"] for g in prev["gates"] for a in g["anchors"]}
    added = sorted(set(now) - set(old))
    removed = sorted(set(old) - set(now))
    moved = sorted(k for k in set(now) & set(old) if now[k] != old[k])
    for k in added:
        print(f"ADDED   {k[0]} {k[1]}={k[2]}:{now[k]}")
    for k in removed:
        print(f"REMOVED {k[0]} {k[1]}={k[2]}:{old[k]}")
    for k in moved:
        print(f"MOVED   {k[0]} {k[1]}={k[2]}:{old[k]} -> :{now[k]}")
    print(f"compare: +{len(added)} -{len(removed)} ~{len(moved)}")
    return 1 if (removed and strict) else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="")
    ap.add_argument("--compare", default="", help="上一次的 gate-anchors.json")
    ap.add_argument("--strict", action="store_true", help="比对时任一锚点消失即 FAIL")
    a = ap.parse_args()
    cur = collect()
    print("| 门禁 | 脚本 | 结论 | 锚点 | NOTE |")
    print("|---|---|---|---|---|")
    for g in cur["gates"]:
        print(f"| {g['gate']} | {g['script'].split('/')[-1]} | {'PASS' if g['rc'] == 0 and g['status'] == 'PASS' else 'FAIL'} | "
              f"{len(g['anchors'])} | {len(g['notes'])} |")
    t = cur["totals"]
    print("\n锚点明细：")
    for g in cur["gates"]:
        for x in g["anchors"]:
            print(f"  {g['gate']} {x['name']}={x['file']}:{x['line']}")
        for x in g["notes"]:
            print(f"  {g['gate']} (NOTE) {x['name']}={x['file']}:{x['line']}")
    if t["anchors"] == 0:
        print("NOTE 0 个锚点：0.3 门禁去路径化（#61/#62）合并前，旧门禁 PASS 行不打印锚点；合并后此处应 ≥ 1")
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {a.out}: {t}")
    rc = 0 if t["gates_pass"] == t["gates"] else 1
    if a.compare:
        prev = json.loads(Path(a.compare).read_text(encoding="utf-8"))
        rc = rc or compare(cur, prev, a.strict)
    return rc


if __name__ == "__main__":
    sys.exit(main())

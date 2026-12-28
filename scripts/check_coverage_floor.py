#!/usr/bin/env python3
"""覆盖率门禁：按门面组对比基线，只升不降（切片 0.7；技术方案 §3.3、测试计划 §5.2 R5）。

输入：coverage.xml（各测试作业的 covdata-* 经 `coverage combine` 后 `coverage xml` 生成）
      与 tests/ci-coverage-groups.json（scripts/gen_coverage_groups.py 生成）。

用法：
  python scripts/check_coverage_floor.py                       门禁：任一组行覆盖率低于基线 → FAIL（rc=1）
  python scripts/check_coverage_floor.py --write-baseline OUT [--note TEXT]
                                                              用当前 coverage.xml 生成基线文件
                                                              （向下取整到 0.01%，避免舍入把基线抬到实测值之上）

口径：行覆盖（<line hits>0 计为覆盖），按组内文件求和；--cov-branch 的分支率只报告不门禁。
组内文件在 coverage.xml 里缺失（从未被导入且 source 未配置）也判 FAIL，防止漏测被静默吞掉。
"""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GROUPS_JSON = ROOT / "tests" / "ci-coverage-groups.json"
EPS = 1e-9


def parse_xml(path: Path) -> dict[str, tuple[int, int]]:
    """返回 {filename: (covered_lines, total_lines)}。"""
    per_file: dict[str, tuple[int, int]] = {}
    for cls in ET.parse(path).getroot().iter("class"):
        fn = (cls.get("filename") or "").replace("\\", "/")
        lines = cls.findall("./lines/line")
        total = len(lines)
        covered = sum(1 for ln in lines if int(ln.get("hits", "0")) > 0)
        prev = per_file.get(fn, (0, 0))
        per_file[fn] = (prev[0] + covered, prev[1] + total)
    return per_file


def lookup(per_file: dict[str, tuple[int, int]], rel: str):
    """rel 是分组文件里的仓库相对路径（app/panel/panel.py）；coverage xml 的 filename 是相对
    <source> 目录的（source = app 时为 panel/panel.py），也可能是绝对路径，所以双向按后缀匹配。
    返回 (covered, total, 匹配到的 xml 键) 或 None。"""
    if rel in per_file:
        return per_file[rel][0], per_file[rel][1], rel
    hits = [k for k in per_file if k.endswith("/" + rel) or ("/" + rel).endswith("/" + k)]
    return (per_file[hits[0]][0], per_file[hits[0]][1], hits[0]) if len(hits) == 1 else None


def measure(xml: Path) -> dict:
    per_file = parse_xml(xml)
    groups = json.loads(GROUPS_JSON.read_text(encoding="utf-8"))["groups"]
    rows = {}
    all_cov = all_tot = 0
    missing = []
    matched = set()
    for name, g in groups.items():
        cov = tot = 0
        for rel in g["files"]:
            hit = lookup(per_file, rel)
            if hit is None:
                missing.append(f"{name}:{rel}")
                continue
            matched.add(hit[2])
            cov += hit[0]
            tot += hit[1]
        rows[name] = {"covered": cov, "total": tot, "pct": 100.0 * cov / tot if tot else 0.0}
        all_cov += cov
        all_tot += tot
    # xml 里（source = app，所以都在 app/ 下）却没匹配到任何组的文件：生成器已按目录全覆盖，理论上为空
    stray = sorted(k for k in per_file if k not in matched)
    rows["total"] = {"covered": all_cov, "total": all_tot, "pct": 100.0 * all_cov / all_tot if all_tot else 0.0}
    return {"rows": rows, "missing": missing, "stray": stray}


def fmt_table(res: dict) -> str:
    lines = ["| 组 | 覆盖行 / 总行 | 行覆盖 |", "|---|---|---|"]
    for name, r in res["rows"].items():
        lines.append(f"| {name} | {r['covered']} / {r['total']} | {r['pct']:.2f}% |")
    return "\n".join(lines)


def floor2(x: float) -> float:
    return int(x * 100 + 1e-9) / 100.0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xml", default="coverage.xml")
    ap.add_argument("--write-baseline", metavar="OUT", help="生成基线文件而不是门禁")
    ap.add_argument("--note", default="", help="写进基线 source 字段的说明（run 号 / 提交）")
    ap.add_argument("--fail-on-stray", action="store_true", help="app/ 下出现未归组文件时判 FAIL")
    a = ap.parse_args()
    xml = Path(a.xml)
    if not xml.exists():
        print(f"FAIL 找不到 {xml}（先 coverage combine + coverage xml）")
        return 1
    res = measure(xml)
    print(fmt_table(res))
    rows = res["rows"]
    if res["missing"]:
        print("FAIL 组内文件在 coverage.xml 里缺失（未被测量）：" + ", ".join(res["missing"]))
        return 1
    if a.write_baseline:
        out = {
            "_comment": (
                "覆盖率基线（CI 实测，按门面组，行覆盖）。由 scripts/check_coverage_floor.py --write-baseline 生成；"
                "门禁口径：每组与 total 相对本文件只升不降。切片 0.7 要求在 0.4/0.5/0.6 全部合并后重新生成一次再合并。"
            ),
            "generated_by": "scripts/check_coverage_floor.py",
            "metric": "line coverage %，向下取整到 0.01",
            "source": a.note,
            "groups": {k: floor2(v["pct"]) for k, v in rows.items() if k != "total"},
            "total": floor2(rows["total"]["pct"]),
            "lines": {k: [v["covered"], v["total"]] for k, v in rows.items()},
        }
        Path(a.write_baseline).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {a.write_baseline}")
        return 0
    baseline_path = ROOT / "tests" / "ci-coverage-baseline.json"
    if not baseline_path.exists():
        print(f"FAIL 缺少 {baseline_path.relative_to(ROOT).as_posix()}（用 --write-baseline 生成后提交）")
        return 1
    base = json.loads(baseline_path.read_text(encoding="utf-8"))
    rc = 0
    if res["stray"]:
        msg = "app/ 下有未归组文件：" + ", ".join(res["stray"])
        print(("FAIL " if a.fail_on_stray else "NOTE ") + msg)
        rc = rc or (1 if a.fail_on_stray else 0)
    for key, b in list(base["groups"].items()) + [("total", base["total"])]:
        r = rows.get(key)
        if r is None:
            print(f"FAIL 组 {key} 在 ci-coverage-groups.json 里不存在（基线过期或分组被改名）")
            rc = 1
            continue
        delta = r["pct"] - float(b)
        verdict = "PASS" if delta >= -EPS else "FAIL"
        print(f"{verdict} {key}: {r['pct']:.2f}% vs baseline {float(b):.2f}% ({delta:+.2f})")
        rc = rc or (0 if verdict == "PASS" else 1)
    return rc


if __name__ == "__main__":
    sys.exit(main())

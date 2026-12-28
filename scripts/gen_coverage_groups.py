#!/usr/bin/env python3
"""生成 tests/ci-coverage-groups.json：按目录把 app/**/*.py 自动归入覆盖率门面组（切片 0.7）。

用法：
  python scripts/gen_coverage_groups.py           重新生成并写入 tests/ci-coverage-groups.json
  python scripts/gen_coverage_groups.py --check   只核对：磁盘文件与重新生成结果不一致则 rc=1

归组规则（技术方案 §3.3 覆盖率红线、测试计划 §5.2 R5）：最长目录前缀匹配；文件清单由脚本扫描得出，
不手填。app/ 下出现未归组的顶层目录时判 FAIL——先在本文件 GROUPS 里登记目录，再重新生成。
基线数字不在这里：见 tests/ci-coverage-baseline.json（CI 实测，scripts/check_coverage_floor.py 生成）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "ci-coverage-groups.json"

# 目录 → 门面组。阶段 1–5 拆出的兄弟模块（panel_kit/**、browser/**、start_auth/** 等）落在同一目录下，
# 自动归入所属门面组，不需要改这里。
GROUPS = {
    "panel": {
        "label": "面板组：HTTP 路由、模板渲染、任务调度入口、状态文件读写",
        "dirs": ["app/panel"],
    },
    "engine": {
        "label": "引擎组：登录闸、浏览器自动化、任务流水线、MFA、StartCloudController 门面",
        "dirs": ["app/engine"],
    },
}


def scan() -> tuple[dict, list[str]]:
    files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "app").rglob("*.py"))
    groups = {name: {**spec, "files": [], "file_count": 0} for name, spec in GROUPS.items()}
    ungrouped: list[str] = []
    for f in files:
        best = None  # (group, dir)
        for name, spec in GROUPS.items():
            for d in spec["dirs"]:
                if f.startswith(d + "/") and (best is None or len(d) > len(best[1])):
                    best = (name, d)
        if best is None:
            ungrouped.append(f)
        else:
            groups[best[0]]["files"].append(f)
    for g in groups.values():
        g["file_count"] = len(g["files"])
    return groups, ungrouped


def build() -> dict:
    groups, ungrouped = scan()
    return {
        "_comment": (
            "覆盖率门面组定义（技术方案 §3.3、测试计划 §5.2 R5）。由 scripts/gen_coverage_groups.py "
            "按目录自动生成，勿手改；app/ 新增顶层目录先在脚本 GROUPS 登记再重新生成。"
        ),
        "generated_by": "scripts/gen_coverage_groups.py",
        "rule": "app/**/*.py 按最长目录前缀归组；基线数字见 tests/ci-coverage-baseline.json（CI 实测）",
        "groups": groups,
        "ungrouped": ungrouped,
    }


def main(argv: list[str]) -> int:
    check = "--check" in argv
    data = build()
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    rc = 0
    if check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print(f"FINDING {OUT.relative_to(ROOT).as_posix()} 与按目录重新生成的结果不一致（被手改或 app/ 有增删）："
                  f"运行 python scripts/gen_coverage_groups.py 重新生成后提交")
            rc = 1
        else:
            print(f"PASS ci-coverage-groups.json 与 app/ 目录同步（" + ", ".join(
                f"{n}={g['file_count']}" for n, g in data["groups"].items()) + "）")
    else:
        OUT.write_text(text, encoding="utf-8")
        print(f"wrote {OUT.relative_to(ROOT).as_posix()}（" + ", ".join(
            f"{n}={g['file_count']}" for n, g in data["groups"].items()) + "）")
    if data["ungrouped"]:
        print("FAIL app/ 下有未归组的文件：" + ", ".join(data["ungrouped"]))
        rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

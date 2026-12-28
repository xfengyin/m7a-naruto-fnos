#!/usr/bin/env python3
"""测试分片：面板侧 / 引擎侧两片，按「目录」或「标记」选择（切片 0.7；测试计划 §5.2 R3，按 Chief 口径收敛为两片）。

用法（在 CI 的 test 作业里，`--` 之后是透传给 pytest 的参数）：
  python scripts/run_test_shard.py --shard panel --select dir -- -q --tb=short -ra
  python scripts/run_test_shard.py --shard engine --select marker -- -q --tb=short
  python scripts/run_test_shard.py --list           只打印分类表，不跑 pytest

两种选择方式（开关 --select，CI 里由 SHARD_SELECT 控制，标记落地前用 dir）：
  dir     「目录分片」：tests/ 目前平铺且不能移动既有测试文件，所以按文件的静态特征归类——
          import 了 engine 包、或字符串里引用 app/engine / engine/ 的文件 → 引擎侧；
          其余（import panel/scheduler/gen_schema_runtime、引用 app/panel / panel.py，或两者皆无）→ 面板侧。
          两侧都有信号的文件：按路径加载 panel.py 门面的归面板侧（面板测试通常打桩引擎），否则归引擎侧，
          均标 mixed；无信号的归面板侧并标 unclassified。每个文件恰属一片。
  marker  「标记分片」：等 tests/conftest.py 按文件名打 mfa / dom 标记后切换——
          面板侧 = -m "not mfa and not dom"，引擎侧 = -m "mfa or dom"（对应测试计划的 core / dom+mfa 两片）。
分类表写进 $GITHUB_STEP_SUMMARY（若设置）。
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
ENGINE_IMPORTS = {"engine"}
PANEL_IMPORTS = {"panel", "scheduler", "gen_schema_runtime"}
ENGINE_PATHS = ("app/engine", "engine/")
PANEL_PATHS = ("app/panel", "panel.py", "scheduler.py", "gen_schema_runtime")
MARKER_EXPR = {"panel": "not mfa and not dom", "engine": "mfa or dom"}
# ci.yml 的 MFA 作业已点名执行的测试文件（需要 maafw/Pillow 的用例都由该作业跑），
# 分片不再重复收集它们（0.7 跳过清单残留修复：test_geometry_click_024_qa.py 的 3 例需 Pillow，
# 仅 MFA 作业装了 Pillow；引擎分片继续收集会再报 3 条 skip）。
MFA_JOB_FILES = {
    TESTS / "test_geometry_click_024_qa.py",
}


def signals(path: Path) -> tuple[set[str], set[str]]:
    eng, pan = set(), set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                (eng if top in ENGINE_IMPORTS else pan if top in PANEL_IMPORTS else set()).add(f"import {top}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top = node.module.split(".")[0]
            (eng if top in ENGINE_IMPORTS else pan if top in PANEL_IMPORTS else set()).add(f"import {top}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            if v == "engine":  # ROOT / "app" / "engine" / ... 这类逐段拼路径
                eng.add('"engine"')
            elif v == "panel":
                pan.add('"panel"')
            for s in ENGINE_PATHS:
                if s in v:
                    eng.add(f"\"{s}\"")
            for s in PANEL_PATHS:
                if s in v:
                    pan.add(f"\"{s}\"")
    return eng, pan


def classify() -> dict[str, dict]:
    files = sorted(set(TESTS.rglob("test_*.py")) | set(TESTS.rglob("*_test.py")))
    table = {}
    for f in files:
        if f in MFA_JOB_FILES:
            continue  # 由 MFA 作业执行，不参与分片
        eng, pan = signals(f)
        if eng and pan:
            if any('"panel.py"' in s for s in pan):
                table[f] = ("panel", "mixed→面板侧（按路径加载 panel.py 门面）", sorted(eng | pan))
            else:
                table[f] = ("engine", "mixed→引擎侧", sorted(eng | pan))
        elif eng:
            table[f] = ("engine", "import/路径指向 app/engine", sorted(eng))
        elif pan:
            table[f] = ("panel", "import/路径指向 app/panel", sorted(pan))
        else:
            table[f] = ("panel", "unclassified（默认面板侧）", [])
    return table


def main() -> int:
    args = sys.argv[1:]
    shard = engine = None
    select = "dir"
    passthrough: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--shard":
            shard = args[i + 1]; i += 2
        elif args[i] == "--select":
            select = args[i + 1]; i += 2
        elif args[i] == "--list":
            shard = "--list"; i += 1
        elif args[i] == "--":
            passthrough = args[i + 1:]; break
        else:
            print(f"未知参数 {args[i]}", file=sys.stderr); return 2
    if shard == "--list":
        for f, (side, why, sig) in classify().items():
            print(f"{side:6s} {f.relative_to(ROOT).as_posix()}  [{why}{('：' + '，'.join(sig)) if sig else ''}]")
        return 0
    if shard not in MARKER_EXPR or select not in ("dir", "marker"):
        print("用法：--shard {panel|engine} --select {dir|marker} -- <pytest 参数>", file=sys.stderr)
        return 2
    table = classify()
    mine = [f for f, (side, _, _) in table.items() if side == shard]
    other = len(table) - len(mine)
    lines = [f"### 测试分片 `{shard}`（{select} 模式）：本片 {len(mine)} 个文件，另一片 {other} 个", "",
             "| 文件 | 归类依据 |", "|---|---|"]
    lines += [f"| {f.relative_to(ROOT).as_posix()} | {why}{('：' + '，'.join(sig)) if sig else ''} |"
              for f, (side, why, sig) in table.items() if side == shard]
    if MFA_JOB_FILES:
        lines += ["", "不参与分片（由 MFA 作业点名执行）：" + "、".join(sorted(f.relative_to(ROOT).as_posix() for f in MFA_JOB_FILES))]
    summary = "\n".join(lines)
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(summary + "\n")
    if select == "marker":
        cmd = [sys.executable, "-m", "pytest", "tests/", "-m", MARKER_EXPR[shard], *passthrough]
    else:
        if not mine:
            print(f"FAIL 分片 {shard} 没有选中任何测试文件", file=sys.stderr)
            return 1
        cmd = [sys.executable, "-m", "pytest", *(f.relative_to(ROOT).as_posix() for f in mine), *passthrough]
    print("+ " + " ".join(cmd))
    sys.stdout.flush()
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())

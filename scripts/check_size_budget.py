#!/usr/bin/env python3
"""规模阈值门禁（技术方案 §3.2 ④、§3.3、§5 阶段 5·2；用户已按方案 1 确认豁免）。

阈值（完成标准第 2 条）：
  单文件 ≤ 800 行；单函数 ≤ 80 行；圈复杂度 CC ≤ 15。
  「单函数行数」= end_lineno - lineno + 1（含装饰器与签名行）；「文件行数」= 物理行数。

豁免（tests/ci-size-exemptions.json，用户 2026-12-28 按方案 1 确认：保留旧锚点层 6 个函数）：
  task/collect.py::collect_anchor、task/collect_batch.py::_detect_kicked、::main、
  task/backfill.py::measure、::main、task/flow.py::run_round
  豁免项**仍被统计并打印**，只是不计入阻断；是否在 0.1.31+ 下线旧层由产品另行决策。

两种模式：
  报告模式（默认）：只打印违规清单，有违规也 exit 0；末行打印 REPORT。
  强制模式（--enforce，阶段 5·2 起在 CI 启用）：豁免清单外有违规即 exit 1。

CC 后端：
  优先 radon（若可 import），否则用内置 AST 实现（McCabe 口径：if/elif/for/while/except/
  with/assert/ifexp/comprehension(+if)/match case 各 +1，BoolOp +(操作数-1)）。
  末行打印所用后端；两套后端的数字可能相差 ±1，CI 与本地必须看同一后端。

用法：
  python3 scripts/check_size_budget.py              # 报告模式
  python3 scripts/check_size_budget.py --enforce    # 强制模式
  python3 scripts/check_size_budget.py --self-test  # 负对照：超阈值的坏树必须被检出
  python3 scripts/check_size_budget.py --write-exemptions   # 用默认 6 项写豁免文件
退出码：报告模式 0；强制模式 0 PASS / 1 FAIL；2 SELF-ERROR。
"""
from __future__ import annotations

import ast
import json
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
EXEMPTIONS = ROOT / "tests" / "ci-size-exemptions.json"

MAX_FILE_LINES = 800
MAX_FUNC_LINES = 80
MAX_CC = 15

DEFAULT_EXEMPTIONS = [
    {"file": "app/engine/task/collect.py", "func": "collect_anchor", "reason": "旧锚点层（NARUTO_TASK_ENGINE=legacy）；用户 2026-12-28 按方案 1 确认豁免并保留"},
    {"file": "app/engine/task/collect_batch.py", "func": "_detect_kicked", "reason": "旧锚点层；同上"},
    {"file": "app/engine/task/collect_batch.py", "func": "main", "reason": "旧锚点层；同上"},
    {"file": "app/engine/task/backfill.py", "func": "measure", "reason": "旧锚点层；同上"},
    {"file": "app/engine/task/backfill.py", "func": "main", "reason": "旧锚点层；同上"},
    {"file": "app/engine/task/flow.py", "func": "run_round", "reason": "旧锚点层；同上"},
]


@dataclass(frozen=True)
class Violation:
    kind: str  # file-lines | func-lines | cc
    file: str
    func: str
    line: int
    value: int
    limit: int


def cc_builtin(node: ast.AST) -> int:
    """McCabe 圈复杂度（radon 兼容口径）。"""
    c = 1
    for n in ast.walk(node):
        if isinstance(n, (ast.If, ast.For, ast.While, ast.AsyncFor, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp, ast.Assert)):
            c += 1
        elif isinstance(n, ast.BoolOp):
            c += len(n.values) - 1
        elif isinstance(n, ast.comprehension):
            c += 1 + len(n.ifs)
        elif isinstance(n, ast.Match):
            c += len(n.cases)
        elif isinstance(n, ast.Try):
            c += len(n.handlers)
    return c


def _backend() -> str:
    try:
        import radon  # noqa: F401
        return "radon"
    except ImportError:
        return "builtin-ast"


def cc_of(fn: ast.FunctionDef, backend: str, src: str) -> int:
    if backend == "radon":
        from radon.complexity import cc_visit
        for block in cc_visit(ast.get_source_segment(src, fn) or ""):
            if getattr(block, "name", None) == fn.name:
                return block.complexity
        return cc_builtin(fn)  # 理论上不会到：同名块必然在
    return cc_builtin(fn)


def iter_py_files(root: Path):
    for py in sorted(root.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        yield py


def findings(root: Path, backend: str, exemptions: list[dict]) -> list[Violation]:
    out: list[Violation] = []
    exempt = {(e["file"], e["func"]) for e in exemptions}
    for py in iter_py_files(root):
        rel = py.relative_to(root.parent).as_posix()
        src = py.read_text(encoding="utf-8")
        lines = src.count("\n") + (0 if src.endswith("\n") else 1)
        if lines > MAX_FILE_LINES:
            out.append(Violation("file-lines", rel, "<file>", 1, lines, MAX_FILE_LINES))
        tree = ast.parse(src, filename=str(py))
        for n in ast.walk(tree):
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            flen = n.end_lineno - n.lineno + 1
            if flen > MAX_FUNC_LINES:
                out.append(Violation("func-lines", rel, n.name, n.lineno, flen, MAX_FUNC_LINES))
            cc = cc_of(n, backend, src)
            if cc > MAX_CC:
                out.append(Violation("cc", rel, n.name, n.lineno, cc, MAX_CC))
    # 标注豁免但不删除
    marked = []
    for v in out:
        if (v.file, v.func) in exempt:
            marked.append(Violation(v.kind + "(exempt)", v.file, v.func, v.line, v.value, v.limit))
        else:
            marked.append(v)
    return marked


def load_exemptions() -> list[dict]:
    if not EXEMPTIONS.is_file():
        return []
    data = json.loads(EXEMPTIONS.read_text(encoding="utf-8"))
    return data.get("functions", data) if isinstance(data, dict) else data


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    backend = _backend()
    if "--write-exemptions" in sys.argv:
        EXEMPTIONS.write_text(
            json.dumps(
                {
                    "_comment": "规模阈值豁免清单；用户 2026-12-28 按方案 1 确认（保留旧锚点层）。改动须另开带 ci-baseline 标签的 PR 并经用户确认",
                    "thresholds": {"file_lines": MAX_FILE_LINES, "func_lines": MAX_FUNC_LINES, "cc": MAX_CC},
                    "functions": DEFAULT_EXEMPTIONS,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"SIZE-BUDGET: 已写入 {EXEMPTIONS.relative_to(ROOT)}（{len(DEFAULT_EXEMPTIONS)} 项豁免）")
        return 0

    exemptions = load_exemptions()
    try:
        vs = findings(APP, backend, exemptions)
    except SyntaxError as e:
        print(f"SIZE-BUDGET: SELF-ERROR 解析失败: {e}")
        return 2
    enforce = "--enforce" in sys.argv
    blocking = [v for v in vs if "(exempt)" not in v.kind]
    exempt = [v for v in vs if "(exempt)" in v.kind]
    for v in vs:
        tag = "EXEMPT" if "(exempt)" in v.kind else "FINDING"
        print(f"SIZE-BUDGET: {tag} {v.kind.replace('(exempt)', '')} {v.file}:{v.line} {v.func} = {v.value} (limit {v.limit})")
    print(f"SIZE-BUDGET: 豁免清单 {len(exemptions)} 项，命中 {len(exempt)} 条；豁免清单外违规 {len(blocking)} 条（阈值 文件≤{MAX_FILE_LINES} 函数≤{MAX_FUNC_LINES} CC≤{MAX_CC}；后端 {backend}）")
    if enforce:
        if blocking:
            print(f"SIZE-BUDGET: FAIL（豁免清单外 {len(blocking)} 条违规）")
            return 1
        print("SIZE-BUDGET: PASS（豁免清单外 0 违规）")
        return 0
    print(f"SIZE-BUDGET: REPORT（报告模式，不阻断；强制模式用 --enforce）")
    return 0


def self_test() -> int:
    """负对照：构造超阈值的坏树，报告必须检出；正对照：空树 0 违规。"""
    import tempfile

    bad = (
        "def big():\n" + "    x = 1\n" * 90 + "    return x\n"  # 92 行 > 80
        + "def deep(a, b, c):\n" + "".join(f"    if a and b and c:\n        return {i}\n" for i in range(6))  # CC 高
    )
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "x.py").write_text(bad, encoding="utf-8")
        vs = findings(d, "builtin-ast", [])
    kinds = {v.kind for v in vs}
    ok = "func-lines" in kinds and "cc" in kinds
    print(f"SIZE-BUDGET: SELF-TEST {'PASS' if ok else 'FAIL'}（坏树检出 {len(vs)} 条: {sorted(kinds)}）")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "ok.py").write_text("def f():\n    return 1\n", encoding="utf-8")
        vs2 = findings(d, "builtin-ast", [])
    ok2 = not vs2
    print(f"SIZE-BUDGET: SELF-TEST {'PASS' if ok2 else 'FAIL'}（正对照 {len(vs2)} 条）")
    # 豁免生效对照：把坏函数登记为豁免，blocking 应为 0
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "x.py").write_text("def big():\n" + "    x = 1\n" * 90 + "    return x\n", encoding="utf-8")
        vs3 = findings(d, "builtin-ast", [{"file": "app/x.py", "func": "big"}])
    ok3 = all("(exempt)" in v.kind for v in vs3)
    print(f"SIZE-BUDGET: SELF-TEST {'PASS' if ok3 else 'FAIL'}（豁免生效：{[v.kind for v in vs3]}）")
    return 0 if (ok and ok2 and ok3) else 1


if __name__ == "__main__":
    sys.exit(main())

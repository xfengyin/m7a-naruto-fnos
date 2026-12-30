#!/usr/bin/env python3
"""规模阈值门禁（技术方案 §3.2 ④、§3.3、§5 阶段 5·2；用户已按方案 1 确认豁免）。

阈值（完成标准第 2 条）：
  单文件 ≤ 800 行；单函数 ≤ 80 行；圈复杂度 CC ≤ 15。
  「单函数行数」= end_lineno - lineno + 1（含装饰器与签名行）；「文件行数」= 物理行数。

豁免（tests/ci-size-exemptions.json，用户 2026-12-28 按方案 1 确认：保留旧锚点层 6 个函数）：
  task/collect.py::collect_anchor、task/collect_batch.py::_detect_kicked、::main、
  task/backfill.py::measure、::main、task/flow.py::run_round
  豁免项**仍被统计并打印**，只是不计入阻断；是否在 0.1.31+ 下线旧层由产品另行决策。

  豁免按**配额**匹配，不是「键在不在」（O-5 / §5.71 第 4 条）：一条 `(file, func)` 豁免只豁免
  **一个函数定义**（= 同一 `(file, func, line)` 分组；同组的 func-lines + cc 一起豁免，故
  「6 项豁免命中 8 条」口径不变）。同一文件里出现**第二个同名函数**时，超出配额的照常计入违规
  —— 否则阶段 5 拆 `backfill.main` / `runner.main` 这类有豁免的文件时，新拆出的同名函数会被
  旧豁免条目静默放过，门禁等于失效（实测：旧集合语义阻断 38 条，新配额语义 39 条）。

两种模式：
  报告模式（默认）：只打印违规清单，有违规也 exit 0；末行打印 REPORT。
  强制模式（--enforce，阶段 5·2 起在 CI 启用）：豁免清单外有违规即 exit 1。

基线模式（--diff-baseline，阶段 5 第一步；清单 §4 / 裁定 §5.66 第 3 条）：
  阶段 5 的违规是**存量**（38 条），清零前不能直接开 `--enforce`（改一处又会冒新的一条，
  CI 会反复红）。所以先把当前存量钉进 `tests/ci-size-baseline.json`，CI 只判**新增**：
  当前违规集与基线的差集非空即 exit 1，已有条目不算违规。
  判据键 = `kind|file|func`（**不含行号**）—— 行号会随无关改动漂移，用行号当键会让门禁变脆。
  只判「新增」不判「消除」：消除是阶段 5 的目标，不该红；但会把「已消除 N 条」打出来，
  提醒在同一个 PR 里刷新基线（`--write-baseline`）。
  这条模式**必须有负控**（没有负控就是假门禁，§5.64 M-2 的教训）：见 `--self-test` 的后两组。

CC 后端：
  优先 radon（若可 import），否则用内置 AST 实现（McCabe 口径：if/elif/for/while/except/
  with/assert/ifexp/comprehension(+if)/match case 各 +1，BoolOp +(操作数-1)）。
  末行打印所用后端；两套后端的数字可能相差 ±1，CI 与本地必须看同一后端。

用法：
  python3 scripts/check_size_budget.py              # 报告模式
  python3 scripts/check_size_budget.py --enforce    # 强制模式
  python3 scripts/check_size_budget.py --self-test  # 负对照：超阈值的坏树必须被检出
  python3 scripts/check_size_budget.py --write-exemptions   # 用默认 6 项写豁免文件
  python3 scripts/check_size_budget.py --diff-baseline       # 基线模式：只判新增（阶段 5 CI 用这个）
  python3 scripts/check_size_budget.py --write-baseline      # 把当前违规集写成新基线
退出码：报告模式 0；强制模式 0 PASS / 1 FAIL；2 SELF-ERROR。
"""
from __future__ import annotations

import ast
import json
import sys
from collections import Counter
from dataclasses import dataclass, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
EXEMPTIONS = ROOT / "tests" / "ci-size-exemptions.json"
BASELINE = ROOT / "tests" / "ci-size-baseline.json"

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
    # 配额（不是集合）：同 (file, func) 的多条豁免条目 = 可豁免的**函数定义个数**
    exempt_quota: Counter = Counter((e["file"], e["func"]) for e in exemptions)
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
    # 标注豁免但不删除 —— **按配额**，不是「键在不在」（O-5 / §5.71 第 4 条）
    # 旧实现用 `exempt = {(file, func)}` 集合：同一文件里第二个同名函数（阶段 5 拆函数时必然出现）
    # 会被同一豁免条目静默放过 —— 实测在 backfill.py 造第二个 main 后 `--enforce` 与
    # `--diff-baseline` 都不报，门禁等于失效。
    # 现在按「函数定义」分组（file, func, 同一 line）匹配配额：一条豁免只豁免**一个**函数定义，
    # 超出配额的同名定义照常计入违规（fail-loud）。同一定义的 func-lines + cc 两条一起豁免，
    # 所以「6 项豁免命中 8 条」的既有口径不变。
    marked: list[Violation] = []
    used: Counter = Counter()
    groups: dict[tuple[str, str, int], list[Violation]] = {}
    for v in out:
        groups.setdefault((v.file, v.func, v.line), []).append(v)
    for key in sorted(groups, key=lambda k: (k[0], k[2], k[1])):
        file_, func_, _line = key
        if used[(file_, func_)] < exempt_quota.get((file_, func_), 0):
            used[(file_, func_)] += 1
            for v in groups[key]:
                marked.append(Violation(v.kind + "(exempt)", v.file, v.func, v.line, v.value, v.limit))
        else:
            marked.extend(groups[key])
    return marked


def load_exemptions() -> list[dict]:
    if not EXEMPTIONS.is_file():
        return []
    data = json.loads(EXEMPTIONS.read_text(encoding="utf-8"))
    return data.get("functions", data) if isinstance(data, dict) else data


#: 基线判据键：`kind|file|func`。**不含行号** —— 行号随无关改动漂移，用行号当键会让门禁变脆。
def baseline_key(v: Violation) -> str:
    return "%s|%s|%s" % (v.kind.replace("(exempt)", ""), v.file, v.func)


def load_baseline(path: Path | None = None) -> list[dict]:
    """读基线文件，返回条目列表（含 kind/file/func/line/value）；缺失/格式不对抛给调用方。"""
    p = path or BASELINE
    data = json.loads(p.read_text(encoding="utf-8"))
    items = data.get("violations", data) if isinstance(data, dict) else data
    return list(items)


def baseline_key_of(kind: str, file: str, func: str) -> str:
    return "%s|%s|%s" % (kind.replace("(exempt)", ""), file, func)


def diff_against(current: list[Violation], baseline: list[dict]) -> tuple[list[Violation], list[str]]:
    """返回 (新增违规, 已消除的键清单)。判据是**同键条数**，不是「键在不在」。

    为什么用多重集（§5.67 M-1）：`findings()` 用 `ast.walk` 扫**全部** FunctionDef，
    同一个文件里可以有同名函数（模块级 `run` + 类方法 `run`、嵌套函数……），仓库里
    11 个文件命中。用 `set` 去重会让「第二个同名函数新增一条违规」折叠进已有键 →
    当前 39 条却报「新增 0」——**静默漏检**。改用 `Counter` 后判据变成「同键条数是否变多」，
    键仍然不含行号（行号随无关改动漂移，用行号当键会让门禁变脆）。

    归因（只影响打印哪一条，不影响判定）：两遍匹配 —— 先按 `(value, line)` 精确吃掉基线条目，
    再按 `value` 多重集吃掉「行号漂移」的条目，剩下的才是新增。这样**同键同值**时也能报出
    真正新增的那一行（旧实现会报既有低行号，O-4 / §5.71 第 5 条）。
    **已知取舍**：判定只看**条数**，不看数值大小 —— 既有函数的 cc 从 18 恶化到 19（条数不变）
    不会红。这是刻意的：阶段 5 拆分会让数值大幅下降但条数不变，按数值判会把「改进」判成红。
    """
    base_count: Counter = Counter(baseline_key_of(it["kind"], it["file"], it["func"]) for it in baseline)
    base_vals: dict[str, Counter] = {}
    for it in baseline:
        base_vals.setdefault(baseline_key_of(it["kind"], it["file"], it["func"]), Counter())[
            it.get("value")
        ] += 1

    cur_by_key: dict[str, list[Violation]] = {}
    for v in current:
        cur_by_key.setdefault(baseline_key(v), []).append(v)

    new: list[Violation] = []
    for key, vs in cur_by_key.items():
        extra = len(vs) - base_count.get(key, 0)
        if extra <= 0:
            continue
        # 归因（只影响打印哪一条，不影响判定）：两遍匹配，确保报出**真正新增**的那一条。
        # 旧实现按「值不在基线该键的值集合里」再按行号排序，两个同名同值时会把**既有的低行号**
        # 报成新增（O-4：判定对、排查会看错行）。现在先按 `(value, line)` 精确吃掉基线条目
        # （既能对齐同值同行的既有条目，也能容忍行号漂移——第二遍按 value 多重集匹配）。
        remaining: Counter = Counter((it.get("value"), it.get("line")) for it in baseline
                                     if baseline_key_of(it["kind"], it["file"], it["func"]) == key)
        leftover: list[Violation] = []
        for v in sorted(vs, key=lambda x: x.line):
            if remaining[(v.value, v.line)] > 0:      # 第一遍：同值同行 = 同一条
                remaining[(v.value, v.line)] -= 1
            else:
                leftover.append(v)
        # 第二遍的**漂移预算**只取「第一遍没精确匹配上的基线条目」（M-2 / §5.74）：
        # 若用整份基线建 by_value，已精确匹配过的条目会被重复当作漂移预算，把多条同值新增
        # 一并「解释掉」→ 少报（实测 extra=2 只报 1 条）。用剩余条目做预算后，
        # by_value 总数 == 未匹配基线数，故 unmatched 至少 extra 条。
        drift_budget: Counter = Counter()
        for (value, _line), n in remaining.items():
            drift_budget[value] += n
        unmatched: list[Violation] = []
        for v in leftover:
            # 同值不同行 = 行号漂移（吃掉，不报）
            if drift_budget[v.value] > 0:
                drift_budget[v.value] -= 1
            else:
                unmatched.append(v)
        # 报 unmatched（真正新增）；条数不足 extra 时按行号从大到小补齐（最新行优先），
        # 保证「报出条数 == extra」，输出不与「当前 N / 基线 M / 新增 K」自相矛盾。
        report = sorted(unmatched, key=lambda x: x.line)
        if len(report) < extra:
            extra_pool = [v for v in sorted(vs, key=lambda x: -x.line) if v not in report]
            report = report + extra_pool[: extra - len(report)]
        new.extend(report[:extra])
    gone: list[str] = []
    for key, n in base_count.items():
        missing = n - len(cur_by_key.get(key, []))
        gone.extend([key] * missing)
    return new, sorted(gone)


def diff_baseline_report(app_root: Path, baseline_path: Path | None = None) -> int:
    """基线模式：当前违规集相对基线的**新增**条目非空即 1（存量不算违规）。"""
    try:
        baseline = load_baseline(baseline_path)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"SIZE-BUDGET: SELF-ERROR 基线文件不可用（{baseline_path or BASELINE}）: {e}")
        return 2
    backend = _backend()
    try:
        current = [v for v in findings(app_root, backend, load_exemptions()) if "(exempt)" not in v.kind]
    except SyntaxError as e:
        print(f"SIZE-BUDGET: SELF-ERROR 解析失败: {e}")
        return 2
    new, gone = diff_against(current, baseline)
    for v in new:
        print(f"SIZE-BUDGET: NEW {v.kind} {v.file}:{v.line} {v.func} = {v.value} (limit {v.limit})")
    print(
        "SIZE-BUDGET: BASELINE 钉住 %d 条；当前 %d 条；新增 %d 条；已消除 %d 条（后端 %s）"
        % (len(baseline), len(current), len(new), len(gone), backend)
    )
    if gone:
        print(
            "SIZE-BUDGET: NOTE 已消除 %d 条（不阻断），请在同一个 PR 里跑 --write-baseline 刷新基线: %s"
            % (len(gone), ", ".join(gone))
        )
    if new:
        print(f"SIZE-BUDGET: FAIL（新增 {len(new)} 条违规；阶段 5 只允许减不增）")
        return 1
    print("SIZE-BUDGET: PASS（无新增违规）")
    return 0


def write_baseline() -> int:
    """把当前违规集写成基线（阶段 5 各 PR 消除后刷新用）。"""
    backend = _backend()
    current = [v for v in findings(APP, backend, load_exemptions()) if "(exempt)" not in v.kind]
    payload = {
        "_comment": "规模阈值**存量**基线（阶段 5 第一步）；CI 用 --diff-baseline 只判新增。"
        "只允许减少：每次消除请在同一个 PR 里跑 --write-baseline 刷新本文件",
        "thresholds": {"file_lines": MAX_FILE_LINES, "func_lines": MAX_FUNC_LINES, "cc": MAX_CC},
        "key": "kind|file|func（不含行号：行号随无关改动漂移）",
        "backend": backend,
        "count": len(current),
        "violations": [
            {"kind": v.kind, "file": v.file, "func": v.func, "line": v.line, "value": v.value, "limit": v.limit}
            for v in sorted(current, key=baseline_key)
        ],
    }
    BASELINE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"SIZE-BUDGET: 已写入 {BASELINE.relative_to(ROOT)}（{len(current)} 条存量）")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    if "--diff-baseline" in sys.argv:
        return diff_baseline_report(APP)
    if "--write-baseline" in sys.argv:
        return write_baseline()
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

    # ---- 基线模式（--diff-baseline）三组：正对照 + 两条负控 ----
    # 没有负控就是假门禁（§5.64 M-2 的教训）：必须证明「新增一条存量外的违规会红」。
    import contextlib
    import io
    import json as _json

    def _baseline_case(violations_in_baseline, drop_keys=(), extra_keys=()):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "app"
            d.mkdir()
            (d / "x.py").write_text(bad, encoding="utf-8")
            cur = findings(d, "builtin-ast", [])
            entries = [
                {"kind": v.kind, "file": v.file, "func": v.func, "line": v.line, "value": v.value, "limit": v.limit}
                for v in cur
                if baseline_key(v) not in drop_keys
            ] if violations_in_baseline else []
            entries += [{"kind": k[0], "file": k[1], "func": k[2]} for k in extra_keys]
            bp = Path(td) / "b.json"
            bp.write_text(_json.dumps({"violations": entries}, ensure_ascii=False), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = diff_baseline_report(d, bp)
            return rc, buf.getvalue()

    rc_pos, out_pos = _baseline_case(True)
    ok4 = rc_pos == 0 and "新增 0 条" in out_pos
    print(f"SIZE-BUDGET: SELF-TEST {'PASS' if ok4 else 'FAIL'}（基线正对照：存量全登记 rc={rc_pos}）")

    # 负控①：把 cc 那条从基线里摘掉 ⇒ 它成了「新增」⇒ 必须 rc=1 且打印 NEW
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "x.py").write_text(bad, encoding="utf-8")
        cur = findings(d, "builtin-ast", [])
        cc_keys = {baseline_key(v) for v in cur if v.kind == "cc"}
    rc_neg, out_neg = _baseline_case(True, drop_keys=cc_keys)
    ok5 = rc_neg == 1 and "NEW cc" in out_neg and "FAIL（新增 1 条违规" in out_neg
    print(f"SIZE-BUDGET: SELF-TEST {'PASS' if ok5 else 'FAIL'}（负控①新增违规：rc={rc_neg}，检出 NEW={'NEW cc' in out_neg}）")

    # 负控②（反向）：基线里多一条不存在的 ⇒ 只算「已消除」⇒ 必须 rc=0，不许误红
    rc_ghost, out_ghost = _baseline_case(True, extra_keys=[("cc", "app/ghost.py", "gone")])
    ok6 = rc_ghost == 0 and "已消除 1 条" in out_ghost
    print(f"SIZE-BUDGET: SELF-TEST {'PASS' if ok6 else 'FAIL'}（负控②消除不阻断：rc={rc_ghost}）")

    # 负控③（同名碰撞，§5.67 M-1）：同一文件里两个同名 `def dup()`，基线只登记一条，
    # 第二条必须是「新增」——这是 set 去重会漏检的那个方向。
    dup = (
        "def dup(a, b):\n"
        + "".join(f"    if a and b:\n        a = {i}\n" for i in range(16))
        + "    return a\n"
    )
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "dup.py").write_text(dup, encoding="utf-8")
        one = [v for v in findings(d, "builtin-ast", [])]
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "dup.py").write_text(dup + "\n" + dup, encoding="utf-8")
        two = findings(d, "builtin-ast", [])
        bp = Path(td) / "b.json"
        bp.write_text(
            _json.dumps(
                {"violations": [
                    {"kind": v.kind, "file": v.file, "func": v.func, "line": v.line, "value": v.value}
                    for v in one
                ]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_dup = diff_baseline_report(d, bp)
        out_dup = buf.getvalue()
    ok7 = (
        len(one) >= 1
        and len(two) == 2 * len(one)
        and rc_dup == 1
        and f"新增 {len(one)} 条" in out_dup
        and "NEW cc" in out_dup
    )
    print(
        f"SIZE-BUDGET: SELF-TEST {'PASS' if ok7 else 'FAIL'}"
        f"（负控③同名碰撞：单条 {len(one)} / 双条 {len(two)}，rc={rc_dup}，检出 NEW={'NEW cc' in out_dup}）"
    )

    # 负控④（O-5 / §5.71 第 4 条）：有豁免的文件里出现**第二个同名函数** → 必须报，不能静默 EXEMPT
    dup2 = (
        "def main(a):\n"
        + "".join(f"    if a and {i}:\n        a = {i}\n" for i in range(16))
        + "    return a\n"
    )
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "app"
        d.mkdir()
        (d / "x.py").write_text(dup2 + "\n" + dup2, encoding="utf-8")
        ex = [{"file": "app/x.py", "func": "main"}]
        marked = findings(d, "builtin-ast", ex)
    blocked = [v for v in marked if "(exempt)" not in v.kind]
    ok8 = len(marked) == 2 and len(blocked) == 1
    print(
        f"SIZE-BUDGET: SELF-TEST {'PASS' if ok8 else 'FAIL'}"
        f"（负控④豁免不吞同名：共 {len(marked)} 条，其中阻断 {len(blocked)} 条（期望 1））"
    )

    # 负控⑤（O-4）：同键**同值**的两条，新增归因必须指向**新行号**（不是既有低行号）
    V = Violation
    base_entry = [{"kind": "cc", "file": "app/x.py", "func": "f", "line": 268, "value": 18}]
    cur = [V("cc", "app/x.py", "f", 268, 18, 15), V("cc", "app/x.py", "f", 462, 18, 15)]
    new_v, _gone = diff_against(cur, base_entry)
    ok9 = len(new_v) == 1 and new_v[0].line == 462
    print(
        f"SIZE-BUDGET: SELF-TEST {'PASS' if ok9 else 'FAIL'}"
        f"（负控⑤同值归因：新增 {len(new_v)} 条，行号 {[v.line for v in new_v]}（期望 [462]））"
    )

    # 负控⑥（M-2 / §5.74）：同值 + **多条**新增时，报出条数必须等于 extra
    base1 = [{"kind": "cc", "file": "app/x.py", "func": "f", "line": 268, "value": 18}]
    cur_multi = [Violation("cc", "app/x.py", "f", 268, 18, 15),
                 Violation("cc", "app/x.py", "f", 462, 18, 15),
                 Violation("cc", "app/x.py", "f", 700, 18, 15)]
    new_multi, _ = diff_against(cur_multi, base1)
    ok10 = sorted(v.line for v in new_multi) == [462, 700]
    print(
        f"SIZE-BUDGET: SELF-TEST {'PASS' if ok10 else 'FAIL'}"
        f"（负控⑥同值多新增：报出 {len(new_multi)} 条 {sorted(v.line for v in new_multi)}"
        f"（期望 [462, 700]））"
    )

    # 负控⑦（M-2 反向）：纯行号漂移不得报（漂移预算按「未匹配基线」算，不能把既有条目当新增）
    new_drift, _ = diff_against([Violation("cc", "app/x.py", "f", 300, 18, 15)], base1)
    ok11 = new_drift == []
    print(
        f"SIZE-BUDGET: SELF-TEST {'PASS' if ok11 else 'FAIL'}"
        f"（负控⑦纯行号漂移：报出 {len(new_drift)} 条（期望 0））"
    )

    return 0 if (ok and ok2 and ok3 and ok4 and ok5 and ok6 and ok7 and ok8 and ok9
                 and ok10 and ok11) else 1


if __name__ == "__main__":
    sys.exit(main())

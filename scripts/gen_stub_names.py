#!/usr/bin/env python3
"""生成「被测试打桩的入口名字」名单（tests/ci-stub-names.json）+ 读取处统计。

口径（裁定 1.2 R-晚绑定、§5.2 第 3 条）：
  - 扫描 tests/ 下全部 *.py，用 AST 找出对入口模块对象打桩的调用：
        setattr(<panel>, "X", ...)            # panel 是测试里给入口模块起的变量名
        monkeypatch.setattr(<panel>, "X", ...)  # 同上
        <panel>.X = ...                        # 直接赋值（少见，一并计入）
    其中 <panel> 是按路径加载 app/panel/panel.py 后绑定的模块对象。
  - 名单 = 这些调用里出现的字符串字面量 X 的集合（去重、排序）。
  - 「读取处」= app/panel/panel.py 里对名单中名字的 ast.Name(Load) 引用数，
    用 ast.walk 全树遍历（含嵌套函数、推导式、lambda）。
  - 「(名字, 所在函数)」去重对数：所在函数 = **最近的包裹 FunctionDef**
    （Handler 的每个方法各算一个，嵌套函数各算一个），与裁定 §4 数字表口径一致。

用法：
  python3 scripts/gen_stub_names.py            # 打印名单与统计，并与 tests/ci-stub-names.json 比对
  python3 scripts/gen_stub_names.py --write    # 把名单写入 tests/ci-stub-names.json
退出码：0 = 名单与落盘文件一致；1 = 不一致或文件缺失；2 = 自身错误（没有 tests/ 或 app/）。
"""
from __future__ import annotations

import ast
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
PANEL = ROOT / "app" / "panel" / "panel.py"
OUT = ROOT / "tests" / "ci-stub-names.json"


class _PanelLoaderVisitor(ast.NodeVisitor):
    """找出测试文件里「哪个变量名持有入口模块 panel」。

    识别两种加载形态（b35eaaf 的 tests/ 实际使用）：
      m = importlib.util.module_from_spec(spec)   且 spec 指向 …/panel.py
      m = importlib.import_module("panel")        / from panel import … 之外的动态形态
    这里取保守做法：凡 module_from_spec(...) 的返回值被赋给的变量名、
    以及任何名为 `panel` 的变量名，都视作入口模块对象。
    """

    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802
        if isinstance(node.value, ast.Call) and _is_module_from_spec(node.value):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    self.names.add(tgt.id)
        self.generic_visit(node)


def _is_module_from_spec(call: ast.Call) -> bool:
    f = call.func
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
    return name == "module_from_spec"


def _target_names(src: ast.Module) -> set[str]:
    v = _PanelLoaderVisitor()
    v.visit(src)
    v.names.add("panel")  # 常规别名：测试普遍直接写 `panel`
    return v.names


def _stubbed_names(src: ast.Module, targets: set[str]) -> Counter:
    """返回 名字 -> 打桩调用次数。"""
    hits: Counter = Counter()
    for node in ast.walk(src):
        # 形态 1/2：setattr(x, "N", ...) / monkeypatch.setattr(x, "N", ...)
        if isinstance(node, ast.Call):
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if fname == "setattr" and len(node.args) >= 2:
                tgt, name = node.args[0], node.args[1]
                if isinstance(tgt, ast.Name) and tgt.id in targets and isinstance(name, ast.Constant) and isinstance(name.value, str):
                    hits[name.value] += 1
            continue
        # 形态 3：x.N = ...
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets_list = node.targets if isinstance(node, ast.Assign) else [node.target]
            for tgt in targets_list:
                if (
                    isinstance(tgt, ast.Attribute)
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id in targets
                ):
                    hits[tgt.attr] += 1
    return hits


def _enclosing_func_of(tree: ast.Module) -> dict[int, str]:
    """每个节点的 lineno -> 最近的包裹函数名（模块级记 '<module>'）。"""
    owner: dict[int, str] = {}

    def walk(node: ast.AST, cur: str) -> None:
        for child in ast.iter_child_nodes(node):
            nxt = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else cur
            lo, hi = getattr(child, "lineno", 0), getattr(child, "end_lineno", 0) or 0
            for ln in range(lo, hi + 1):
                owner[ln] = nxt
            walk(child, nxt)

    walk(tree, "<module>")
    return owner


def collect() -> tuple[Counter, dict[str, list[str]], int]:
    per_name_files: dict[str, set[str]] = defaultdict(set)
    total: Counter = Counter()
    nfiles = 0
    for py in sorted(TESTS.glob("*.py")):
        try:
            src = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        except SyntaxError as e:  # pragma: no cover - 测试文件应可解析
            print(f"GEN-STUB-NAMES: SELF-ERROR 解析失败 {py.name}: {e}", file=sys.stderr)
            sys.exit(2)
        nfiles += 1
        targets = _target_names(src)
        for name, cnt in _stubbed_names(src, targets).items():
            total[name] += cnt
            per_name_files[name].add(py.name)
    return total, {k: sorted(v) for k, v in per_name_files.items()}, nfiles


def panel_read_stats(names: list[str]) -> tuple[Counter, int]:
    """panel.py 内对名单名字的 ast.Name(Load) 引用：总读取处数、(名字, 所在函数) 去重对数。"""
    tree = ast.parse(PANEL.read_text(encoding="utf-8"), filename=str(PANEL))
    owner = _enclosing_func_of(tree)
    wanted = set(names)
    per_name: Counter = Counter()
    pairs: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in wanted:
            per_name[node.id] += 1
            pairs.add((node.id, owner.get(node.lineno, "<unknown>")))
    return per_name, len(pairs)


def main() -> int:
    if not TESTS.is_dir() or not PANEL.is_file():
        print("GEN-STUB-NAMES: SELF-ERROR 找不到 tests/ 或 app/panel/panel.py", file=sys.stderr)
        return 2
    total, per_name_files, nfiles = collect()
    names = sorted(total)
    reads, pairs = panel_read_stats(names)

    print(f"GEN-STUB-NAMES: 扫描 {nfiles} 个测试文件；被打桩的入口名字 {len(names)} 个")
    print(f"GEN-STUB-NAMES: 读取处计法 = ast.walk 全树 ast.Name(Load)，含嵌套函数/推导式/lambda")
    print(f"GEN-STUB-NAMES: panel.py 内读取处合计 {sum(reads.values())} 处；(名字, 所在函数) 去重 {pairs} 对")
    for n in names:
        files = per_name_files[n]
        print(f"  {n:<28} 打桩 {total[n]:>2} 次 / {len(files):>2} 文件；panel.py 读取 {reads.get(n, 0):>2} 处")

    if "--write" in sys.argv:
        OUT.write_text(
            json.dumps(
                {
                    "_comment": "被测试打桩的 app/panel/panel.py 入口名字；由 scripts/gen_stub_names.py --write 生成，勿手改",
                    "_method": "AST: setattr(<panel>, 'X', …) / monkeypatch.setattr(<panel>, 'X', …) / <panel>.X = …；读取处 = ast.walk 全树 ast.Name(Load)；所在函数 = 最近包裹 FunctionDef",
                    "names": names,
                    "read_sites_total": sum(reads.values()),
                    "read_pairs": pairs,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"GEN-STUB-NAMES: 已写入 {OUT.relative_to(ROOT)}")
        return 0

    # 比对模式
    if not OUT.is_file():
        print(f"GEN-STUB-NAMES: FAIL 基线文件缺失 {OUT.relative_to(ROOT)}（先运行 --write）")
        return 1
    saved = json.loads(OUT.read_text(encoding="utf-8"))
    if saved.get("names") != names:
        print("GEN-STUB-NAMES: FAIL 名单与基线不一致")
        print(f"  仅在基线: {sorted(set(saved.get('names', [])) - set(names))}")
        print(f"  仅在当前: {sorted(set(names) - set(saved.get('names', [])))}")
        return 1
    print(f"GEN-STUB-NAMES: PASS 名单与 {OUT.relative_to(ROOT)} 一致（{len(names)} 个）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

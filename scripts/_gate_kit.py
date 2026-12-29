#!/usr/bin/env python3
"""门禁公共骨架（阶段 0 · 切片 0.3 去路径化）。本文件不是门禁，不被 CI 直接调用。

设计（技术方案 §4.2）：
  - findings(root) 只接收仓库根，范围整树 app/**/*.py（按需加 cmd/**、模板、静态资产）；
  - 函数体一律按 ast.FunctionDef 在全树按名收集，禁止 text.split("def X")；
  - 谓词 =「全树所有同名函数中至少一个的函数体满足」，候选 文件:行 作为锚点打进 PASS 行；
  - 顺序类断言在同一函数体内按 AST 行号比较；
  - 真实扫描器自测：复制真实树到临时目录，在任意路径注入违规，再调用同一个 findings(tmp)。

所有正则/关键字常量留在各门禁脚本内（本文件不放宽任何口径）。
"""
from __future__ import annotations

import ast
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

PY_SUFFIXES = (".py",)
SKIP_DIRS = {"__pycache__", ".git", "node_modules"}


# ---------- 树扫描 ----------

def iter_py(root: Path, *subdirs: str) -> list[Path]:
    """按稳定顺序返回 root/<sub>/**/*.py；subdirs 为空时取 root/app。忽略 __pycache__。"""
    bases = [root / s for s in subdirs] or [root / "app"]
    out: list[Path] = []
    for base in bases:
        if not base.exists():
            continue
        for py in sorted(base.rglob("*.py")):
            if any(part in SKIP_DIRS for part in py.parts):
                continue
            out.append(py)
    return out


def iter_text_files(root: Path, *subdirs: str, suffixes: Iterable[str] = (".html", ".js", ".css", ".json", ".svg", ".txt")) -> list[Path]:
    bases = [root / s for s in subdirs]
    out: list[Path] = []
    for base in bases:
        if not base.exists():
            continue
        for f in sorted(base.rglob("*")):
            if f.is_file() and f.suffix in suffixes and not any(p in SKIP_DIRS for p in f.parts):
                out.append(f)
    return out


def read(py: Path) -> str:
    return py.read_text(encoding="utf-8", errors="replace")


def rel(root: Path, p: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return str(p)


# ---------- AST 缓存 ----------

class Tree:
    """一次解析、多处复用。按函数名取全部 FunctionDef（含嵌套、方法）。"""

    def __init__(self, root: Path, files: list[Path] | None = None):
        self.root = root
        self.files = files if files is not None else iter_py(root)
        self._cache: dict[Path, tuple[ast.Module, list[ast.FunctionDef]]] = {}

    def parsed(self, py: Path) -> tuple[ast.Module, list[ast.FunctionDef]]:
        if py not in self._cache:
            try:
                mod = ast.parse(read(py), filename=str(py))
            except SyntaxError:
                mod = ast.Module(body=[], type_ignores=[])
            fns = [n for n in ast.walk(mod) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            self._cache[py] = (mod, fns)
        return self._cache[py]

    def functions(self, name: str) -> list[tuple[Path, ast.FunctionDef]]:
        out: list[tuple[Path, ast.FunctionDef]] = []
        for py in self.files:
            for fn in self.parsed(py)[1]:
                if fn.name == name:
                    out.append((py, fn))
        return out

    def locate(self, py: Path, fn: ast.FunctionDef) -> str:
        return f"{rel(self.root, py)}:{fn.lineno}"


def locate_definition(root: Path, name: str, *subdirs: str) -> tuple[Path, ast.FunctionDef]:
    """AST 全树按函数名定位（阶段 3b-0 / B2）：返回首个 (文件, FunctionDef)，找不到 fail-loud。

    自测夹具不再钉 `app/panel/panel.py`；函数搬到 `panel_kit/**` 或 `engine/**` 后仍可定位。
    """
    cands = Tree(root, iter_py(root, *subdirs) if subdirs else None).functions(name)
    if not cands:
        raise AssertionError(f"全树找不到 {name} 定义，自测夹具失效")
    return cands[0]


def locate_assignment(root: Path, name: str, *subdirs: str) -> tuple[Path, ast.Assign]:
    """AST 全树按赋值目标名定位（B2）：用于 `BIND = ...` 一类模块级常量。"""
    files = iter_py(root, *subdirs) if subdirs else iter_py(root)
    for py in files:
        mod, _ = Tree(root, files).parsed(py)
        for node in ast.walk(mod):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                return py, node
    raise AssertionError(f"全树找不到 {name} 赋值，自测夹具失效")


def body_src(py: Path, fn: ast.AST) -> str:
    """函数体源码（ast.get_source_segment 在 3.8+ 可用；失败时回退到行切片）。"""
    text = read(py)
    seg = ast.get_source_segment(text, fn)
    if seg is not None:
        return seg
    lines = text.splitlines()
    return "\n".join(lines[fn.lineno - 1: fn.end_lineno])


def calls_in(fn: ast.AST, name: str) -> list[ast.Call]:
    """函数体内所有对 `name(` 的调用（Name 或 Attribute 形态，不含嵌套函数定义之外的部分以外）。"""
    out: list[ast.Call] = []
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            nm = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if nm == name:
                out.append(n)
    return out


def strings_in(fn: ast.AST) -> list[tuple[int, str]]:
    """函数体内全部字符串常量 (lineno, value)。"""
    return [(n.lineno, n.value) for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def name_loads(fn: ast.AST, name: str) -> list[ast.Name]:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)]


def attr_loads(fn: ast.AST, attr: str) -> list[ast.Attribute]:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Attribute) and n.attr == attr and isinstance(n.ctx, ast.Load)]


def if_bodies_with(fn: ast.AST, test_sub: str) -> list[list[ast.stmt]]:
    """所有 test 源码含 test_sub 的 If 节点的 body 列表（G15「同一 If body 内」口径）。"""
    text = ast.unparse(fn)
    out: list[list[ast.stmt]] = []
    for n in ast.walk(fn):
        if isinstance(n, ast.If):
            try:
                t = ast.unparse(n.test)
            except Exception:
                continue
            if test_sub in t:
                out.append(n.body)
    del text
    return out


def body_has(py: Path, fn: ast.AST, needle: str) -> bool:
    return needle in body_src(py, fn)


# ---------- 谓词与锚点 ----------

@dataclass
class Requirement:
    """一条「必须出现」类断言：在全树所有同名函数中至少一个的函数体满足 pred。"""
    label: str                 # 断言名，进 PASS 行
    func: str                  # 函数名（AST 定位）
    pred: Callable[[Path, ast.FunctionDef], bool]
    fail_msg: str

    def check(self, tree: Tree) -> tuple[list[str], list[str]]:
        """返回 (findings, anchors)。"""
        cands = tree.functions(self.func)
        anchors = [tree.locate(py, fn) for py, fn in cands if self.pred(py, fn)]
        if anchors:
            return [], [f"{self.func}={a}" for a in anchors]
        if not cands:
            return [f"缺 {self.func} 定义（{self.fail_msg}）"], []
        return [f"{self.fail_msg}（候选 {', '.join(tree.locate(py, fn) for py, fn in cands)}）"], []


# ---------- 自测 ----------

def copy_tree_for_selftest(root: Path, tmp: Path, keep: tuple[str, ...] = ("app", "cmd", "LICENSE", "NOTICE", "README.md", "packaging")) -> None:
    for k in keep:
        src = root / k
        if not src.exists():
            continue
        dst = tmp / k
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy(src, dst)


def run_selftest(label: str, root: Path, findings: Callable[[Path], list[str]], positives: list[tuple[str, Callable[[Path], None]]], expect_ok: bool = True) -> int:
    """真实扫描器自测：
    1) 正对照：复制真实树到临时目录 → findings(tmp) 应为空（expect_ok）；
    2) 每个负对照：在任意路径注入违规 → findings(tmp) 必须非空。
    positives 项 = (说明, 注入函数 inject(tmp_root))。
    """
    ok = True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_tree_for_selftest(root, tmp)
        good = findings(tmp)
        if expect_ok and good:
            print(f"{label}: SELF-TEST FAIL（正对照：未改动树检出 {len(good)} 条：{good[0]}）")
            ok = False
        elif not expect_ok and not good:
            print(f"{label}: SELF-TEST FAIL（正对照期望有检出却为空）")
            ok = False
        else:
            print(f"{label}: SELF-TEST PASS（正对照 0 条）")
        for i, (why, inject) in enumerate(positives, 1):
            with tempfile.TemporaryDirectory() as td2:
                tmp2 = Path(td2)
                copy_tree_for_selftest(root, tmp2)
                inject(tmp2)
                hits = findings(tmp2)
                if not hits:
                    print(f"{label}: SELF-TEST FAIL（负对照 {i}：{why} 未被检出）")
                    ok = False
                else:
                    print(f"{label}: SELF-TEST PASS（负对照 {i}：{why} → 检出 {len(hits)} 条，如 {hits[0]}）")
    return 0 if ok else 1


def emit(label: str, findings_list: list[str], anchors: list[str], pass_msg: str, fail_msg: str, require_anchor: bool = True) -> int:
    """统一输出：FINDING 行、PASS 行带 anchors；require_anchor 时 0 锚点判 FAIL。"""
    for f in findings_list:
        print(f"{label}: FINDING {f}", file=sys.stderr)
    if findings_list:
        print(f"{label}: FAIL（{len(findings_list)} 条，{fail_msg}）")
        return 1
    if require_anchor and not anchors:
        print(f"{label}: FAIL（0 锚点：没有任何「必须出现」断言被真实树命中，门禁可能已失效）")
        return 1
    anc = (" anchors " + " ".join(anchors)) if anchors else ""
    print(f"{label}: PASS（{pass_msg}）{anc}")
    return 0

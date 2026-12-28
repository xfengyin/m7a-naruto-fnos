#!/usr/bin/env python3
"""G15 登录闸幂等断言门禁：弹层只开一次、码只提一次、常态只轮询 login_ok。

0.1.13 真机教训：登录闸每 2s 重复「找登录按钮→点击→弹层重开→重裁整块授权页」，
码每 2s 刷新无法扫码（同帧字节几乎不变、OCR 只剩授权文案 → 观感「网页展示错误」）。
0.1.14 起幂等：OAuth iframe 已开不重开不重点；extract_qr 只在首提或过期刷新时调用。
本门禁锁死该接线，防「出码后死循环」回归。

断言：
  1. app/** 全树存在 _dialog_open 定义；每个 ensure_login_dialog() 体内存在 test 源码为
     `self._dialog_open()` 的 If 节点且其 body 含 `return True`（已开短路，不重开不重点）；
  2. app/** 全树存在 test 为 `not self._qr_saved` 的 If 语句（首存守卫），且同一 If 语句
     （含 elif 链）源码含 QR_REFRESH_SECONDS（过期刷新守卫在同一分支链上）。

阶段 0 · 0.3 去路径化：按 ast.FunctionDef / ast.If 在 app/**/*.py 全树定位（原钉 start_cloud.py /
executor.py + text.split("def X") + "\\n\\n" 切段禁用）。原第 2 条靠「首提分支后无空行」侥幸命中
elif 分支，现显式按「同一 If 语句（含 orelse）」表达，基线结论不变。

对偶（--self-test）：复制真实树，分别注入 ①ensure_login_dialog 去掉已开短路 ②executor 首提守卫的
分支链去掉 QR_REFRESH_SECONDS → 必检出。
用法：python3 scripts/check_login_gate_idempotent.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Requirement, Tree, emit, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "LOGIN-GATE-IDEMPOTENT"
DIALOG_TEST = "self._dialog_open()"


def _is_delegation(fn: ast.FunctionDef) -> bool:
    """纯委托壳：除 docstring 外只有一条 `return X.<同名>(...)`。"""
    body = [b for b in fn.body
            if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return False
    call = body[0].value
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr == fn.name
            and isinstance(call.func.value, ast.Name))


def _locate(root: Path, name: str, pred) -> tuple[Path, ast.FunctionDef]:
    """全树按名定位「谓词成立」的函数定义（阶段 0 · 0.3 去路径化）。"""
    for py in sorted((root / "app").rglob("*.py")):
        mod = ast.parse(py.read_text(encoding="utf-8"))
        for n in ast.walk(mod):
            if isinstance(n, ast.FunctionDef) and n.name == name and pred(py, n):
                return py, n
    raise AssertionError(f"全树找不到满足谓词的 {name}，自测夹具失效")


def _locate_if(root: Path, test_src: str, needle: str) -> tuple[Path, str, ast.If]:
    """全树定位 test 源码等于 test_src、且自身源码含 needle 的 If 节点。"""
    for py in sorted((root / "app").rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, ast.If) and ast.unparse(n.test) == test_src:
                seg = ast.get_source_segment(text, n) or ""
                if needle in seg:
                    return py, text, n
    raise AssertionError(f"全树找不到含 {needle} 的 If({test_src})，自测夹具失效")


def _ensure_ok(py: Path, fn: ast.FunctionDef) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.If) and ast.unparse(n.test) == DIALOG_TEST:
            if any(isinstance(s, ast.Return) and isinstance(s.value, ast.Constant) and s.value.value is True for s in n.body):
                return True
    return False


def _guard_ok(root: Path) -> tuple[bool, list[str]]:
    """全树存在 test == not self._qr_saved 的 If，且同一 If 语句源码含 QR_REFRESH_SECONDS。"""
    tree = Tree(root)
    anchors: list[str] = []
    ok = False
    for py in tree.files:
        mod, _ = tree.parsed(py)
        for n in ast.walk(mod):
            if isinstance(n, ast.If) and ast.unparse(n.test) == "not self._qr_saved":
                loc = f"{py.relative_to(root).as_posix()}:{n.lineno}"
                anchors.append(loc)
                if "QR_REFRESH_SECONDS" in ast.unparse(n):
                    ok = True
    return ok, anchors


def findings(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = qr_guard_findings(root)
    if not tree.functions("_dialog_open"):
        out.append("缺 _dialog_open（已开判定）")
    cands = tree.functions("ensure_login_dialog")
    if not cands:
        out.append("缺 ensure_login_dialog 定义")
    # 阶段 2a：start_cloud.py 的同名定义是纯委托壳（保 parity 方法面），只作为壳存在；
    # 真正的实现必须至少有一个且带已开短路——删实现/改名/改语义/新增坏副本都仍变红。
    impls = [(py, f) for py, f in cands if not _is_delegation(f)]
    if not impls:
        out.append("缺 ensure_login_dialog 实现（全为委托壳）")
    for py, f in impls:
        if not _ensure_ok(py, f):
            out.append(f"{tree.locate(py, f)}: ensure_login_dialog 未在已开时短路返回（不重开不重点）")
    return out


def qr_guard_findings(root: Path) -> list[str]:
    ok, anchors = _guard_ok(root)
    if not anchors:
        return ["executor 缺 _qr_saved 首存守卫（每轮重裁风险）"]
    if not ok:
        return ["extract_qr 刷新未受过期守卫（可能每轮重裁）"]
    return []


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for py, f in tree.functions("ensure_login_dialog"):
        if _ensure_ok(py, f):
            out.append(f"ensure_login_dialog={tree.locate(py, f)}")
    for py, f in tree.functions("_dialog_open"):
        out.append(f"_dialog_open={tree.locate(py, f)}")
    _, g = _guard_ok(root)
    out += [f"qr_guard={a}" for a in g]
    return out


def _inject_no_shortcircuit(tmp: Path) -> None:
    # 把实现体内 `if self._dialog_open():` 行的 test 改成无关名字（保持语法正确），
    # _ensure_ok 找不到 test==self._dialog_open() 的 If → 必红
    sc, fn = _locate(tmp, "ensure_login_dialog", _ensure_ok)
    lines = sc.read_text(encoding="utf-8").splitlines(keepends=True)
    n_hit = 0
    for i in range(fn.lineno - 1, fn.end_lineno):
        if lines[i].strip() == "if self._dialog_open():":
            lines[i] = lines[i].replace("self._dialog_open()", "self._never_open()")
            n_hit += 1
    assert n_hit >= 1, "真实树 ensure_login_dialog 不含预期已开短路，自测夹具失效"
    sc.write_text("".join(lines), encoding="utf-8")


def _inject_no_refresh_guard(tmp: Path) -> None:
    ex, src, node = _locate_if(tmp, "not self._qr_saved", "QR_REFRESH_SECONDS")
    seg = ast.get_source_segment(src, node)
    i = src.index(seg)
    ex.write_text(src[:i] + seg.replace("QR_REFRESH_SECONDS", "9999") + src[i + len(seg):],
                  encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [
            ("ensure_login_dialog 去掉已开短路", _inject_no_shortcircuit),
            ("executor 首提守卫链去掉 QR_REFRESH_SECONDS", _inject_no_refresh_guard),
        ])
    return emit(LABEL, findings(ROOT), anchors(ROOT), "弹层已开不重开、首存后只轮询 login_ok、过期才重提",
                "登录闸幂等接线被破坏")


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""G13 出码/无头拉起健壮性断言门禁（0.1.11 断点家族对偶）。

0.1.10 真机两断点：①出码未产图（QR iframe 提取未命中/截图落空）；②无头拉起早退
（缺 --no-sandbox 等必需参数 + runner 输出未 flush + 重试清理误杀 executor profile）。
本门禁锁死修法接线，防同类回归。

断言：
  1. 全树 browser_args() 函数体内含 --no-sandbox 与 --force-device-scale-factor=1；
  2. app/** 全树（.py）含 QR iframe host 四候选（graph.qq.com / xui.ptlogin2.qq.com /
     ssl.ptlogin2.qq.com / qr.qq.com）；
  3. 全树每个 save_qr() 函数体都含 private（不落 LOGS——G3 同源；新增落 LOGS 的副本即违规）；
  4. 全树每个 start_task() 体内 Popen 的参数列表含 -u（stdout 行缓冲，task.log 实时可见）；
  5. 全树 cleanup_browser() 函数体含 private（覆盖 DATA/private/profiles/*）。

阶段 0 · 0.3 去路径化：按 ast.FunctionDef 在 app/**/*.py 全树按名定位（原钉 start_cloud.py / panel.py
+ text.split("def X") 禁用）。第 4 条原实现只查「panel.py 整文件含 "-u"」，现按其文档语义收紧到
start_task 体内 Popen 参数（口径收紧非放宽；基线仍 PASS）。

对偶（--self-test）：复制真实树，分别注入 ①browser_args 去 --no-sandbox ②save_qr 不写 private
③start_task 的 Popen 去 -u ④cleanup_browser 不覆盖 private → 必检出。
用法：python3 scripts/check_qr_robustness.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import (Requirement, Tree, body_has, body_src, emit, iter_py, locate_definition,
                       read, run_selftest, strings_in)  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "QR-ROBUSTNESS"
QR_HOSTS = ("graph.qq.com", "xui.ptlogin2.qq.com", "ssl.ptlogin2.qq.com", "qr.qq.com")


def _browser_args_ok(py: Path, fn: ast.FunctionDef) -> bool:
    s = ast.get_source_segment(read(py), fn) or ""
    return "--no-sandbox" in s and "--force-device-scale-factor=1" in s


def _save_qr_ok(py: Path, fn: ast.FunctionDef) -> bool:
    return body_has(py, fn, "private")


def _popen_has_u(fn: ast.FunctionDef) -> bool:
    """函数体内任一 Popen( 调用，其参数（位置参数/列表/星号展开）源码含 "-u" 或 '-u'。"""
    for c in ast.walk(fn):
        if isinstance(c, ast.Call):
            f = c.func
            nm = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if nm != "Popen":
                continue
            for a in list(c.args) + [kw.value for kw in c.keywords]:
                seg = ast.unparse(a)
                if '"-u"' in seg or "'-u'" in seg:
                    return True
    return False


def _cleanup_ok(py: Path, fn: ast.FunctionDef) -> bool:
    return body_has(py, fn, "private")


def findings(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for name, pred, msg in (
        ("browser_args", _browser_args_ok, "start_cloud 缺 --no-sandbox / --force-device-scale-factor=1"),
        ("cleanup_browser", _cleanup_ok, "cleanup_browser 未覆盖 DATA/private/profiles/*（重试干扰源）"),
    ):
        f, _ = Requirement(name, name, pred, msg).check(tree)
        out += f
    # 3) save_qr：每个同名函数都必须写 private（新增一个落 LOGS 的副本即违规，G3 同源）
    cands_qr = tree.functions("save_qr")
    if not cands_qr:
        out.append("缺 save_qr 定义（出码落点）")
    for py, fn in cands_qr:
        if not _save_qr_ok(py, fn):
            out.append(f"{tree.locate(py, fn)}: save_qr 未写 private/（可能落 LOGS，G3 红线）")
    # 2) QR host 四候选：全树 .py 含
    joined = "\n".join(read(p) for p in iter_py(root, "app"))
    missing = [h for h in QR_HOSTS if h not in joined]
    if missing:
        out.append(f"QR iframe host 候选缺：{missing}")
    # 4) start_task 体内 Popen 含 -u
    cands = tree.functions("start_task")
    if not cands:
        out.append("缺 start_task 定义")
    for py, fn in cands:
        if not _popen_has_u(fn):
            out.append(f"{tree.locate(py, fn)}: start_task Popen 缺 -u（stdout 行缓冲，日志实时）")
    return out


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for name, pred in (("browser_args", _browser_args_ok), ("save_qr", _save_qr_ok), ("cleanup_browser", _cleanup_ok)):
        for py, fn in tree.functions(name):
            if pred(py, fn):
                out.append(f"{name}={tree.locate(py, fn)}")
    for py, fn in tree.functions("start_task"):
        if _popen_has_u(fn):
            out.append(f"start_task_Popen_u={tree.locate(py, fn)}")
    return out


def _inject_no_sandbox(tmp: Path) -> None:
    # 阶段 2b-2a：browser_args 已从 start_cloud.py 搬入 browser/page.py（LaunchGate），
    # 对偶夹具改为与 findings 同口径的全树 AST 定位，不再硬编码文件。
    hits = [(py, fn) for py, fn in Tree(tmp).functions("browser_args") if body_has(py, fn, "--no-sandbox")]
    assert hits, "真实树 browser_args 不含 --no-sandbox，自测夹具失效"
    for py, _fn in hits:
        src = py.read_text(encoding="utf-8")
        py.write_text(src.replace("--no-sandbox", "--sandbox-x"), encoding="utf-8")


def _inject_saveqr_logs(tmp: Path) -> None:
    f = tmp / "app" / "engine" / "qr_kit" / "x.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("def save_qr(png: bytes) -> None:\n    (LOGS / 'qrcode_login.png').write_bytes(png)\n", encoding="utf-8")


def _inject_popen_no_u(tmp: Path) -> None:
    panel, fn = locate_definition(tmp, "start_task", "app/panel", "app/engine")
    src = panel.read_text(encoding="utf-8")
    assert '"-u", ' in body_src(panel, fn), "真实树 start_task 不含 \"-u\"，自测夹具失效"
    panel.write_text(src.replace('"-u", ', ''), encoding="utf-8")


def _inject_cleanup_no_private(tmp: Path) -> None:
    panel, fn = locate_definition(tmp, "cleanup_browser", "app/panel", "app/engine")
    src = panel.read_text(encoding="utf-8")
    body = body_src(panel, fn)
    assert "private" in body, "真实树 cleanup_browser 不含 private，自测夹具失效"
    panel.write_text(src.replace(body, body.replace("private", "shared"), 1), encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [
            ("browser_args 去 --no-sandbox", _inject_no_sandbox),
            ("save_qr 改写 LOGS", _inject_saveqr_logs),
            ("start_task 的 Popen 去 -u", _inject_popen_no_u),
            ("cleanup_browser 不覆盖 private", _inject_cleanup_no_private),
        ])
    return emit(LABEL, findings(ROOT), anchors(ROOT), "no-sandbox/scale=1/QR host 全家/save_qr private/-u/cleanup 覆盖全在位",
                "出码/无头拉起健壮性接线被破坏")


if __name__ == "__main__":
    sys.exit(main())

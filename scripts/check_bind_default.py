#!/usr/bin/env python3
"""G7 BIND 对偶门禁：面板必须默认绑 0.0.0.0（port 形态入口直连 LAN IP）。

0.1.0 事故：cmd/main allow_lan 默认被改 false → NARUTO_BIND=127.0.0.1，
port 形态门户直连 192.168.31.101:18765 → 拒绝连接。本门禁锁死默认行为。

断言（照三月七壳双处一致）：
  1. cmd/main（shell，文本检查）：network.json 的 allow_lan 读取默认 True；true→NARUTO_BIND=0.0.0.0、
     false→127.0.0.1（显式关 LAN 才回本机）；
  2. app/** 全树：allow_lan() 函数体内含 get("allow_lan", True)（默认 True）；
     存在 `BIND = ...` 赋值（ast.Assign 目标名），其值表达式含 0.0.0.0 分支且调用 allow_lan()。

阶段 0 · 0.3 去路径化：panel 部分改为 app/**/*.py 全树 AST 定位（原钉 panel.py + 行前缀匹配禁用）。
cmd/main 是 shell 文件，保留逐行文本检查（不是 Python，没有 AST）。

对偶（--self-test）：复制真实树，分别注入 ①cmd/main 默认改 False ②app 内 allow_lan 默认改 False
③app 内 BIND 去掉 0.0.0.0 分支 → 必检出。
用法：python3 scripts/check_bind_default.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Tree, body_has, emit, locate_assignment, locate_definition, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "BIND-DEFAULT"
CMD_MAIN = "cmd/main"
GET_DEFAULT_TRUE = 'get("allow_lan", True)'


def _bind_assign_ok(n: ast.Assign) -> bool:
    if not any(isinstance(t, ast.Name) and t.id == "BIND" for t in n.targets):
        return False
    val = ast.unparse(n.value)
    return "0.0.0.0" in val and "allow_lan()" in val


def _allow_lan_ok(py: Path, fn: ast.FunctionDef) -> bool:
    return body_has(py, fn, GET_DEFAULT_TRUE)


def findings(root: Path) -> list[str]:
    out: list[str] = []
    # 1) cmd/main（shell，保留文本检查）
    cmd_path = root / CMD_MAIN
    cmd = cmd_path.read_text(encoding="utf-8", errors="replace") if cmd_path.exists() else ""
    if not cmd_path.exists():
        out.append("cmd/main 缺失")
    if GET_DEFAULT_TRUE not in cmd:
        out.append("cmd/main: network.json allow_lan 默认不是 True")
    if "NARUTO_BIND=0.0.0.0" not in cmd:
        out.append("cmd/main: 缺少 allow→NARUTO_BIND=0.0.0.0 分支")
    if "NARUTO_BIND=127.0.0.1" not in cmd:
        out.append("cmd/main: 缺少 !allow→NARUTO_BIND=127.0.0.1 分支")
    # 2) app/** 全树 AST
    tree = Tree(root)
    cands = tree.functions("allow_lan")
    if not cands:
        out.append("app/** 缺 allow_lan 定义")
    for py, fn in cands:
        if not _allow_lan_ok(py, fn):
            out.append(f"{tree.locate(py, fn)}: allow_lan() 默认不是 True")
    bind_ok = False
    bind_cands: list[str] = []
    for py in tree.files:
        mod, _ = tree.parsed(py)
        for n in ast.walk(mod):
            if isinstance(n, ast.Assign) and _bind_assign_ok(n):
                bind_ok = True
                bind_cands.append(f"{rel(root, py)}:{n.lineno}")
            elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BIND" for t in n.targets):
                bind_cands.append(f"{rel(root, py)}:{n.lineno}(值不含 0.0.0.0/allow_lan())")
    if not bind_ok:
        out.append(f"app/** BIND 缺 0.0.0.0(allow_lan) 默认分支（候选：{', '.join(bind_cands) or '无'}）")
    return out


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for py, fn in tree.functions("allow_lan"):
        if _allow_lan_ok(py, fn):
            out.append(f"allow_lan={tree.locate(py, fn)}")
    for py in tree.files:
        mod, _ = tree.parsed(py)
        for n in walk_assigns(mod):
            if _bind_assign_ok(n):
                out.append(f"BIND={rel(root, py)}:{n.lineno}")
    return out


def walk_assigns(mod: ast.AST):
    return [n for n in ast.walk(mod) if isinstance(n, ast.Assign)]


def _inject_cmd_false(tmp: Path) -> None:
    f = tmp / CMD_MAIN
    src = f.read_text(encoding="utf-8")
    assert GET_DEFAULT_TRUE in src, "真实树 cmd/main 不含预期默认值，自测夹具失效"
    f.write_text(src.replace(GET_DEFAULT_TRUE, 'get("allow_lan", False)'), encoding="utf-8")


def _inject_lan_false(tmp: Path) -> None:
    panel, _fn = locate_definition(tmp, "allow_lan", "app/panel", "app/engine")
    src = panel.read_text(encoding="utf-8")
    assert GET_DEFAULT_TRUE in src, "真实树 allow_lan 所在文件不含预期默认值，自测夹具失效"
    f = tmp / "app" / "panel" / "panel_kit" / "net.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "def allow_lan():\n"
        '    return bool({}.get("allow_lan", False))\n'
        "BIND = '127.0.0.1'\n", encoding="utf-8")
    panel.write_text(src.replace(GET_DEFAULT_TRUE, 'get("allow_lan", False)'), encoding="utf-8")


def _inject_bind_nolan(tmp: Path) -> None:
    panel, _node = locate_assignment(tmp, "BIND", "app/panel", "app/engine")
    src = panel.read_text(encoding="utf-8")
    old = '("0.0.0.0" if allow_lan() else "127.0.0.1")'
    assert old in src, "真实树 BIND 所在文件不含预期表达式，自测夹具失效"
    panel.write_text(src.replace(old, "'127.0.0.1'"), encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [
            ("cmd/main 默认改 False", _inject_cmd_false),
            ("app 内 allow_lan 默认改 False", _inject_lan_false),
            ("app 内 BIND 去掉 0.0.0.0 分支", _inject_bind_nolan),
        ])
    return emit(LABEL, findings(ROOT), anchors(ROOT), "cmd/main 与 app/** 默认均绑 0.0.0.0，allow_lan 可显式关回本机",
                "默认绑定被改")


if __name__ == "__main__":
    sys.exit(main())

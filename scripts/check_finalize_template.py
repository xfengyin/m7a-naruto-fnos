#!/usr/bin/env python3
"""G10 收尾模板断言门禁：火影配置模板进仓、finalize 不依赖上游 src 模板。

0.1.3 真机事故：step_finalize 找 $DATA/src/assets/config/config.example.yaml（上游星铁
模板），上游源码不下载 → 收尾失败。本门禁锁死：模板在仓内、finalize 走仓内模板、
模板确实是火影的（三任务顺序 + 无星铁键）。

断言：
  1. app/config/config.example.yaml 存在；
  2. app/** 全树：存在 APP_DEST 赋值（ast.Assign 目标名），且存在引用 "config" / "config.example.yaml"
     的代码行（仓内模板）；全树无 src/assets/config 上游模板路径字面量；
  3. 模板含 tasks.order: [mail, chest, sign]，且无 hkrpg/mihoyo/星铁/星穹 键词。

阶段 0 · 0.3 去路径化：第 2 条从钉 panel.py 改为 app/**/*.py 全树（原钉 panel.py 禁用）。
字面量常量一字不改（基线全树 0 命中，范围扩展不改变结论）。

对偶（--self-test）：复制真实树，分别注入 ①删模板 ②app 内残留上游路径 ③模板含星铁键 → 必检出。
用法：python3 scripts/check_finalize_template.py [--self-test]
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Tree, emit, iter_py, read, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "FINALIZE-TEMPLATE"
TEMPLATE_REL = "app/config/config.example.yaml"
UPSTREAM_PATHS = ("src/assets/config", "SRC/assets/config", "$DATA/src/assets/config")
FORBIDDEN_KEYS = ("hkrpg", "mihoyo", "星铁", "星穹铁道", "sr.mihoyo")
ORDER = "order: [mail, chest, sign]"
TEMPLATE_REF = '"config" / "config.example.yaml"'


def findings(root: Path) -> list[str]:
    out: list[str] = []
    tpl_path = root / TEMPLATE_REL
    if not tpl_path.exists():
        return ["app/config/config.example.yaml 缺失（模板未进仓）"]
    tpl = read(tpl_path)
    if ORDER not in tpl:
        out.append("模板缺 tasks.order: [mail, chest, sign]")
    for kw in FORBIDDEN_KEYS:
        if kw in tpl:
            out.append(f"模板含星铁项「{kw}」")
    # 2) 全树
    tree = Tree(root)
    has_app_dest = False
    has_tpl_ref = False
    anchors_: list[str] = []
    for py in tree.files:
        text = read(py)
        for i, line in enumerate(text.splitlines(), 1):
            if TEMPLATE_REF in line:
                has_tpl_ref = True
                anchors_.append(f"template_ref={rel(root, py)}:{i}")
            for u in UPSTREAM_PATHS:
                if u in line:
                    out.append(f"{rel(root, py)}:{i}: 残留上游模板路径「{u}」")
        mod, _ = tree.parsed(py)
        for n in ast.walk(mod):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "APP_DEST" for t in n.targets):
                has_app_dest = True
    if not has_app_dest:
        out.append("app/** 缺 APP_DEST 赋值（finalize 无仓内根）")
    if not has_tpl_ref:
        out.append("app/** finalize 未引用仓内模板 APP_DEST/config/config.example.yaml")
    return out


def anchors(root: Path) -> list[str]:
    tree = Tree(root)
    out: list[str] = []
    for py in tree.files:
        for i, line in enumerate(read(py).splitlines(), 1):
            if TEMPLATE_REF in line:
                out.append(f"template_ref={rel(root, py)}:{i}")
        mod, _ = tree.parsed(py)
        for n in ast.walk(mod):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "APP_DEST" for t in n.targets):
                out.append(f"APP_DEST={rel(root, py)}:{n.lineno}")
    return out


def _inject_no_template(tmp: Path) -> None:
    (tmp / TEMPLATE_REL).unlink()


def _inject_upstream(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "finalize.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('example = DATA / "src/assets/config/config.example.yaml"  # 上游路径\n', encoding="utf-8")


def _inject_sr_key(tmp: Path) -> None:
    (tmp / TEMPLATE_REL).write_text("tasks:\n  order: [mail, chest, sign]\nhkrpg: true\n", encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [
            ("删模板", _inject_no_template),
            ("app 内残留上游路径", _inject_upstream),
            ("模板含星铁键", _inject_sr_key),
        ])
    return emit(LABEL, findings(ROOT), anchors(ROOT), "模板进仓、finalize 走仓内模板、无星铁项",
                "收尾模板接线被破坏")


if __name__ == "__main__":
    sys.exit(main())

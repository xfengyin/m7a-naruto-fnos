#!/usr/bin/env python3
"""G8 安装源换源断言门禁：app/ 不得引用 moesnow/March7thAssistant（星铁仓）。

L1 批1 换源要求（Chief 派单）：安装资源链路不再指向 moesnow 星铁仓（源码下载已去），
引擎随包进仓。本门禁锁死「星铁仓引用归零」——包括下载 URL 与版本检查 URL
（github_update 曾残留 api.github.com/repos/moesnow/... 的比对源，导致「更新引擎」
按钮语义错位）。版权归属声明在 templates/README/docs，app/ 不需要 moesnow 引用。

豁免：某行带显式注释 `# allow: base-version-display` 时允许（明确决策为「基座版本号
展示」而非换源遗漏时，用豁免+注释显式登记，防止静默漂移）。

阶段 0 · 0.3 去路径化：扫描范围 app/**/*.py 整树（原只扫 panel.py，拆分后会漏）。
断言语义不变：仍是「逐行含 moesnow/March7thAssistant 且无豁免注释」。

对偶（--self-test）：复制真实树，在 app/panel/panel_kit/x.py 注入引用 → 必检出并 exit 1。
用法：python3 scripts/check_install_source.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Tree, emit, iter_py, read, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "INSTALL-SOURCE"
NEEDLE = "moesnow/March7thAssistant"
ALLOW_MARK = "# allow: base-version-display"


def findings(root: Path) -> list[str]:
    out: list[str] = []
    for py in iter_py(root, "app"):
        for i, line in enumerate(read(py).splitlines(), 1):
            if NEEDLE in line and ALLOW_MARK not in line:
                out.append(f"{rel(root, py)}:{i}: 残留 {NEEDLE}（星铁仓）引用")
    return out


def _inject(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "x.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('urls = ("https://api.github.com/repos/moesnow/March7thAssistant/releases/latest",)\n', encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [("app/panel/panel_kit/x.py 引用星铁仓", _inject)])
    # 「必须出现」类锚点：本门禁是纯禁止类，无必须出现项；豁免注释登记行作为锚点打印
    anchors = []
    for py in iter_py(ROOT, "app"):
        for i, line in enumerate(read(py).splitlines(), 1):
            if NEEDLE in line and ALLOW_MARK in line:
                anchors.append(f"exempt={rel(ROOT, py)}:{i}")
    return emit(LABEL, findings(ROOT), anchors, "app/** 无 moesnow/March7thAssistant 引用，换源归零",
                "安装/更新源未换净", require_anchor=False)


if __name__ == "__main__":
    sys.exit(main())

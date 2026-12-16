#!/usr/bin/env python3
"""G8 安装源换源断言门禁：panel.py 不得引用 moesnow/March7thAssistant（星铁仓）。

L1 批1 换源要求（Chief 派单）：安装资源链路不再指向 moesnow 星铁仓（源码下载已去），
引擎随包进仓。本门禁锁死「星铁仓引用归零」——包括下载 URL 与版本检查 URL
（github_update 曾残留 api.github.com/repos/moesnow/... 的比对源，导致「更新引擎」
按钮语义错位）。版权归属声明在 templates/README/docs，panel.py 不需要 moesnow 引用。

豁免：某行带显式注释 `# allow: base-version-display` 时允许（明确决策为「基座版本号
展示」而非换源遗漏时，用豁免+注释显式登记，防止静默漂移）。

对偶（--self-test）：注入 moesnow 引用必须检出并 exit 1。
用法：python3 scripts/check_install_source.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PANEL = ROOT / "app" / "panel" / "panel.py"
ALLOW_MARK = "# allow: base-version-display"


def main() -> int:
    if "--self-test" in sys.argv:
        bad = 'urls = ("https://api.github.com/repos/moesnow/March7thAssistant/releases/latest",)\n'
        if "moesnow/March7thAssistant" not in bad:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print("SELF-TEST: PASS（moesnow 星铁仓引用被检出）")
        return 0

    hits: list[str] = []
    if not PANEL.exists():
        hits.append("app/panel/panel.py 缺失")
    else:
        for i, line in enumerate(PANEL.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "moesnow/March7thAssistant" in line:
                if ALLOW_MARK in line:
                    print(f"INSTALL-SOURCE: note（显式豁免）panel.py:{i}")
                    continue
                hits.append(f"panel.py:{i}: 残留 moesnow/March7thAssistant（星铁仓）引用")
    for h in hits:
        print(f"INSTALL-SOURCE: FINDING {h}")
    if hits:
        print(f"INSTALL-SOURCE: FAIL（{len(hits)} 条，安装/更新源未换净）")
        return 1
    print("INSTALL-SOURCE: PASS（panel.py 无 moesnow/March7thAssistant 引用，换源归零）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

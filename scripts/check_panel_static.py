#!/usr/bin/env python3
"""G4 面板静态检查：模板存在、资产引用完整、无三月七/星铁残留词（版权链接除外）。

用法：python3 scripts/check_panel_static.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "app" / "panel" / "templates"
ASSETS = ROOT / "app" / "panel" / "assets"

# 三月七/星铁特有词（版权链接与基座文档链接除外）
RESIDUAL = ["三月七", "星穹铁道", "星铁", "开拓力", "每日实训", "历战余响", "拟造花萼",
            "花萼", "米游社", "清体力", "云·星穹", "mihoyo", "clgm", "hkrpg"]
# 引擎代码的星铁协议残留（比中文词更硬的 URL/选择器/键名标记）
ENGINE_RESIDUAL = ["sr.mihoyo.com", "#mihoyo-login-platform-iframe", "clgm_web_app_settings_hkrpg_cn",
    "googlechromelabs",
    "login-platform/mobile.html",
    "二维码图像",
    "?tk=",
                   "hkrpg", "sr.mihoyo", "mihoyo-login"]
# 允许出现的行（版权归属 / 基座链接）
ALLOWED = ["Nosafari", "moesnow", "March7thAssistant", "三月七基座文档", "基座", "m7a-naruto-fnos"]
ENGINE_ALLOWED = ["assert_no_bypass", "AutomationControlled", "stealth"]  # 黑名单/注释形态
# AGPL 源头资产标记（narutomobile 仅借流程思想；复制其资产/代码结构必红）。
# 概念讨论行（借鉴/思想/AGPL/参考仓）放行。
AGPL_RESIDUAL = ["SharedNode", "assets/tasks", "custom/reco", "pipeline.json", "MaaFw/pipeline", "recognition/roi"]
AGPL_ALLOWED = ["借鉴", "思想", "AGPL", "参考", "ref-narutomobile", "概念", "narutomobile"]


def main() -> int:
    fails: list[str] = []
    if not (TEMPLATES / "index.html").exists():
        fails.append("templates/index.html 缺失")
    if not (TEMPLATES / "login.html").exists():
        fails.append("templates/login.html 缺失")
    # 资产引用完整性：templates 里 assets/xxx 必须存在于 assets 目录
    for tpl in TEMPLATES.glob("*.html"):
        text = tpl.read_text(encoding="utf-8", errors="replace")
        for ref in sorted(set(re.findall(r'assets/[A-Za-z0-9_/.\-]+', text))):
            # 去掉可能的后缀引用（如 assets/poses/ 目录）
            target = ASSETS / ref.removeprefix("assets/")
            if not target.exists() and not (target.with_suffix("").exists()):
                # 目录形态允许（assets/poses/）
                if not (ASSETS / ref.removeprefix("assets/").rstrip("/")).is_dir():
                    fails.append(f"{tpl.name}: 引用资产不存在 {ref}")
        # 残留词
        for i, line in enumerate(text.splitlines(), 1):
            for word in RESIDUAL:
                if word in line and not any(a in line for a in ALLOWED):
                    fails.append(f"{tpl.name}:{i}: 残留词「{word}」")
    # schema.json 残留词（随包分发的面板模式文件；0.1.4 起重建为火影 schema 后纳入对偶）
    schema = ROOT / "app" / "panel" / "schema.json"
    if schema.is_file():
        for i, line in enumerate(schema.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for word in RESIDUAL:
                if word in line and not any(a in line for a in ALLOWED):
                    fails.append(f"{schema.name}:{i}: 残留词「{word}」")
    # 引擎代码协议残留（app/engine/*.py）
    for py in (ROOT / "app" / "engine").glob("*.py"):
        for i, line in enumerate(py.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for word in ENGINE_RESIDUAL:
                if word in line and not any(a in line for a in ENGINE_ALLOWED + ALLOWED):
                    fails.append(f"{py.name}:{i}: 引擎残留「{word}」")
            for word in AGPL_RESIDUAL:
                if word in line and not any(a in line for a in AGPL_ALLOWED + ENGINE_ALLOWED):
                    fails.append(f"{py.name}:{i}: AGPL 源头资产标记「{word}」")
    for f in fails:
        print(f"PANEL-STATIC: FINDING {f}")
    if fails:
        print(f"PANEL-STATIC: FAIL（{len(fails)} 条）")
        return 1
    print("PANEL-STATIC: PASS（模板/资产/残留词检查通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

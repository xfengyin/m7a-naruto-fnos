#!/usr/bin/env python3
"""G4 面板静态检查：模板存在、资产引用完整、无三月七/星铁残留词、AGPL-3.0 许可事实与署名要求。

0.1.19：整仓许可 GPL-3.0 → AGPL-3.0（用户 2026-12-18 拍板，可正当复用
duorua/narutomobile 代码/UI 资产，带署名）。AGPL 相关检查从「禁止残留词」反转为
「允许并要求署名」：
  1. 根 LICENSE 必须是 AGPL-3.0 官方全文（GNU AFFERO GPL v3 / 19 November 2007，换回 GPL 必红）；
  2. NOTICE 必须存在且含三方来源（moesnow/March7thAssistant、Nosafari、duorua/narutomobile）
     与 GPLv3 §13 组合作品说明（删任一来源/换回 GPL 必红）；
  3. README.md 必须声明 AGPL-3.0、含 §13 说明与 narutomobile 署名（去掉署名必红）；
  4. 面板模板/schema.json 引用 narutomobile/duorua 时必须带 AGPL-3.0 署名；
  5. 引擎代码出现 narutomobile 资产结构标记（非「借鉴/思想/参考/概念」讨论行）时，
     所在文件必须带 AGPL-3.0 署名。

对偶（--self-test）：换回 GPL 许可 / 删 NOTICE 来源 / README 去署名 / 模板引用去署名
→ 必检出并 exit 1；未改动树必须 PASS。

用法：python3 scripts/check_panel_static.py [--self-test]
"""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "app" / "panel" / "templates"
ASSETS = ROOT / "app" / "panel" / "assets"

# 三月七/星铁特有词（版权链接与基座文档链接除外）——0.1.19 不动
RESIDUAL = ["三月七", "星穹铁道", "星铁", "开拓力", "每日实训", "历战余响", "拟造花萼",
            "花萼", "米游社", "清体力", "云·星穹", "mihoyo", "clgm", "hkrpg"]
# 引擎代码的星铁协议残留（比中文词更硬的 URL/选择器/键名标记）——0.1.19 不动
ENGINE_RESIDUAL = ["sr.mihoyo.com", "#mihoyo-login-platform-iframe", "clgm_web_app_settings_hkrpg_cn",
    "googlechromelabs",
    "login-platform/mobile.html",
    "二维码图像",
    "?tk=",
                   "hkrpg", "sr.mihoyo", "mihoyo-login"]
# 允许出现的行（版权归属 / 基座链接）
ALLOWED = ["Nosafari", "moesnow", "March7thAssistant", "三月七基座文档", "基座", "m7a-naruto-fnos"]
ENGINE_ALLOWED = ["assert_no_bypass", "AutomationControlled", "stealth"]  # 黑名单/注释形态
# AGPL-3.0 转许可后：允许引用/复用 narutomobile，但引用必须带署名（对偶：去掉署名必红）。
AGPL_ATTR = ["AGPL-3.0", "AGPLv3"]
AGPL_SOURCE = ["narutomobile", "duorua"]
# narutomobile 资产结构标记（复制其代码/资产结构时必出现）；概念讨论行（借鉴/思想/参考/概念）放行
AGPL_ASSET = ["SharedNode", "assets/tasks", "custom/reco", "pipeline.json", "MaaFw/pipeline", "recognition/roi"]
AGPL_CONCEPT = ["借鉴", "思想", "参考", "概念", "ref-narutomobile", "AGPL"]


def _findings(root: Path) -> list[str]:
    fails: list[str] = []
    templ = root / "app" / "panel" / "templates"
    assets = root / "app" / "panel" / "assets"

    # —— 许可事实（0.1.19）——
    lic = root / "LICENSE"
    lic_text = lic.read_text(encoding="utf-8", errors="replace") if lic.exists() else ""
    if not lic_text.startswith("GNU AFFERO GENERAL PUBLIC LICENSE") or \
            "Version 3, 19 November 2007" not in lic_text:
        fails.append("LICENSE 非 AGPL-3.0 官方全文（须 GNU AFFERO GPL v3 / 19 November 2007）")
    notice = root / "NOTICE"
    n_text = notice.read_text(encoding="utf-8", errors="replace") if notice.exists() else ""
    if not n_text:
        fails.append("NOTICE 缺失（须含三方来源与 GPLv3 §13 说明）")
    else:
        for src in ("moesnow/March7thAssistant", "Nosafari", "duorua/narutomobile"):
            if src not in n_text:
                fails.append(f"NOTICE 缺来源署名「{src}」")
        if not any(a in n_text for a in AGPL_ATTR):
            fails.append("NOTICE 未声明 AGPL-3.0")
        if "§13" not in n_text:
            fails.append("NOTICE 缺 GPLv3 §13 组合作品说明")
    build = root / "packaging" / "build-fpk.sh"
    if build.exists() and '"$PROJ/app/NOTICE"' not in build.read_text(encoding="utf-8", errors="replace"):
        fails.append("build-fpk.sh 未把 NOTICE 装入 app 载荷（包内 app.tgz 须含 NOTICE）")
    readme = root / "README.md"
    r_text = readme.read_text(encoding="utf-8", errors="replace") if readme.exists() else ""
    if not any(a in r_text for a in AGPL_ATTR):
        fails.append("README 未声明 AGPL-3.0")
    if "§13" not in r_text:
        fails.append("README 缺 GPLv3 §13 组合作品说明")
    if not any(s in r_text for s in AGPL_SOURCE):
        fails.append("README 未署参考来源 duorua/narutomobile")

    # —— 模板/资产（原有检查不动）+ 0.1.19 署名要求 ——
    if not (templ / "index.html").exists():
        fails.append("templates/index.html 缺失")
    if not (templ / "login.html").exists():
        fails.append("templates/login.html 缺失")
    scan_files: list[Path] = []
    if templ.is_dir():
        scan_files = list(templ.glob("*.html"))
    schema = root / "app" / "panel" / "schema.json"
    if schema.is_file():
        scan_files.append(schema)
    for f in scan_files:
        text = f.read_text(encoding="utf-8", errors="replace")
        # 资产引用完整性：templates 里 assets/xxx 必须存在于 assets 目录
        for ref in sorted(set(re.findall(r'assets/[A-Za-z0-9_/.\-]+', text))):
            target = assets / ref.removeprefix("assets/")
            if not target.exists() and not (target.with_suffix("").exists()):
                if not (assets / ref.removeprefix("assets/").rstrip("/")).is_dir():
                    fails.append(f"{f.name}: 引用资产不存在 {ref}")
        for i, line in enumerate(text.splitlines(), 1):
            for word in RESIDUAL:
                if word in line and not any(a in line for a in ALLOWED):
                    fails.append(f"{f.name}:{i}: 残留词「{word}」")
            # 0.1.19：引用 narutomobile/duorua 必须带 AGPL-3.0 署名（同文件行级）
            if any(s in line for s in AGPL_SOURCE):
                if not any(a in line for a in AGPL_ATTR + ["AGPL"]):
                    fails.append(f"{f.name}:{i}: 引用 narutomobile/duorua 未带 AGPL-3.0 署名")

    # —— 引擎代码（原有检查不动）+ 0.1.19 资产标记署名要求 ——
    for py in (root / "app" / "engine").glob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            for word in ENGINE_RESIDUAL:
                if word in line and not any(a in line for a in ENGINE_ALLOWED + ALLOWED):
                    fails.append(f"{py.name}:{i}: 引擎残留「{word}」")
            if any(w in line for w in AGPL_ASSET) and not any(c in line for c in AGPL_CONCEPT):
                if not any(a in text for a in AGPL_ATTR):
                    fails.append(f"{py.name}:{i}: 引擎含 narutomobile 资产标记但文件未带 AGPL-3.0 署名")
    return fails


def _copy_for_selftest(tmp: Path) -> None:
    (tmp / "app" / "panel").mkdir(parents=True, exist_ok=True)
    (tmp / "app" / "engine").mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "LICENSE", tmp / "LICENSE")
    shutil.copy(ROOT / "NOTICE", tmp / "NOTICE")
    shutil.copy(ROOT / "README.md", tmp / "README.md")
    shutil.copytree(ROOT / "app" / "panel" / "templates", tmp / "app" / "panel" / "templates")
    if (ROOT / "app" / "panel" / "assets").is_dir():
        shutil.copytree(ROOT / "app" / "panel" / "assets", tmp / "app" / "panel" / "assets")
    if (ROOT / "app" / "panel" / "schema.json").is_file():
        shutil.copy(ROOT / "app" / "panel" / "schema.json", tmp / "app" / "panel" / "schema.json")
    for py in (ROOT / "app" / "engine").glob("*.py"):
        shutil.copy(py, tmp / "app" / "engine" / py.name)


def main() -> int:
    if "--self-test" in sys.argv:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _copy_for_selftest(tmp)
            good = _findings(tmp)
            if good:
                print(f"SELF-TEST: FAIL（未改动树检出 {len(good)} 条：{good[0]}）")
                return 1
            # 负对照 1：LICENSE 换回 GPL-3.0 → 必红
            with tempfile.TemporaryDirectory() as td2:
                tmp2 = Path(td2)
                _copy_for_selftest(tmp2)
                (tmp2 / "LICENSE").write_text(
                    "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n", encoding="utf-8")
                if not any("LICENSE 非 AGPL-3.0" in f for f in _findings(tmp2)):
                    print("SELF-TEST: FAIL（LICENSE 换回 GPL 未被检出）")
                    return 1
            # 负对照 2：NOTICE 去掉 duorua/narutomobile 署名（含 URL 行）→ 必红
            with tempfile.TemporaryDirectory() as td3:
                tmp3 = Path(td3)
                _copy_for_selftest(tmp3)
                n = (tmp3 / "NOTICE").read_text(encoding="utf-8")
                (tmp3 / "NOTICE").write_text(n.replace("duorua", "maax"), encoding="utf-8")
                if not any("NOTICE 缺来源署名" in f for f in _findings(tmp3)):
                    print("SELF-TEST: FAIL（NOTICE 去署名未被检出）")
                    return 1
            # 负对照 3：README 去掉 AGPL-3.0/§13/narutomobile → 必红
            with tempfile.TemporaryDirectory() as td4:
                tmp4 = Path(td4)
                _copy_for_selftest(tmp4)
                r = (tmp4 / "README.md").read_text(encoding="utf-8")
                r = r.replace("AGPL-3.0", "GPL-3.0").replace("§13", "§x").replace("narutomobile", "mfa-x")
                (tmp4 / "README.md").write_text(r, encoding="utf-8")
                if not any(f.startswith("README ") for f in _findings(tmp4)):
                    print("SELF-TEST: FAIL（README 去署名未被检出）")
                    return 1
            # 负对照 4：模板出现 narutomobile 引用但不带 AGPL-3.0 署名 → 必红
            # （合成行；对偶正例=同行带「（AGPL-3.0）」则放行，由未改动树 PASS 覆盖）
            with tempfile.TemporaryDirectory() as td5:
                tmp5 = Path(td5)
                _copy_for_selftest(tmp5)
                bad_line = '<div class="ref">参考 narutomobile 布局与 MaaFw/pipeline 组织</div>\n'
                with (tmp5 / "app" / "panel" / "templates" / "login.html").open("a", encoding="utf-8") as fh:
                    fh.write(bad_line)
                if not any("未带 AGPL-3.0 署名" in x for x in _findings(tmp5)):
                    print("SELF-TEST: FAIL（模板无署名引用未被检出）")
                    return 1
            # 负对照 5：build-fpk.sh 去掉 NOTICE → 必红（包内缺 NOTICE）
            with tempfile.TemporaryDirectory() as td6:
                tmp6 = Path(td6)
                _copy_for_selftest(tmp6)
                bf = tmp6 / "packaging" / "build-fpk.sh"
                bf.parent.mkdir(parents=True, exist_ok=True)
                bt = (ROOT / "packaging" / "build-fpk.sh").read_text(encoding="utf-8")
                (bf).write_text(bt.replace('"$PROJ/app/NOTICE"', '"$PROJ/app/README.md"'), encoding="utf-8")
                if not any("build-fpk.sh 未把 NOTICE" in x for x in _findings(tmp6)):
                    print("SELF-TEST: FAIL（build-fpk.sh 去 NOTICE 未被检出）")
                    return 1
        print("SELF-TEST: PASS（未改动树 PASS + 5 组负对照全部检出）")
        return 0

    fails = _findings(ROOT)
    for f in fails:
        print(f"PANEL-STATIC: FINDING {f}")
    if fails:
        print(f"PANEL-STATIC: FAIL（{len(fails)} 条）")
        return 1
    print("PANEL-STATIC: PASS（模板/资产/残留词/AGPL-3.0 许可与署名检查通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

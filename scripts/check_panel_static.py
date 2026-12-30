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

阶段 0 · 0.3 去路径化：①引擎残留词扫描从 engine/*.py 改为 engine/**/*.py 递归（原漏扫 task/、mfa/ 子包）；
②扫描集扩到 app/panel/static/** 与 app/panel/assets/** 的文本文件（基线 static/ 不存在、
assets/ 全为图片，扩展不改变结论）；③残留词/允许词常量一字不改。
自测改为真实树复制 + 任意路径注入（原 5 组负对照保留，新增 static/ 与 engine 子包各 1 组）。

阶段 4 · 4-1 加固（§5.58 第 4 条）——**实际不变量，逐条与实现对得上**：
  · **扫描范围**：`app/panel/templates/**/*.html`（**递归**，含 partials 等子目录）；
    `app/panel/static/**` 与 `app/panel/assets/**` 下后缀属于 TEXT_SUFFIXES 的文件
    （`.html/.js/.css/.json/.svg/.txt` + `.mjs/.mts/.jsx/.ts`）。
    **不扫**：`.py`（由 check_layering / check_size_budget 管）、图片与其他二进制。
  · **残留词判据**：`RESIDUAL` 中文/英文词命中且该行不含 `ALLOWED` 任一子串才报；
    引擎侧另有 `ENGINE_RESIDUAL`，允许行 `ENGINE_ALLOWED`；`AGPL_ASSET` 命中要求同文件带
    `AGPL_ATTR` 之一，`AGPL_ASSET_KNOWN_BASELINE` 里登记的基线命中只打 NOTE 不阻断。
  · **编码守卫（G-3）**：`ENCODING_SCOPES`（static/ + templates/）下后缀属于 ENCODING_SUFFIXES
    的文件，必须 UTF-8 且**无 BOM、无 CR/CRLF**。理由：阶段 4 起这些字节会被拼进 `GET /`
    响应体，CRLF 每行 +1 字节、BOM +3 字节，都会破坏「GET / 逐字节相同」而此前无人报警。
  · **资产引用完整性**：只判 **`templates/` 顶层**的 `.html`（实现是 `f.parent == templ`）——
    `templates/partials/**` 等子目录里的 `assets/...` 引用**不在检查范围**（O-3，§5.61 第 4 条：
    代码 `:139` 有注释、docstring 原先没有，正是 §5.56 要防的盲区）。阶段 4 不拆 HTML，
    故暂无实际风险；若将来拆 partials 并让其中引用资产，需先扩这条判据。
  · **不做的事**：本门禁**不**校验 JS/CSS 的行数预算与总字节（那是 check_frontend_budget.py 的
    职责），也不读 `static/` 之外的构建产物。

用法：python3 scripts/check_panel_static.py [--self-test]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import copy_tree_for_selftest, emit, iter_text_files, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "PANEL-STATIC"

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
# 0.3 去路径化扩到 engine/**/*.py 递归后暴露的基线既有命中（原 glob("*.py") 漏扫 mfa/ 子包）。
# 该行是 docstring 里对上游 SharedNode.json 的引用，文件本身无 AGPL 署名；按口径这是真实违规，
# 修法只能在 app/ 加署名（本 PR 不改 app/），故先按「文件:行」显式登记豁免，待 Chief 裁定后
# 要么在 app/ 补署名并删掉本行，要么保留。不是常量放宽：AGPL_ASSET/AGPL_CONCEPT 一字不改。
AGPL_ASSET_KNOWN_BASELINE = {"app/engine/mfa/actions.py:21"}

#: G-1：文本文件后缀白名单（原 _gate_kit 默认 .html/.js/.css/.json/.svg/.txt，此处补前端变体）
TEXT_SUFFIXES = (".html", ".js", ".css", ".json", ".svg", ".txt",
                 ".mjs", ".mts", ".jsx", ".ts")
#: G-3：编码守卫覆盖的集合 —— 阶段 4 之后这些文件会被服务端拼进 GET / 响应体，
#: 任何 CRLF/BOM 都会让响应字节变化（CRLF 每行 +1 字节、BOM +3 字节），必须门禁化。
ENCODING_SCOPES = ("app/panel/static", "app/panel/templates")
ENCODING_SUFFIXES = (".js", ".css", ".html", ".mjs", ".mts", ".jsx", ".ts")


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
    # 0.3：扫描集扩到 static/** 与 assets/** 的文本文件（资产引用完整性仍只对 templates/*.html 判定）
    # G-1（§5.58 第 4 条）：后缀白名单补 .mjs/.mts/.jsx/.ts —— 基线只认 .html/.js/.css/.json/.svg/.txt，
    # 写「清体力」的 .mjs 会被静默漏检。阶段 4 约定 JS 一律用 .js，但门禁不能押在约定上。
    scan_files: list[Path] = list(iter_text_files(
        root, "app/panel/static", "app/panel/assets",
        suffixes=TEXT_SUFFIXES))
    if templ.is_dir():
        # G-2（§5.58 第 4 条）：templates/ 递归（原 glob 只扫顶层，templates/partials/*.html 会漏检）
        scan_files = list(templ.rglob("*.html")) + scan_files
    schema = root / "app" / "panel" / "schema.json"
    if schema.is_file():
        scan_files.append(schema)
    for f in scan_files:
        text = f.read_text(encoding="utf-8", errors="replace")
        # 资产引用完整性：templates 里 assets/xxx 必须存在于 assets 目录
        if f.parent == templ:
            for ref in sorted(set(re.findall(r'assets/[A-Za-z0-9_/.\-]+', text))):
                target = assets / ref.removeprefix("assets/")
                if not target.exists() and not (target.with_suffix("").exists()):
                    if not (assets / ref.removeprefix("assets/").rstrip("/")).is_dir():
                        fails.append(f"{f.name}: 引用资产不存在 {ref}")
        for i, line in enumerate(text.splitlines(), 1):
            for word in RESIDUAL:
                if word in line and not any(a in line for a in ALLOWED):
                    fails.append(f"{rel(root, f)}:{i}: 残留词「{word}」")
            # 0.1.19：引用 narutomobile/duorua 必须带 AGPL-3.0 署名（同文件行级）
            if any(s in line for s in AGPL_SOURCE):
                if not any(a in line for a in AGPL_ATTR + ["AGPL"]):
                    fails.append(f"{rel(root, f)}:{i}: 引用 narutomobile/duorua 未带 AGPL-3.0 署名")

    # —— 引擎代码（原有检查不动）+ 0.1.19 资产标记署名要求 ——
    for py in sorted((root / "app" / "engine").rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        text = py.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            for word in ENGINE_RESIDUAL:
                if word in line and not any(a in line for a in ENGINE_ALLOWED + ALLOWED):
                    fails.append(f"{rel(root, py)}:{i}: 引擎残留「{word}」")
            if any(w in line for w in AGPL_ASSET) and not any(c in line for c in AGPL_CONCEPT):
                if not any(a in text for a in AGPL_ATTR):
                    if f"{rel(root, py)}:{i}" not in AGPL_ASSET_KNOWN_BASELINE:
                        fails.append(f"{rel(root, py)}:{i}: 引擎含 narutomobile 资产标记但文件未带 AGPL-3.0 署名")

    # —— G-3（§5.58 第 4 条）：编码守卫 ——
    # 阶段 4 之后 static/** 的 JS/CSS 会被服务端按字节拼进 GET / 响应体：
    # CRLF 会让每行多 1 字节、BOM 多 3 字节，二者都会破坏「GET / 逐字节相同」而此前无人报警。
    fails.extend(_encoding_findings(root))
    return fails


def _encoding_findings(root: Path) -> list[str]:
    """G-3：ENCODING_SCOPES 下的前端文本文件必须 UTF-8、无 BOM、无 CRLF。

    只按字节判定，不看内容语义：BOM = 开头 EF BB BF；CRLF/CR = 出现 b"\\r"。
    """
    fails: list[str] = []
    for scope in ENCODING_SCOPES:
        base = root / scope
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if not (f.is_file() and f.suffix in ENCODING_SUFFIXES):
                continue
            raw = f.read_bytes()
            name = rel(root, f)
            if raw.startswith(b"\xef\xbb\xbf"):
                fails.append(f"{name}: 含 UTF-8 BOM（会让响应体多 3 字节，破坏 GET / 逐字节相同）")
            if b"\r" in raw:
                fails.append(f"{name}: 含 CR/CRLF 换行（每行多 1 字节，破坏 GET / 逐字节相同）")
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                fails.append(f"{name}: 非 UTF-8 编码（{exc.reason}）")
    return fails


def _copy_for_selftest(tmp: Path) -> None:
    """复制真实树中本门禁读取的部件（app/、LICENSE、NOTICE、README.md、packaging/），保持相对布局。"""
    copy_tree_for_selftest(ROOT, tmp, keep=("app", "LICENSE", "NOTICE", "README.md", "packaging"))


def _inj_license_gpl(tmp: Path) -> None:
    (tmp / "LICENSE").write_text("GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n", encoding="utf-8")


def _inj_notice_no_duorua(tmp: Path) -> None:
    n = (tmp / "NOTICE").read_text(encoding="utf-8")
    (tmp / "NOTICE").write_text(n.replace("duorua", "maax"), encoding="utf-8")


def _inj_readme_no_attr(tmp: Path) -> None:
    r = (tmp / "README.md").read_text(encoding="utf-8")
    r = r.replace("AGPL-3.0", "GPL-3.0").replace("§13", "§x").replace("narutomobile", "mfa-x")
    (tmp / "README.md").write_text(r, encoding="utf-8")


def _inj_tpl_no_attr(tmp: Path) -> None:
    with (tmp / "app" / "panel" / "templates" / "login.html").open("a", encoding="utf-8") as fh:
        fh.write('<div class="ref">参考 narutomobile 布局与 MaaFw/pipeline 组织</div>\n')


def _inj_build_no_notice(tmp: Path) -> None:
    bf = tmp / "packaging" / "build-fpk.sh"
    bt = (ROOT / "packaging" / "build-fpk.sh").read_text(encoding="utf-8")
    bf.write_text(bt.replace('"$PROJ/app/NOTICE"', '"$PROJ/app/README.md"'), encoding="utf-8")


def _inj_static_residual(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "static" / "js" / "x.js"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("// TODO: 清体力 入口待接\n", encoding="utf-8")


def _inj_mjs_residual(tmp: Path) -> None:
    """G-1 负控：.mjs 后缀（原白名单外）写残留词必须检出。"""
    f = tmp / "app" / "panel" / "static" / "js" / "x.mjs"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("// TODO: 清体力 入口待接\n", encoding="utf-8")


def _inj_tpl_partials_residual(tmp: Path) -> None:
    """G-2 负控：templates 子目录（原 glob 只扫顶层）写残留词必须检出。"""
    f = tmp / "app" / "panel" / "templates" / "partials" / "x.html"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("<div>清体力</div>\n", encoding="utf-8")


def _inj_crlf(tmp: Path) -> None:
    """G-3 负控：前端文件用 CRLF 换行必须检出（会让 GET / 每行多 1 字节）。"""
    f = tmp / "app" / "panel" / "static" / "js" / "crlf.js"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"// ascii only\r\nvar a = 1;\r\n")


def _inj_bom(tmp: Path) -> None:
    """G-3 负控：前端文件带 UTF-8 BOM 必须检出（会让 GET / 多 3 字节）。"""
    f = tmp / "app" / "panel" / "static" / "css" / "bom.css"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"\xef\xbb\xbfbody { margin: 0; }\n")


def _inj_engine_sub_residual(tmp: Path) -> None:
    f = tmp / "app" / "engine" / "task" / "x.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("URL = 'https://sr.mihoyo.com/account'\n", encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, _findings, [
            ("LICENSE 换回 GPL-3.0", _inj_license_gpl),
            ("NOTICE 去掉 duorua 署名", _inj_notice_no_duorua),
            ("README 去署名", _inj_readme_no_attr),
            ("模板引用 narutomobile 无 AGPL 署名", _inj_tpl_no_attr),
            ("build-fpk.sh 去 NOTICE", _inj_build_no_notice),
            ("static/js/x.js 残留词", _inj_static_residual),
            ("engine/task/x.py 引擎残留", _inj_engine_sub_residual),
            # §5.58 第 4 条 G-1/G-2/G-3 三条新负控
            ("static/js/x.mjs 残留词（G-1 后缀白名单）", _inj_mjs_residual),
            ("templates/partials/x.html 残留词（G-2 递归）", _inj_tpl_partials_residual),
            ("static/js/crlf.js 含 CRLF（G-3 编码守卫）", _inj_crlf),
            ("static/css/bom.css 含 BOM（G-3 编码守卫）", _inj_bom),
        ])
    known = [f"baseline_exempt={k}" for k in sorted(AGPL_ASSET_KNOWN_BASELINE)]
    if known:
        print(f"{LABEL}: NOTE 基线既有命中已登记待裁定 {' '.join(known)}")
    return emit(LABEL, _findings(ROOT), [], "模板/资产/残留词/AGPL-3.0 许可与署名检查通过",
                "面板静态约束被破坏", require_anchor=False)


if __name__ == "__main__":
    sys.exit(main())

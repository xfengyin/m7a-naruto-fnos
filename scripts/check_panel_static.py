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
  · **P-8 裸引用守卫（§5.69 / F-1）**：判据「`panel_kit/**/*.py` 里 `ast.Name(Load)` 形式的
    名字 ∈ `panel.py` 模块级名字集合，且该文件**从未绑定**过它」→ 报。理由：F-1 的
    `accounts_state.py:158` 裸用 `ANSI_RE`（`panel.py:307`），拆模块后 `NameError` →
    `GET /api/logs` 有日志时必然 500。此前**两道门禁都漏**：P-2 只守「裸引用 26 个桩名」
    （`ANSI_RE` 不在桩里），P-6 只查 `host.X`（带前缀）。本判据补的正是这个盲区。
    实现用 AST 不看文本（天然避开字符串/注释/文档串）；`host.X` 是 `Attribute` 节点故不报；
    文件内任何位置被绑定过的同名一律跳过（宁可漏报不误报）。
    **M-1（§5.74）**：O-1 扩宽到 284 个名字后，注解不求值却含 `Name(Load)` → 误报；
    对有 `from __future__ import annotations` 的文件跳过 `AnnAssign.annotation` 与函数
    参数/返回值注解子树（19/20 个 panel_kit 文件），无该 import 的文件注解在定义期求值，
    保留牙齿。
    负控三条：① 造一条裸引用 → 必红；② `host.<name>` 形式 → 不红；③ 本模块自定义同名常量 → 不红。
  · **不做的事**：本门禁**不**校验 JS/CSS 的行数预算与总字节（那是 check_frontend_budget.py 的
    职责），也不读 `static/` 之外的构建产物。

用法：python3 scripts/check_panel_static.py [--self-test]
"""
from __future__ import annotations

import re
import sys
import ast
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


# ---------------------------------------------------------------- P-8（§5.69 / F-1 盲区）
_PANEL_PY = ROOT / "app" / "panel" / "panel.py"
_PANEL_MODULE_LEVEL: set[str] | None = None


def _panel_module_level_names() -> set[str]:
    """`panel.py` 模块级**所有绑定名**：Assign / AnnAssign / def / class **/ import**。

    O-1（§5.71 第 3 条 / F-1 同族）：早先只收 `Assign` 目标与 def/class 名 → 只有 68 个，
    **漏掉 `panel.py` 通过 import 绑定的 216 个名字**（`render_template`、`Handler`、`TASKS`、
    `Path`、`ET` …）。这些名字在 `panel_kit` 里裸引用同样会 `NameError`（F-1 同族），
    但旧判据对它们一律 PASS —— 覆盖率只有 24%。补齐后 68 → 284。

    扩宽**零误报**的依据：`panel_kit` 每个模块都自己 `import` 所需的标准库/兄弟名字，
    `_bound_names` 会把这些记为本模块绑定，因此「本模块 import 后使用」不会误报
    （见 --self-test 的 P-8 不红对照③）。
    """
    global _PANEL_MODULE_LEVEL
    if _PANEL_MODULE_LEVEL is None:
        tree = ast.parse(_PANEL_PY.read_text(encoding="utf-8"), filename=str(_PANEL_PY))
        names: set[str] = set()
        for n in tree.body:
            if isinstance(n, ast.Assign):
                for target in n.targets:
                    for leaf in ast.walk(target):
                        if isinstance(leaf, ast.Name):
                            names.add(leaf.id)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                names.add(n.target.id)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for alias in n.names:
                    names.add((alias.asname or alias.name).split(".")[0])
        _PANEL_MODULE_LEVEL = names
    return _PANEL_MODULE_LEVEL


def _bound_names(tree: ast.AST) -> set[str]:
    """文件内**所有被绑定**的名字（赋值/参数/import/for/with/except/推导式/def/class）。"""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            args = getattr(node, "args", None)
            if args is not None:
                for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
                    bound.add(a.arg)
                if args.vararg:
                    bound.add(args.vararg.arg)
                if args.kwarg:
                    bound.add(args.kwarg.arg)
        elif isinstance(node, ast.alias):
            bound.add((node.asname or node.name).split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
    return bound


def _p8_panel_bare_refs(root: Path) -> list[str]:
    """P-8（§5.69 / F-1 盲区）：`panel_kit` 里**裸引用** `panel.py` 模块级名字 → `NameError`。

    为什么需要：F-1 的 `accounts_state.py:158` 用裸名 `ANSI_RE`（定义在 `panel.py:307`），
    拆模块后该模块命名空间没有它 → `NameError` → `clean_lines()` 抛错 → `GET /api/logs` 500。
    当时**两道门禁都漏**：P-2 只守「裸引用 26 个桩名」（`ANSI_RE` 不在桩里）；P-6 只查
    `host.X`（带前缀）。「裸引用不是桩名的 panel.py 名字」此前完全无人守 —— 本判据补这个盲区。

    实现口径（AST，不看文本，天然避开字符串/注释/文档串）：
    - 名字集合 = `panel.py` 模块级 Assign 目标 + def/class 名；
    - 只判 `ast.Name(ctx=Load)`：`host.X` 是 `Attribute` 节点，不在判据内（所以 `host.ANSI_RE` 不报）；
    - 文件内**任何位置被绑定过**的同名（参数/局部赋值/import/for 目标…）一律跳过 ——
      宁可漏报也不误报：P-8 防的是「忘记 host.」，不是「局部同名」。
    """
    if not _PANEL_PY.is_file():
        return []
    panel_names = _panel_module_level_names()
    fails: list[str] = []
    panel_kit = root / "app" / "panel" / "panel_kit"
    if not panel_kit.is_dir():
        return []
    for f in sorted(panel_kit.rglob("*.py")):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="replace"), filename=str(f))
        except SyntaxError:
            continue
        bound = _bound_names(tree)
        skip = _annotation_nodes(tree, f.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Load):
                continue
            if id(node) in skip:
                continue
            if node.id in panel_names and node.id not in bound:
                fails.append(
                    "%s:%d: 裸引用 panel.py 模块级名字 %r（P-8 盲区，F-1 风险：应改 host.%s）"
                    % (rel(root, f), node.lineno, node.id, node.id)
                )
    return fails


def _annotation_nodes(tree: ast.AST, src: str) -> set[int]:
    """M-1（§5.74）：`from __future__ import annotations` 时**注解不求值**，不会 NameError。

    AST 对注解节点仍给 `Name(Load)`，只查 `Name(Load)` 分不出「注解」与「真引用」——
    O-1 扩宽到 284 个名字后，注入 `__probe_ann: render_template = None` 会被误报。
    这里把 `AnnAssign.annotation` / 函数参数注解 / `returns` 的**整棵子树**记入跳过集合。

    只在文件确有 `from __future__ import annotations` 时跳过（19/20 个 panel_kit 文件）：
    没有该 import 的模块注解在定义期求值，那里出现裸名**确实**会 NameError，保留判据的牙齿。
    """
    if not any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
               and any(a.name == "annotations" for a in n.names) for n in tree.body):
        return set()
    ids: set[int] = set()
    for node in ast.walk(tree):
        anns: list[ast.AST] = []
        if isinstance(node, ast.AnnAssign):
            anns.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            anns.extend(a.annotation for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
                        if a.annotation is not None)
            if args.vararg and args.vararg.annotation:
                anns.append(args.vararg.annotation)
            if args.kwarg and args.kwarg.annotation:
                anns.append(args.kwarg.annotation)
            if node.returns is not None:
                anns.append(node.returns)
        for ann in anns:
            for sub in ast.walk(ann):
                ids.add(id(sub))
    return ids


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
    # —— P-8（§5.69）：panel_kit 裸引用 panel.py 模块级名字 → NameError（F-1 盲区） ——
    fails.extend(_p8_panel_bare_refs(root))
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


def _inj_p8_annotation_only(tmp: Path) -> None:
    """M-1 负控：仅出现在注解里（`__probe_ann: render_template = None`）不得误报。"""
    f = tmp / "app" / "panel" / "panel_kit" / "services" / "accounts_state.py"
    f.write_text(
        f.read_text(encoding="utf-8")
        + "\n__probe_ann: render_template = None  # M-1 负控：注解不求值\n",
        encoding="utf-8",
    )


def _inj_p8_bare_imported(tmp: Path) -> None:
    """O-1 负控：裸引用 `panel.py` **通过 import 绑定**的名字（`render_template`）必须检出。

    旧判据只收 Assign/def/class（68 个），`render_template` 不在其中 → 注入后仍 PASS（漏检 24%）。
    """
    f = tmp / "app" / "panel" / "panel_kit" / "services" / "accounts_state.py"
    text = f.read_text(encoding="utf-8")
    text += "\n_P8_O1_PROBE = render_template  # O-1 负控：裸引用 import 绑定的名字\n"
    f.write_text(text, encoding="utf-8")


def _inj_p8_bare_ref(tmp: Path) -> None:
    """P-8 负控：在 panel_kit 里加一条对 `panel.py` 模块级名 `ANSI_RE` 的裸引用（F-1 复现）。"""
    f = tmp / "app" / "panel" / "panel_kit" / "services" / "accounts_state.py"
    text = f.read_text(encoding="utf-8")
    text += "\n_P8_PROBE = ANSI_RE  # P-8 负控：裸引用 panel.py 模块级名字（F-1 复现）\n"
    f.write_text(text, encoding="utf-8")


def _p8_non_fire_selftest() -> int:
    """P-8 的**两条不红对照**（§5.69 第 3 条 ②③）：正确写法不得误报。

    ① `host.ANSI_RE`（带前缀，走晚绑定）→ 必须 0 条；
    ② panel_kit 模块**自己定义**同名常量后用裸名 → 必须 0 条（局部/本模块绑定不算裸引用）。
    """
    import tempfile

    ok = True
    # ① host.X 形式不红
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_tree_for_selftest(ROOT, tmp)
        f = tmp / "app" / "panel" / "panel_kit" / "services" / "accounts_state.py"
        f.write_text(f.read_text(encoding="utf-8") + "\n_P8_HOST_PROBE = host.ANSI_RE\n", encoding="utf-8")
        hits = _p8_panel_bare_refs(tmp)
        good = not hits
        ok = ok and good
        print("PANEL-STATIC: SELF-TEST %s（P-8 不红对照①：host.ANSI_RE 形式 → %d 条%s）"
              % ("PASS" if good else "FAIL", len(hits), "" if good else "：" + hits[0]))
    # ② 本模块自己定义同名常量后裸用，不红
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_tree_for_selftest(ROOT, tmp)
        f = tmp / "app" / "panel" / "panel_kit" / "render.py"
        f.write_text(f.read_text(encoding="utf-8") + "\nMIRROR = 'self-defined'\n_P8_OWN_PROBE = MIRROR\n", encoding="utf-8")
        hits = _p8_panel_bare_refs(tmp)
        good = not hits
        ok = ok and good
        print("PANEL-STATIC: SELF-TEST %s（P-8 不红对照②：本模块自定义同名常量 → %d 条%s）"
              % ("PASS" if good else "FAIL", len(hits), "" if good else "：" + hits[0]))
    # ③ 本模块 import 后使用同名 → 不红（panel_kit 每文件都自己 import，扩宽不能误报）
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_tree_for_selftest(ROOT, tmp)
        f = tmp / "app" / "panel" / "panel_kit" / "render.py"
        text = f.read_text(encoding="utf-8")
        text += "\nfrom panel_kit.http import MAX_BODY\n_P8_IMPORT_PROBE = MAX_BODY\n"
        f.write_text(text, encoding="utf-8")
        hits = _p8_panel_bare_refs(tmp)
        good = not hits
        ok = ok and good
        print("PANEL-STATIC: SELF-TEST %s（P-8 不红对照③：本模块 import 后使用 → %d 条%s）"
              % ("PASS" if good else "FAIL", len(hits), "" if good else "：" + hits[0]))
    # 正向对照（Gitea 管家样本）：注解 hint: TASKS 不当运行期绑定，函数内真裸引用仍须检出
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_tree_for_selftest(ROOT, tmp)
        f = tmp / "app" / "panel" / "panel_kit" / "services" / "accounts_state.py"
        f.write_text(
            f.read_text(encoding="utf-8")
            + "\nhint: TASKS = None\ndef _p8_probe():\n    return TASKS  # 真裸引用\n",
            encoding="utf-8",
        )
        hits = _p8_panel_bare_refs(tmp)
        good = len(hits) == 1 and "'TASKS'" in hits[0]
        ok = ok and good
        print("PANEL-STATIC: SELF-TEST %s（P-8 正向对照：注解不绑名 + 真裸引用 TASKS → %d 条）"
              % ("PASS" if good else "FAIL", len(hits)))
    # ④ M-1（§5.74）：仅注解不求值（19/20 文件有 from __future__ import annotations）→ 不红
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        copy_tree_for_selftest(ROOT, tmp)
        _inj_p8_annotation_only(tmp)
        hits = _p8_panel_bare_refs(tmp)
        good = not hits
        ok = ok and good
        print("PANEL-STATIC: SELF-TEST %s（P-8 不红对照④：仅注解引用 → %d 条%s）"
              % ("PASS" if good else "FAIL", len(hits), "" if good else "：" + hits[0]))
    return 0 if ok else 1


def main() -> int:
    if "--self-test" in sys.argv:
        rc = run_selftest(LABEL, ROOT, _findings, [
            ("LICENSE 换回 GPL-3.0", _inj_license_gpl),
            ("NOTICE 去掉 duorua 署名", _inj_notice_no_duorua),
            ("README 去署名", _inj_readme_no_attr),
            ("模板引用 narutomobile 无 AGPL 署名", _inj_tpl_no_attr),
            ("build-fpk.sh 去 NOTICE", _inj_build_no_notice),
            ("static/js/x.js 残留词", _inj_static_residual),
            ("engine/task/x.py 引擎残留", _inj_engine_sub_residual),
            # §5.69 P-8：panel_kit 裸引用 panel.py 模块级名字（F-1 盲区，ANSI_RE 复现）
            ("panel_kit 裸引用 panel.py 名 ANSI_RE（P-8 盲区）", _inj_p8_bare_ref),
            # O-1（§5.71 第 3 条）：裸引用 panel.py 通过 import 绑定的名字（68→284 的覆盖面）
            ("panel_kit 裸引用 import 绑定的 render_template（O-1）", _inj_p8_bare_imported),
            # §5.58 第 4 条 G-1/G-2/G-3 三条新负控
            ("static/js/x.mjs 残留词（G-1 后缀白名单）", _inj_mjs_residual),
            ("templates/partials/x.html 残留词（G-2 递归）", _inj_tpl_partials_residual),
            ("static/js/crlf.js 含 CRLF（G-3 编码守卫）", _inj_crlf),
            ("static/css/bom.css 含 BOM（G-3 编码守卫）", _inj_bom),
        ])
        return max(rc, _p8_non_fire_selftest())
    known = [f"baseline_exempt={k}" for k in sorted(AGPL_ASSET_KNOWN_BASELINE)]
    if known:
        print(f"{LABEL}: NOTE 基线既有命中已登记待裁定 {' '.join(known)}")
    return emit(LABEL, _findings(ROOT), [], "模板/资产/残留词/AGPL-3.0 许可与署名检查通过",
                "面板静态约束被破坏", require_anchor=False)


if __name__ == "__main__":
    sys.exit(main())

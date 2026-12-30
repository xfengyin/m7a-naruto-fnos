"""阶段 4 · 4-4 收尾守卫：槽位填充不得吞掉片段内容（O-1）+ 骨架字节口径（§5.63 第 8 条）。

三条判据：

1. **O-1 病态**（§5.63 第 8 条②）：片段自身含**另一个**槽位字面量（例如 `panels.css` 里
   写了 `__PANEL_JS__`）时，旧实现是两次 `str.replace`（先 CSS 后 JS）—— 已插入的 CSS
   片段会被第二次 replace 当成骨架再替换一次，**片段内容被静默吞掉、JS 代码被注进 CSS 里**。
   这里用**合成骨架 + 合成片段**钉住正确行为：片段内容逐字节原样留下、JS 只在骨架的槽位处
   注入一次。判据全部用**字面量**（不取被测模块的常量），改实现常量不会连带改判据。
2. **真实片段零槽位字面量**：这是「槽位填充先于 kwargs 替换」那条顺序安全的前提
   （两个方向插入的内容都不再被对方扫描）。
3. **骨架字节口径**：判据是**骨架 ≤ 96,830 × 26.5% ≈ 25,700 B**，**不是行数**。
   「骨架 ~60 行」在字节等价下不可达（压行只能重排 HTML 空白 → 必改 `GET /` 字节）；
   实测 25,341 B / 305 行。别让后人按 60 行判。

守恒（`b"".join(css) == 原块` / `b"".join(js) == 原块`）不在这里重复：
`tests/test_frontend_inline_042.py`（CSS 12,714 / `f87e56c7…`）与
`tests/test_frontend_inline_043.py`（JS 58,800 / `004ef7a3…`）已用**字面量常量**离线钉住，
两文件可单独复跑。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 槽位字面量（钉在测试里，不取 render 模块常量 —— 取常量等于自证）
CSS_SLOT_LITERAL = "__PANEL_CSS__"
JS_SLOT_LITERAL = "__PANEL_JS__"

#: 骨架顺序期望值（与 042/043 同口径：写死元组，防 sorted()/glob()）
EXPECTED_CSS_FILES = ("base.css", "panels.css")
EXPECTED_JS_FILES = (
    "core.js", "tasks.js", "run.js", "live.js", "accounts.js", "settings.js", "nav.js",
)

#: 骨架字节上限 = 96,830 × 26.5% ≈ 25,700（实测 25,341 B；「~60 行」不可达）
SKELETON_MAX_BYTES = 25700

#: 整页 `GET /` 原字节（金样另有独立真值，这里只用于推算骨架）
PAGE_BYTES = 96830
#: 片段字节合计 = CSS 12,714 + JS 58,800（042/043 各自钉住）
FRAGMENT_BYTES = 71514


def test_slot_literal_inside_fragment_is_not_swallowed(tmp_path: Path, monkeypatch) -> None:
    """病态负控：CSS 片段里含 `__PANEL_JS__` ⇒ 片段逐字节保留、JS 只注入一次。"""
    panel = fk.load_panel(tmp_path / "d")

    css = {name: "/*css:%s*/" % name for name in EXPECTED_CSS_FILES}
    js = {name: "js('%s');" % name for name in EXPECTED_JS_FILES}
    # 病态注入：第 2 个 CSS 片段里塞 JS 槽位字面量
    css[EXPECTED_CSS_FILES[1]] = "X" + JS_SLOT_LITERAL + "Y"

    root = tmp_path / "panelroot"
    (root / "templates").mkdir(parents=True)
    (root / "static" / "css").mkdir(parents=True)
    (root / "static" / "js").mkdir(parents=True)
    skeleton = "<s>" + CSS_SLOT_LITERAL + "</s>\n<j>" + JS_SLOT_LITERAL + "</j>\n"
    (root / "templates" / "index.html").write_text(skeleton, encoding="utf-8")
    for name, text in css.items():
        (root / "static" / "css" / name).write_text(text, encoding="utf-8")
    for name, text in js.items():
        (root / "static" / "js" / name).write_text(text, encoding="utf-8")

    monkeypatch.setattr(panel, "PANEL_DIR", root)
    monkeypatch.setattr(panel, "TEMPLATES", root / "templates")

    html = panel.render_template("index.html", tasks="[]", fields="[]", teams="[]")

    css_join = "".join(css[name] for name in EXPECTED_CSS_FILES)
    js_join = "".join(js[name] for name in EXPECTED_JS_FILES)
    expected = "<s>" + css_join + "</s>\n<j>" + js_join + "</j>\n"

    assert JS_SLOT_LITERAL in html, (
        "CSS 片段里的 %r 字面量被吞掉了：片段内容被当成骨架二次替换（O-1 回归）"
        % JS_SLOT_LITERAL
    )
    assert html.count(js_join) == 1, (
        "JS 片段应只在骨架槽位处注入 1 次，实际 %d 次（>1 说明片段里的字面量也被替换）"
        % html.count(js_join)
    )
    assert html == expected, (
        "渲染结果不等于「骨架两个槽位各被对应片段替换一次」：\n  期望 %r\n  实际 %r"
        % (expected, html)
    )


def test_real_fragments_contain_no_slot_literal(tmp_path: Path) -> None:
    """真实片段里 0 处槽位字面量 —— 「槽位先于 kwargs 替换」这条顺序安全的前提。"""
    panel = fk.load_panel(tmp_path / "d")
    base = Path(panel.PANEL_DIR) / "static"
    for sub, names in (("css", EXPECTED_CSS_FILES), ("js", EXPECTED_JS_FILES)):
        for name in names:
            text = (base / sub / name).read_text(encoding="utf-8")
            for slot in (CSS_SLOT_LITERAL, JS_SLOT_LITERAL):
                assert slot not in text, (
                    "%s/%s 含槽位字面量 %r：槽位/kwargs 两个方向的替换会互相吞内容"
                    % (sub, name, slot)
                )


def test_skeleton_bytes_within_criterion(tmp_path: Path) -> None:
    """骨架字节 ≤ 25,700（= 96,830 × 26.5%）；判据是字节，不是行数。"""
    panel = fk.load_panel(tmp_path / "d")
    raw = (Path(panel.PANEL_DIR) / "templates" / "index.html").read_bytes()
    lines = raw.count(b"\n") + (0 if raw.endswith(b"\n") else 1)
    assert len(raw) <= SKELETON_MAX_BYTES, (
        "骨架 %d B / %d 行 超过上限 %d B（= 96,830 × 26.5%%）：内联内容应搬进 static/，"
        "不是压缩骨架行数（「~60 行」在字节等价下不可达）"
        % (len(raw), lines, SKELETON_MAX_BYTES)
    )
    slot_bytes = len(CSS_SLOT_LITERAL) + len(JS_SLOT_LITERAL)
    got_page = len(raw) - slot_bytes + FRAGMENT_BYTES
    assert got_page == PAGE_BYTES, (
        "骨架 %d B − 槽位 %d B + 片段 %d B = %d B，应为整页 %d B（差 %d B）"
        "—— 有片段没被内联或骨架被改"
        % (len(raw), slot_bytes, FRAGMENT_BYTES, got_page, PAGE_BYTES, PAGE_BYTES - got_page)
    )

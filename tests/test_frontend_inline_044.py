"""阶段 4 · 4-4 守卫：替换顺序（§5.64 M-1）+ 槽位单遍填充（O-1）+ 骨架字节口径。

五条判据：

1. **O-1 病态**（§5.63 第 8 条② / §5.64）：片段自身含**另一个槽位**字面量（`panels.css` 里写了
   `__PANEL_JS__`）时，旧实现两次 `str.replace` 会把已插入的片段当骨架再替换一次 → 片段内容被
   **静默吞掉**、JS 注进 CSS。这里钉住：片段逐字节保留、JS 只在骨架槽位注入一次。
2. **M-1 病态**（§5.64）：**kwargs 占位符只对骨架替换**。若把片段插入提到 kwargs 之前，kwargs 的
   `str.replace` 会扫到已插入的片段 —— 片段里恰好出现的 `__TASKS__` 会被换成任务 JSON
   （基线 `f70995e` 是保留的）。这里钉住：骨架里的 `__TASKS__` 被替换、片段里的不被替换。
3. **反向病态**：JS 片段里含 `__PANEL_CSS__` 同样要保留（单遍扫描双向对称，不是隐患）。
4. **真实片段零占位符**：9 个片段里两个槽位 + 三个 kwargs 占位符**各 0 处** —— 这是
   「顺序怎么排都安全」的前提，任何一处出现都要人先看一眼。
5. **骨架字节口径**（§5.63 第 8 条③）：骨架 ≤ 96,830 × 26.5% ≈ 25,700 B，**判据是字节不是行数**；
   「骨架 ~60 行」在字节等价下不可达（压行只能重排 HTML 空白 → 必改 `GET /` 字节）。

判据全部用**字面量**（不取被测模块的常量）：改实现常量不会连带改判据。
本文件**不打桩 `panel.PANEL_DIR` / `panel.TEMPLATES`**（§5.64 M-2）：那样会把入口全局的桩集合
从 26 撑到 28，撞 `tests/ci-stub-names.json` 的 0.6 冻结契约。改用 patch
`panel_kit.render._join_fragments` + 一个假 host 喂合成骨架，不碰入口命名空间。

守恒（`b"".join(css) == 原块` / `b"".join(js) == 原块`）不在这里重复：`042`（CSS 12,714 /
`f87e56c7…`）与 `043`（JS 58,800 / `004ef7a3…`）已用**字面量常量**离线钉住，两文件可单独复跑。
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 槽位字面量（钉在测试里，不取 render 模块常量 —— 取常量等于自证）
CSS_SLOT_LITERAL = "__PANEL_CSS__"
JS_SLOT_LITERAL = "__PANEL_JS__"

#: 三个 kwargs 占位符（`views/system.py:get_index` 实际传的三个名字）
KWARG_PLACEHOLDERS = ("__TASKS__", "__FIELDS__", "__TEAMS__")

#: 片段顺序期望值（与 042/043 同口径：写死元组，防 sorted()/glob()）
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


def _render_mod():
    """取 render 模块（panel_kit 已由 load_panel 注册）。"""
    import panel_kit.render as render_mod  # noqa: PLC0415
    return render_mod


def _render_synthetic(monkeypatch, tmp_path, css_text, js_text, skeleton, **kwargs):
    """用合成骨架 + 合成片段跑 render_template，**不碰入口命名空间的任何全局**。"""
    render_mod = _render_mod()
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "index.html").write_text(skeleton, encoding="utf-8")

    def _join(names, subdir):
        return css_text if subdir == "css" else js_text

    monkeypatch.setattr(render_mod, "_join_fragments", _join)
    monkeypatch.setattr(render_mod, "host", types.SimpleNamespace(TEMPLATES=tmp_path))
    return render_mod.render_template("index.html", **kwargs)


def test_slot_literal_inside_fragment_is_not_swallowed(tmp_path: Path, monkeypatch) -> None:
    """O-1 病态：CSS 片段里含 `__PANEL_JS__` ⇒ 片段逐字节保留、JS 只注入一次。"""
    fk.load_panel(tmp_path / "d")
    skeleton = "<s>" + CSS_SLOT_LITERAL + "</s>\n<j>" + JS_SLOT_LITERAL + "</j>\n"
    html = _render_synthetic(
        monkeypatch, tmp_path / "t1", "X" + JS_SLOT_LITERAL + "Y", "JS()", skeleton,
        tasks="[]", fields="[]", teams="[]",
    )
    expected = "<s>X" + JS_SLOT_LITERAL + "Y</s>\n<j>JS()</j>\n"
    assert JS_SLOT_LITERAL in html, (
        "CSS 片段里的 %r 字面量被吞掉了：片段内容被当成骨架二次替换（O-1 回归）"
        % JS_SLOT_LITERAL
    )
    assert html.count("JS()") == 1, "JS 片段应只注入 1 次，实际 %d 次" % html.count("JS()")
    assert html == expected, "渲染结果 %r ≠ 期望 %r" % (html, expected)


def test_css_slot_literal_inside_js_fragment_is_not_swallowed(
    tmp_path: Path, monkeypatch
) -> None:
    """O-1 反向病态：JS 片段里含 `__PANEL_CSS__` ⇒ 同样逐字节保留（单遍扫描双向对称）。"""
    fk.load_panel(tmp_path / "d")
    skeleton = "<s>" + CSS_SLOT_LITERAL + "</s>\n<j>" + JS_SLOT_LITERAL + "</j>\n"
    html = _render_synthetic(
        monkeypatch, tmp_path / "t3", "CSS()", "P" + CSS_SLOT_LITERAL + "Q", skeleton,
        tasks="[]", fields="[]", teams="[]",
    )
    expected = "<s>CSS()</s>\n<j>P" + CSS_SLOT_LITERAL + "Q</j>\n"
    assert CSS_SLOT_LITERAL in html, (
        "JS 片段里的 %r 字面量被吞掉了：单遍扫描退化成两次 replace（O-1 反向回归）"
        % CSS_SLOT_LITERAL
    )
    assert html.count("CSS()") == 1, "CSS 片段应只注入 1 次，实际 %d 次" % html.count("CSS()")
    assert html == expected, "渲染结果 %r ≠ 期望 %r" % (html, expected)


def test_kwargs_do_not_scan_inserted_fragments(tmp_path: Path, monkeypatch) -> None:
    """M-1 病态：片段里含 `__TASKS__`/`__FIELDS__`/`__TEAMS__` ⇒ kwargs 不得替换它们。"""
    fk.load_panel(tmp_path / "d")
    css_text = "A" + KWARG_PLACEHOLDERS[0] + "B" + KWARG_PLACEHOLDERS[1]
    js_text = "C" + KWARG_PLACEHOLDERS[2] + "D"
    skeleton = (
        "K:" + KWARG_PLACEHOLDERS[0] + "|S:" + CSS_SLOT_LITERAL + "|J:" + JS_SLOT_LITERAL + "|"
    )
    html = _render_synthetic(
        monkeypatch, tmp_path / "t2", css_text, js_text, skeleton,
        tasks="TASKJSON", fields="FIELDSJSON", teams="TEAMSJSON",
    )
    expected = "K:TASKJSON|S:" + css_text + "|J:" + js_text + "|"
    assert html == expected, (
        "kwargs 扫到了已插入的片段（§5.64 M-1 回归）：\n  期望 %r\n  实际 %r\n"
        "修法：kwargs 只作用于骨架，必须排在片段插入之前" % (expected, html)
    )
    # 每个占位符应恰好剩 1 处 = 片段里的那一份（骨架里的已被替换）；被误换会变 0
    for holder in KWARG_PLACEHOLDERS:
        assert html.count(holder) == 1, (
            "占位符 %r 在渲染结果里出现 %d 次（应恰 1 次 = 片段里那份；0 次说明被 kwargs 误换）"
            % (holder, html.count(holder))
        )


def test_real_fragments_contain_no_placeholder(tmp_path: Path) -> None:
    """真实 9 个片段里 0 处槽位/kwargs 占位符 —— 「顺序怎么排都安全」的前提。"""
    panel = fk.load_panel(tmp_path / "d")
    base = Path(panel.PANEL_DIR) / "static"
    markers = (CSS_SLOT_LITERAL, JS_SLOT_LITERAL) + KWARG_PLACEHOLDERS
    for sub, names in (("css", EXPECTED_CSS_FILES), ("js", EXPECTED_JS_FILES)):
        for name in names:
            text = (base / sub / name).read_text(encoding="utf-8")
            for marker in markers:
                assert marker not in text, (
                    "%s/%s 含占位符 %r：片段会被 kwargs/槽位替换误扫，先确认这是有意的"
                    % (sub, name, marker)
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

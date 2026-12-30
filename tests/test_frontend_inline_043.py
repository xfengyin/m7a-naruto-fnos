"""阶段 4 · 4-3 守卫：JS 七段内联的**字节守恒**、**顺序冻结**与 **nav-pure 完整性**。

定位层与判定层分工同 042：金样 `test_snapshot_get_root.py` 判「是否等价」（独立真值），
本文件判「**哪一片**切错 / 顺序是否被改」。

三个常量都取自 **base 提交 `8743494` 的 `templates/index.html`**（不是运行时计算）：
  · `JS_SHA256` = 该文件 `<script>` 与 `</script>` 之间那 58,800 字节的 sha256；
  · `JS_BYTES`  = 58,800；
  · `EXPECTED_JS_FILES` = 写死的 7 元组。

`nav-pure` 标记块落在 **`settings.js`（第 6 段）** —— 文件名只是标签、不代表归属
（§5.62 第 8 条）；所以下面按**渲染后的连续文本**搜索，且要求 BEGIN/END 各恰 1 次、顺序正确，
防止「顺序错时跨越匹配」这种假通过。
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

#: base 提交 8743494 的 index.html 里 <script>…</script> 之间 58,800 字节的 sha256
JS_SHA256 = "004ef7a3ea321eace17b8fa7a79ac656a6292a814f2120ede0f6d28b1dbda333"
JS_BYTES = 58800

#: 顺序必须写死的期望值（防有人把 JS_FILES 改成 sorted()/glob() 的产物）
EXPECTED_JS_FILES = ("core.js", "tasks.js", "run.js", "live.js", "accounts.js", "settings.js", "nav.js")

#: nav-pure 标记（与 tests/test_manual_nav_frontend_019.py 同一字面量）
NAV_BEGIN = "/* ===== nav-pure:begin ===== */"
NAV_END = "/* ===== nav-pure:end ===== */"


def _render_mod(panel):
    import panel_kit.render as render_mod  # noqa: PLC0415
    return render_mod


def test_js_fragment_order_is_frozen(tmp_path: Path) -> None:
    """JS_FILES 必须是写死的元组且等于期望值 —— 不得 sorted()/glob()（顺序=原文顺序）。"""
    panel = fk.load_panel(tmp_path / "d")
    render_mod = _render_mod(panel)
    assert tuple(render_mod.JS_FILES) == EXPECTED_JS_FILES, (
        "JS_FILES 顺序被改动：期望 %r，实际 %r（顺序必须写死，不得排序）"
        % (EXPECTED_JS_FILES, tuple(render_mod.JS_FILES))
    )


def test_js_fragments_concat_sha_is_pinned(tmp_path: Path) -> None:
    """按 JS_FILES 顺序拼接片段后的字节 sha256 必须等于钉住的常量，且总字节为 58,800。

    红时能直接说：片段拼接 sha ≠ 钉住值 —— 即切点/顺序/分隔符出了问题，
    而不必去猜金样的 96,830 字节是哪一段少了。
    """
    panel = fk.load_panel(tmp_path / "d")
    render_mod = _render_mod(panel)
    js_dir = Path(panel.PANEL_DIR) / "static" / "js"
    parts = [(js_dir / name).read_bytes() for name in render_mod.JS_FILES]
    joined = b"".join(parts)
    assert len(joined) == JS_BYTES, (
        "JS 片段拼接 %d 字节 ≠ 原块 %d 字节（切片不守恒）" % (len(joined), JS_BYTES)
    )
    got = hashlib.sha256(joined).hexdigest()
    assert got == JS_SHA256, (
        "JS 片段拼接 sha256 不等于钉住值：\n  期望 %s\n  实际 %s" % (JS_SHA256, got)
    )


def test_nav_pure_block_is_intact_and_unique(tmp_path: Path) -> None:
    """渲染后的 HTML 里 nav-pure 标记块必须完整、唯一、顺序正确（§5.62 第 8 条③）。

    跨文件拼接后是连续文本，所以按渲染结果搜索；同时断言 BEGIN/END 各恰 1 次 ——
    若段序错导致 BEGIN 与 END 跨越匹配，计数会异常或顺序错乱，这里能抓到。
    """
    panel = fk.load_panel(tmp_path / "d")
    html = panel.render_template("index.html", tasks="[]", fields="[]", teams="[]")
    assert html.count(NAV_BEGIN) == 1, "nav-pure:begin 应恰 1 次，实际 %d" % html.count(NAV_BEGIN)
    assert html.count(NAV_END) == 1, "nav-pure:end 应恰 1 次，实际 %d" % html.count(NAV_END)
    assert html.index(NAV_BEGIN) < html.index(NAV_END), "nav-pure:begin 必须在 end 之前"

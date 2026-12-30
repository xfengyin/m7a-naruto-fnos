"""阶段 4 · 4-2 守卫：静态片段内联的**字节守恒**与**顺序冻结**（§5.61 第 6 条）。

为什么需要这一条：`GET /` 的字节等价由 `tests/snapshots/test_snapshot_get_root.py` 的金样守着
（那是独立真值：阶段 0 捕获后冻结，不参与渲染）。但金样只回答「等价不等价」，红的时候说不清
**是哪一片切错了**。本文件补的是**定位层**：把「片段拼接后的字节 sha」用常量钉死，
一旦有人切错边界/改顺序/加分隔符，这里会先红并直接指出「拼接 sha 不等于钉住值」。

两个常量都取自 **base 提交 `8c0b64a` 的 `templates/index.html`**（不是运行时计算）：
  · `STYLE_SHA256` = 该文件 `<style>` 与 `</style>` 之间那 12,714 字节的 sha256；
  · `STYLE_BYTES`  = 12,714。
常量必须是**字面量**，不得改成「从当前文件算」——那等于把判据变成自证。
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

#: base 提交 8c0b64a 的 index.html 里 <style>…</style> 之间 12,714 字节的 sha256
STYLE_SHA256 = "f87e56c7e1574a4c0b859e597558d481b05fb26c0aa7f26f5c32f3dd127e0001"
STYLE_BYTES = 12714

#: 顺序必须写死的期望值（防有人把 CSS_FILES 改成 sorted()/glob() 的产物）
EXPECTED_CSS_FILES = ("base.css", "panels.css")


def _render_mod(panel):
    """取 render 模块（panel_kit 已由 load_panel 注册）。"""
    import panel_kit.render as render_mod  # noqa: PLC0415
    return render_mod


def test_css_fragment_order_is_frozen(tmp_path: Path) -> None:
    """CSS_FILES 必须是写死的元组且等于期望值 —— 不得 sorted()/glob()（顺序=原文顺序）。"""
    panel = fk.load_panel(tmp_path / "d")
    render_mod = _render_mod(panel)
    assert tuple(render_mod.CSS_FILES) == EXPECTED_CSS_FILES, (
        "CSS_FILES 顺序被改动：期望 %r，实际 %r（顺序必须写死，不得排序）"
        % (EXPECTED_CSS_FILES, tuple(render_mod.CSS_FILES))
    )


def test_css_fragments_concat_sha_is_pinned(tmp_path: Path) -> None:
    """按 CSS_FILES 顺序拼接片段后的字节 sha256 必须等于钉住的常量，且总字节为 12,714。

    这一条红时能直接说：片段拼接 sha ≠ 钉住值 —— 即切片边界/顺序/分隔符出了问题，
    而不必去猜金样的 96,830 字节是哪一段少了。
    """
    panel = fk.load_panel(tmp_path / "d")
    render_mod = _render_mod(panel)
    css_dir = Path(panel.PANEL_DIR) / "static" / "css"
    parts = [(css_dir / name).read_bytes() for name in render_mod.CSS_FILES]
    joined = b"".join(parts)
    assert len(joined) == STYLE_BYTES, (
        "CSS 片段拼接 %d 字节 ≠ 原块 %d 字节（切片不守恒）" % (len(joined), STYLE_BYTES)
    )
    got = hashlib.sha256(joined).hexdigest()
    assert got == STYLE_SHA256, (
        "CSS 片段拼接 sha256 不等于钉住值：\n  期望 %s\n  实际 %s" % (STYLE_SHA256, got)
    )


#: 槽位字面量**钉在测试里**（§5.62 M-1）：此前用 `render_mod.CSS_SLOT` 当判据，
#: 改 render.py 的常量会同时改掉判据 → 变异后测试仍全绿（自证）。改为字面量后，
#: 改常量 ⇒ 骨架里的字面量不会被替换 ⇒ 渲染结果仍含字面量 ⇒ 本用例必红。
CSS_SLOT_LITERAL = "__PANEL_CSS__"
JS_SLOT_LITERAL = "__PANEL_JS__"


def test_skeletons_have_exactly_one_slot_each(tmp_path: Path) -> None:
    """骨架里两个槽位各恰 1 次（用字面量判据，不依赖 render 模块常量）。"""
    panel = fk.load_panel(tmp_path / "d")
    skeleton = (Path(panel.PANEL_DIR) / "templates" / "index.html").read_text(encoding="utf-8")
    assert skeleton.count(CSS_SLOT_LITERAL) == 1, (
        "骨架里 %r 应恰 1 次，实际 %d 次" % (CSS_SLOT_LITERAL, skeleton.count(CSS_SLOT_LITERAL))
    )
    assert skeleton.count(JS_SLOT_LITERAL) == 1, (
        "骨架里 %r 应恰 1 次，实际 %d 次" % (JS_SLOT_LITERAL, skeleton.count(JS_SLOT_LITERAL))
    )


def test_slots_are_replaced_in_rendered_html(tmp_path: Path) -> None:
    """渲染后两个槽位都已被片段替换（字面量判据，改 render 常量即红）。"""
    panel = fk.load_panel(tmp_path / "d")
    html = panel.render_template("index.html", tasks="[]", fields="[]", teams="[]")
    assert CSS_SLOT_LITERAL not in html, "CSS 槽位未被替换（marker 仍残留）"
    assert JS_SLOT_LITERAL not in html, "JS 槽位未被替换（marker 仍残留）"

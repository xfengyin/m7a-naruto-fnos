#!/usr/bin/env python3
"""前端产物预算门禁（阶段 4 前置，§5.58 第 4/5 条）：static/** 的 JS/CSS 必须有硬约束。

为什么需要：`check_size_budget.py` 的 `iter_py_files` **只扫 `.py`**，所以 `app/panel/static/`
下的 JS/CSS 此前**没有任何行数门禁**。重构完成标准要求「单文件 ≤800 行」，若不门禁化，
阶段 4 拆出来的 JS 片段可以无限增长而无人发现。

判据（全部成立才 PASS）：
  1. `app/panel/static/**/*.{js,css}` 单文件 ≤ LIMIT_LINES(800) 行；
  2. 同一集合必须 UTF-8 且**无 BOM、无 CR/CRLF** —— 阶段 4 起这些文件会被服务端按字节拼进
     `GET /` 响应体，CRLF 每行 +1 字节、BOM +3 字节，都会破坏「GET / 逐字节相同」；
  3. 同一集合总字节 ≤ LIMIT_TOTAL_BYTES(75,000) —— 4-3 拆完后实测 CSS 12,714 + JS 58,800
     = 71,514 B，上限留约 3.5 KB 余量（4-2 时该值为 96,830，偏松，§5.62 第 9 条已收紧）。

**这条上限是「不超」而不是「守恒」**（O-2，§5.61 第 4 条）：`≤` 允许少字节，
所以**丢字节不会在这里红**。字节守恒由金样守 —— `tests/snapshots/test_snapshot_get_root.py`
拿阶段 0 冻结的 `golden/get_root_body.html` 逐字节比对，顺序错/丢字节/多字节一律在那里红。
4-3 拆完 JS 后可按实测体量（CSS 12,714 + JS 58,800 ≈ 71,514 B）把这上限收紧到 ≈75,000。

基线状态：`app/panel/static/` **尚不存在**（阶段 4 才新建），故本门禁在基线上判 PASS；
三条负控保证它在文件出现后真的生效。

对偶（--self-test）：复制真实树，分别注入 ①801 行的 js ②CRLF 的 css ③总字节超限
→ 必各自检出 1 条；未改动树必须 PASS。

用法：python3 scripts/check_frontend_budget.py [--self-test]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import emit, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "FRONTEND-BUDGET"

#: 单文件行数上限（重构完成标准：单文件 ≤800 行）
LIMIT_LINES = 800
#: 静态产物总字节上限 = 当前 templates/index.html 的字节数（内联时就是一个文件）
#: O-2 收紧（§5.62 第 9 条）：4-2 时是 96,830（= 原 index.html 字节数，偏松）；
#: 4-3 拆完后实测 CSS 12,714 + JS 58,800 = 71,514 B，收紧到 75,000（留约 3.5 KB 余量）。
LIMIT_TOTAL_BYTES = 75000
#: 受管后缀 —— 与阶段 4 的产物类型一致（JS 一律 .js，CSS 一律 .css）
SUFFIXES = (".js", ".css")
#: 扫描根
STATIC_DIR = "app/panel/static"


def _static_files(root: Path) -> list[Path]:
    base = root / STATIC_DIR
    if not base.is_dir():
        return []
    return sorted(f for f in base.rglob("*") if f.is_file() and f.suffix in SUFFIXES)


def _findings(root: Path) -> list[str]:
    fails: list[str] = []
    files = _static_files(root)
    total = 0
    for f in files:
        raw = f.read_bytes()
        total += len(raw)
        name = rel(root, f)
        if raw.startswith(b"\xef\xbb\xbf"):
            fails.append(f"{name}: 含 UTF-8 BOM（会让响应体多 3 字节，破坏 GET / 逐字节相同）")
        if b"\r" in raw:
            fails.append(f"{name}: 含 CR/CRLF 换行（每行多 1 字节，破坏 GET / 逐字节相同）")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            fails.append(f"{name}: 非 UTF-8 编码（{exc.reason}）")
            continue
        lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        if lines > LIMIT_LINES:
            fails.append(f"{name}: {lines} 行 > 上限 {LIMIT_LINES} 行（单文件 ≤800）")
    if total > LIMIT_TOTAL_BYTES:
        fails.append(f"static 合计 {total} 字节 > 上限 {LIMIT_TOTAL_BYTES}（CSS+JS 合计预算）")
    return fails


def _anchors(root: Path) -> list[str]:
    """锚点：证明门禁真的读到了真实树（无 static 时用 index.html 作「上限来源」锚）。"""
    idx = root / "app" / "panel" / "templates" / "index.html"
    out: list[str] = []
    out.append(f"limit_total={LIMIT_TOTAL_BYTES}B")
    if idx.is_file():
        out.append(f"skeleton=templates/index.html:{idx.stat().st_size}B")
    files = _static_files(root)
    if files:
        out.append(f"static_files={len(files)}")
    return out


# ---------------------------------------------------------------- 自测注入

def _inj_too_many_lines(tmp: Path) -> None:
    """负控①：单文件 801 行（超 LIMIT_LINES）。"""
    f = tmp / STATIC_DIR / "js" / "big.js"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("var a = 1;\n" * 801, encoding="utf-8")


def _inj_crlf(tmp: Path) -> None:
    """负控②：CRLF 换行（会让 GET / 每行多 1 字节）。"""
    f = tmp / STATIC_DIR / "css" / "crlf.css"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"body { margin: 0; }\r\nhtml { padding: 0; }\r\n")


def _inj_total_bytes(tmp: Path) -> None:
    """负控③：总字节超限（每个文件都 <800 行，只靠总字节判）。"""
    for i in range(5):
        f = tmp / STATIC_DIR / "js" / f"chunk{i}.js"
        f.parent.mkdir(parents=True, exist_ok=True)
        # 每行 100 字节 × 200 行 = 20,000 字节；5 个 = 100,000 > 75,000
        f.write_text(("var x = '" + "a" * 88 + "';\n") * 200, encoding="utf-8")


def _inj_bom(tmp: Path) -> None:
    """O-1 负控：BOM 开头（会让响应体多 3 字节，破坏 GET / 逐字节相同）。"""
    f = tmp / STATIC_DIR / "js" / "bom_probe.js"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"\xef\xbb\xbfvar a = 1;\n")


def _inj_non_utf8(tmp: Path) -> None:
    """O-1 负控：非 UTF-8 字节（latn-1 的 0xFF 无法解码）。"""
    f = tmp / STATIC_DIR / "js" / "latin_probe.js"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"var s = '\xff\xfe';\n")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, _findings, [
            ("单文件 801 行超限", _inj_too_many_lines),
            ("含 CRLF 换行", _inj_crlf),
            ("static 总字节超限", _inj_total_bytes),
            # O-1（§5.61 第 4 条）：BOM 与非 UTF-8 两个分支此前有实现、无负控
            ("含 UTF-8 BOM", _inj_bom),
            ("非 UTF-8 编码", _inj_non_utf8),
        ])
    return emit(LABEL, _findings(ROOT), _anchors(ROOT),
                "static/** 的 JS/CSS 单文件 ≤800 行、UTF-8 无 BOM/CRLF、总字节 ≤%d" % LIMIT_TOTAL_BYTES,
                "前端产物预算被突破", require_anchor=False)


if __name__ == "__main__":
    sys.exit(main())

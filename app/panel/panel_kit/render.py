"""页面模板渲染与镜像索引（阶段 3a 从 panel.py 逐字搬出；阶段 4 加静态片段内联）。

`TEMPLATES` / `INDEX_MIRROR` / `MIRROR` / `load_settings` 留在 panel.py，经 `host.` 晚绑定读取；
不从自身 `__file__` 派生路径（既有 freeze 守卫与方案面板规则 ② 的口径）。模块级零 I/O。

阶段 4（方案硬约束「服务端内联」）：`static/css/*.css` 与 `static/js/*.js` 是**只读源文件**，
`GET /` 时由本模块按 `CSS_FILES` / `JS_FILES` 的**固定顺序**读出来原样拼进骨架的对应槽位，
响应仍是一个自包含 HTML —— **不新增 `/static/*` 路由、不写 `<script src>`**。

三条字节等价保证：
1. 片段按固定元组顺序拼接（**必须写死元组，不得 `sorted()`/`glob()`**，防「顺手排序」）；
2. 片段之间**不加任何分隔符**，片段内容**逐字节原样**写入（切片时已保证 `b"".join(片段) == 原块`）；
3. 槽位替换只对 `index.html` 生效，且只替换 `__PANEL_CSS__` / `__PANEL_JS__` 两个 marker
   （不是通用 `__X__` 替换 —— 防 JS 里同名裸标识被二次替换）。
"""
from __future__ import annotations

from panel_kit import host

#: CSS 片段的拼接顺序 = 原文顺序。**必须写死元组**：不得 `sorted()` / `glob()`。
#: 4-2 第 2 步：切成 base（第 1–70 行，5,354 B）+ panels（其余 7,360 B），合计恒为 12,714 B。
CSS_FILES = ("base.css", "panels.css")
#: JS 片段拼接顺序 = 原文顺序（4-3 第 3 步：切成 7 段，合计恒为 58,800 B）。
#: **必须写死元组**：不得 sorted()/glob()。nav-pure 标记块落在 settings.js（第 6 段）——
#: 文件名只是标签，不代表归属（§5.62 第 8 条）。
JS_FILES = ("core.js", "tasks.js", "run.js", "live.js", "accounts.js", "settings.js", "nav.js")

#: 骨架里的槽位标记（HTML 里不会自然出现的串）
CSS_SLOT = "__PANEL_CSS__"
JS_SLOT = "__PANEL_JS__"


def index_url():
    mirror = host.load_settings().get("mirror", host.MIRROR)
    return host.INDEX_MIRROR.get(mirror, host.INDEX_MIRROR["cn"])


def _join_fragments(names: tuple[str, ...], subdir: str) -> str:
    """按固定顺序读片段并原样拼接（无分隔符、无换行加工）。"""
    if not names:
        return ""
    base = host.PANEL_DIR / "static" / subdir
    return b"".join((base / name).read_bytes() for name in names).decode("utf-8")


def render_template(name, **kwargs):
    text = (host.TEMPLATES / name).read_text(encoding="utf-8")
    for key, value in kwargs.items():
        text = text.replace("__%s__" % key.upper(), value)
    if name == "index.html":
        # 只替换两个内联槽位；不做通用 __X__ 替换（防 JS 内同名标识被误替换）
        if CSS_SLOT in text:
            text = text.replace(CSS_SLOT, _join_fragments(CSS_FILES, "css"))
        if JS_SLOT in text:
            text = text.replace(JS_SLOT, _join_fragments(JS_FILES, "js"))
    return text

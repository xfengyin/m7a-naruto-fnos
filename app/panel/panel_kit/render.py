"""页面模板渲染与镜像索引（阶段 3a 从 panel.py 逐字搬出；阶段 4 加静态片段内联）。

`TEMPLATES` / `INDEX_MIRROR` / `MIRROR` / `load_settings` 留在 panel.py，经 `host.` 晚绑定读取；
不从自身 `__file__` 派生路径（既有 freeze 守卫与方案面板规则 ② 的口径）。模块级零 I/O。

阶段 4（方案硬约束「服务端内联」）：`static/css/*.css` 与 `static/js/*.js` 是**只读源文件**，
`GET /` 时由本模块按 `CSS_FILES` / `JS_FILES` 的**固定顺序**读出来原样拼进骨架的对应槽位，
响应仍是一个自包含 HTML —— **不新增 `/static/*` 路由、不写 `<script src>`**。

四条字节等价保证：
1. 片段按固定元组顺序拼接（**必须写死元组，不得 `sorted()`/`glob()`**，防「顺手排序」）；
2. 片段之间**不加任何分隔符**，片段内容**逐字节原样**写入（切片时已保证 `b"".join(片段) == 原块`）；
3. 槽位替换只对 `index.html` 生效，且只替换 `__PANEL_CSS__` / `__PANEL_JS__` 两个 marker
   （不是通用 `__X__` 替换 —— 防 JS 里同名裸标识被二次替换）。
4. **kwargs 占位符只对骨架替换，必须先于片段插入**；片段插入由 `_fill_slots` 单遍扫描完成
   （§5.64 M-1：顺序一反，kwargs 的 `str.replace` 就会扫到已插入的片段，片段里恰好出现的
   `__TASKS__` 会被替换 —— 这是 4-4 首轮被评审判 FAIL 的那条回归）。

两条维护约束（改了会红，先看这里）：
- `CSS_FILES` / `JS_FILES` 的顺序或内容一改，必须同步 `tests/test_frontend_inline_042.py`
  的 `EXPECTED_CSS_FILES`/`STYLE_SHA256`/`STYLE_BYTES` 与 `tests/test_frontend_inline_043.py`
  的 `EXPECTED_JS_FILES`/`JS_SHA256`/`JS_BYTES` —— 那几个常量是**钉住值**（字面量、取自
  base 提交），不是运行时算出来的；不同步就是把自己改成自证判据。
- 切点口径（§5.63 第 6 条更正）：**第 1 段起点 = `<script>` 后第一个字节**（`core.js` 首行
  是空行，即原标签后那个换行），不可能是「列 0 声明行首」；**第 2–7 段**切点在列 0 的
  `function`/`async function` 声明行首。关键是**没有一段切在函数体中间**（`node --check` 7/7 是机器证明）。

骨架规模口径（§5.63 第 8 条③）：实测骨架 **25,341 B / 305 行**，「骨架 ~60 行」在字节等价下
**不可达**（压行只能重排 HTML 空白 → 必改 `GET /` 字节）。判据是**骨架字节 ≤ 96,830 × 26.5%
≈ 25,700 B**，不是行数。
"""
from __future__ import annotations

import re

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


def _fill_slots(text: str) -> str:
    """把骨架里的两个槽位替换成片段内容：**单遍扫描，插入的片段内容不再参与匹配**。

    这是 O-1（§5.63 第 8 条②）的根因修复。旧写法是两次 `str.replace`（先 CSS 后 JS），
    于是「已插入的 CSS 片段里恰好含 `__PANEL_JS__` 字面量」会被第二次 replace 当成骨架
    再替换一次 —— 片段内容被**静默吞掉**、JS 代码被注进 CSS 里。`re.sub` 从左到右单遍
    扫描原串、**不重扫替换结果**，插入的片段永不参与匹配，片段内容逐字节保留。

    调用时机（§5.64 M-1）：传入的 `text` 是**已代入 kwargs 的骨架、片段尚未插入**。
    顺序不能反 —— 若先插片段再跑 kwargs，kwargs 的 `str.replace` 会作用在含片段的全文上，
    片段里恰好出现的 `__TASKS__` 之类会被替换，违反「占位符只对骨架替换」。

    不变量：返回串 == 传入串里每个槽位恰好被对应片段拼接串替换一次后的结果；
    片段里的任何 `__PANEL_*__` / `__<KWARG>__` 字面量原样留下（那段文本属于片段）。
    """
    chunks = {}
    if CSS_SLOT in text:
        chunks[CSS_SLOT] = _join_fragments(CSS_FILES, "css")
    if JS_SLOT in text:
        chunks[JS_SLOT] = _join_fragments(JS_FILES, "js")
    if not chunks:
        return text
    return re.sub("|".join(map(re.escape, chunks)), lambda m: chunks[m.group(0)], text)


def render_template(name, **kwargs):
    text = (host.TEMPLATES / name).read_text(encoding="utf-8")
    # 顺序是判据（§5.64 M-1）：**kwargs 只作用于骨架**，必须在片段插入之前。
    # 若把 `_fill_slots` 提到前面，kwargs 的 `str.replace` 就会扫到已插入的 58,800 B JS /
    # 12,714 B CSS —— 片段里恰好出现的 `__TASKS__` 之类会被替换，违反「占位符只对骨架替换、
    # 片段内容不参与」。片段插入放在最后，则由 `_fill_slots` 的单遍扫描保证插入内容不重扫。
    for key, value in kwargs.items():
        text = text.replace("__%s__" % key.upper(), value)
    if name == "index.html":
        # 只替换两个内联槽位；不做通用 __X__ 替换（防 JS 内同名标识被误替换）
        text = _fill_slots(text)
    return text

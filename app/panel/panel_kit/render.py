"""页面模板渲染与镜像索引（阶段 3a 从 panel.py 逐字搬出）。

`TEMPLATES` / `INDEX_MIRROR` / `MIRROR` / `load_settings` 留在 panel.py，经 `host.` 晚绑定读取；
不从自身 `__file__` 派生路径（既有 freeze 守卫与方案面板规则 ② 的口径）。模块级零 I/O。
"""
from __future__ import annotations

from panel_kit import host


def index_url():
    mirror = host.load_settings().get("mirror", host.MIRROR)
    return host.INDEX_MIRROR.get(mirror, host.INDEX_MIRROR["cn"])


def render_template(name, **kwargs):
    text = (host.TEMPLATES / name).read_text(encoding="utf-8")
    for key, value in kwargs.items():
        text = text.replace("__%s__" % key.upper(), value)
    return text

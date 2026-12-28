"""面板鉴权纯判定（阶段 1 从 `panel.py:is_authed` 抽取；纯模块，导入期零 I/O）。

三个函数只做解析与比对，**自身不含任何 try/except**，以保持基线的异常语义：
- Cookie 比对的 `TypeError`（非 ASCII 值）在基线里发生在 `is_authed` 的 try **之外**，
  因此这里不得吞；
- Basic 路径在基线里整段包在 `try: … except Exception: pass` 中，那段 try 留在
  `panel.py:is_authed`，本模块只负责解析与比对本身。
"""
from __future__ import annotations

import base64
import hmac


def cookie_matches(cookie: str, token: str) -> bool:
    """Cookie 值与会话令牌比对（非 ASCII 触发的 TypeError 按基线不被吞）。"""
    return hmac.compare_digest(cookie, token)


def bearer_token(header: str) -> str | None:
    """解析 `Authorization: Bearer <token>`；不是 Bearer 头则返回 None。"""
    if header.startswith("Bearer "):
        return header[7:].strip()
    return None


def basic_credentials(header: str) -> tuple[str, str] | None:
    """解析 `Authorization: Basic base64(user:password)`；不是 Basic 头则返回 None。"""
    if not header.startswith("Basic "):
        return None
    raw = base64.b64decode(header[6:]).decode("utf-8", "replace")
    user, _, password = raw.partition(":")
    return user, password

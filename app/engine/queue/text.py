"""排队文案与画面状态纯判定（阶段 1 从 start_cloud.py 抽取；纯模块：无时钟、无 driver、无文件）。

- queue_position：原 _queue_state 的返回值构造（排队 → {'position': int|None}；非排队 → None）
- canvas_state：原 _canvas_ready 的 login_block 取值（'' / 'security_check' / 'ready_probe_failed'）
- diag_summary：原 _dump_page_diagnostics 的 host 白名单与计数归一
"""
from __future__ import annotations

from typing import Any


def queue_position(value: object) -> dict[str, int | None] | None:
    if isinstance(value, dict) and value.get("queued"):
        pos = value.get('position')
        return {'position': pos if type(pos) is int and pos >= 0 else None}
    return None


def canvas_state(state: object) -> str:
    if state == 'security_check':
        return 'security_check'
    if state is not True and state is not False:
        return 'ready_probe_failed'
    return ''


def diag_summary(value: dict[str, Any]) -> tuple[str, int, int]:
    buttons, frames = value.get('buttons'), value.get('frames')
    return (
        'start.qq.com' if value.get('start') is True else 'unknown',
        buttons if type(buttons) is int else -1,
        frames if type(frames) is int else -1,
    )


def button_diag_summary(diag: dict[str, Any]) -> tuple[str, int]:
    """启动按钮未找到时的页面诊断（ready 非三态取 '?'；candidates 非 int 取 0）。"""
    ready = diag.get('ready')
    return (
        ready if ready in ('complete', 'interactive', 'loading') else '?',
        diag['candidates'] if type(diag.get('candidates')) is int else 0,
    )


def is_detail_url(url: str) -> bool:
    """START 详情页判定（pathname 含 gamedetail/700724；允许 query/hash 差异，不放宽到任意域）。"""
    return 'gamedetail/700724' in url.split('?')[0].split('#')[0]

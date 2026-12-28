"""阶段/原因枚举与归一化（阶段 1 从 task/executor.py:start_failure 与 start_cloud.py 抽取）。

纯模块：无时钟、无文件、无 I/O。枚举值、顺序与基线字面量逐字一致。
"""
from __future__ import annotations

PHASES: tuple[str, ...] = ('pre_click', 'dispatch', 'window', 'ready')

TARGET_FAILURES: tuple[str, ...] = (
    'security_check', 'login_unconfirmed', 'blocked_by_overlay',
    'wrong_detail_page', 'ambiguous_button', 'untrusted_button')

# 与 executor.start_failure 原白名单同序同值（29 个不同值；blocked_by_overlay 与 TARGET_FAILURES 重叠）。
START_FAILURES: tuple[str, ...] = TARGET_FAILURES + (
    'login_timeout', 'login_probe_failed', 'oauth_frame_failed', 'oauth_security_probe_failed',
    'qr_probe_failed', 'qr_capture_failed', 'qr_invalidate_failed', 'qr_expired',
    'queue_stalled', 'queue_requeue_failed', 'start_session_expired', 'blocked_by_overlay',
    'no_driver', 'no_button', 'navigation_failed', 'button_probe_failed', 'hit_probe_failed',
    'click_error', 'window_probe_failed', 'no_window_unknown', 'no_window_with_modal',
    'queue_timeout', 'ready_timeout', 'ready_probe_failed')


def normalize_phase(phase: object) -> str:
    """已知阶段原样返回；其余一律 'unknown'（成员判定用 tuple，与基线 not in 等价）。"""
    return phase if phase in PHASES else 'unknown'


def normalize_reason(reason: object) -> str:
    """已知原因原样返回；其余一律 'unknown'（成员判定用 tuple，与基线 not in 等价）。"""
    return reason if reason in START_FAILURES else 'unknown'

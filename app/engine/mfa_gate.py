"""MFA 任务层入口门禁：两道登录门 + 稳定主界面全部通过才允许启动。

当前只验证到邮箱离线回放范围；其余任务如实标 BLOCKED，不混跑旧自研锚点。
"""

from __future__ import annotations

MFA_ALLOWED_TASKS = ("mail",)
MFA_BLOCKED_TASKS = ("chest", "sign", "main")


def evaluate(*, start_ok: bool, game_ok: bool, main_screen_stable: bool,
             task: str = "mail", legacy_anchor_mode: bool = False) -> tuple[bool, str]:
    """返回 (allowed, reason)；reason 为固定枚举，可直接写入运行记录。"""
    if legacy_anchor_mode:
        return False, "mfa_legacy_anchor_mixed"
    if not start_ok:
        return False, "mfa_blocked_start_login_gate"
    if not game_ok:
        return False, "mfa_blocked_game_login_gate"
    if not main_screen_stable:
        return False, "mfa_blocked_main_screen_unstable"
    if task not in MFA_ALLOWED_TASKS:
        return False, "mfa_task_pending_real_device"
    return True, "mfa_mail_entry_offline_only"

"""MFA 任务层入口门禁：两道登录门 + 稳定主界面全部通过才允许启动。

三任务（mail / chest / sign）与 main 均按 MFA 执行层放行；未知任务仍如实标 BLOCKED，不混跑旧自研锚点。
"""

from __future__ import annotations

MFA_ALLOWED_TASKS = ("mail", "chest", "sign", "main")
MFA_BLOCKED_TASKS: tuple[str, ...] = ()
MAIN_SCREEN_STATES = ("main_screen", "game_login_screen")


def can_start_mfa(*, start_login_ok: bool, game_login_ok: bool, main_screen_stable: bool,
                  security: bool, screen: str, task: str = "mail",
                  legacy_anchor_mode: bool = False) -> tuple[bool, str]:
    """MFA 任务层唯一门禁入口，返回 (allowed, reason)。

    判定顺序按安全优先：混跑 → 安全提示 → 未知画面 → 各登录门 → 稳定主界面 → 任务范围。
    """
    if legacy_anchor_mode:
        return False, "mfa_legacy_anchor_mixed"
    if security is True or screen == "security_check":
        return False, "mfa_blocked_security_check"
    if screen not in MAIN_SCREEN_STATES:
        return False, "mfa_blocked_screen_unknown"
    if not start_login_ok:
        return False, "mfa_blocked_start_login"
    if not game_login_ok:
        return False, "mfa_blocked_game_login"
    if not main_screen_stable:
        return False, "mfa_blocked_main_screen_unstable"
    if task not in MFA_ALLOWED_TASKS:
        return False, "mfa_task_pending_real_device"
    if task == "mail":
        return True, "mfa_mail_entry_offline_only"
    return True, "mfa_tasks_offline_replay"


def legacy_anchor_allowed(*, mfa_active: bool) -> bool:
    """MFA 运行时禁止旧自研锚点混跑。"""
    return not mfa_active

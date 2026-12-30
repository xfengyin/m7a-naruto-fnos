"""面板账号视图（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

16 个账号 handler + `invalidate_qr`。26 桩/打桩名经 `host.<name>` 读取（patch 可见）；
入口常量与必留函数经 `host.`；跨模块非打桩函数直接 `from panel_kit... import`；
同模块私有辅助裸名（§5.51 O1）。`panel.py` 用导入形态再导出全部 handler（供 `host.resolve` 分派）。
"""
from __future__ import annotations

import json

from panel_kit import host
from panel_kit.idempotency import run_idempotent
from panel_kit.services.accounts_state import _write_game_state, account_clear, account_relogin, account_state, authorize_game_click, character_names, clear_game_login_state, list_accounts, load_game_state, revoke_game_click, save_account, set_preferred_platform, switch_account
from panel_kit.views.system import _json_body

def invalidate_qr():
    """作废旧码（先删有效标记，再删码图）；返回是否确认失效。"""
    ok = True
    try:
        host.QR_VALID.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
        try:
            host.QR_VALID.write_bytes(b"")
        except OSError:
            pass
    try:
        host.QR_FILE.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
    try:
        if host.QR_VALID.exists() or host.QR_VALID.is_symlink() or host.QR_FILE.exists() or host.QR_FILE.is_symlink():
            ok = False
    except OSError:
        ok = False
    return ok
def get_api_account(page, path):
    page.send_json(200, account_state())
    return
def get_api_characters(page, path):
    page.send_json(200, character_names())
    return
def get_api_accounts(page, path):
    page.send_json(200, {"accounts": list_accounts()})
    return
def post_api_account_relogin(page, path, body):
    ok, error = account_relogin()
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_account_start_login(page, path, body):
    payload = _json_body(body)
    mode = str(payload.get("mode") or "login")
    if mode not in ("login", "relogin"):
        page.send_json(400, {"ok": False, "error": "invalid_mode"})
        return

    def _do_start():
        with host._action_lock("start_login"):
            ok, error = account_relogin() if mode == "relogin" else host.prelogin()
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("start_login", payload.get("request_id"),
                                    {"mode": mode}, _do_start)
    page.send_json(status, result)
    return
def post_api_account_start_clear(page, path, body):
    payload = _json_body(body)

    def _do_clear():
        with host._action_lock("start_clear"):
            ok, error = account_clear()
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("start_clear", payload.get("request_id"), {}, _do_clear)
    page.send_json(status, result)
    return
def post_api_account_game_preferred_platform(page, path, body):
    payload = _json_body(body)
    platform = str(payload.get("platform") or "")

    def _do_platform():
        with host._action_lock("game_preferred_platform"):
            ok, error = set_preferred_platform(platform)
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("game_preferred_platform", payload.get("request_id"),
                                    {"platform": platform}, _do_platform)
    page.send_json(status, result)
    return
def post_api_account_game_authorization(page, path, body):
    data = _json_body(body)
    agree = data.get("agree_protocol") is True

    def _do_authorize():
        with host._action_lock("game_authorize"):
            ok, error = authorize_game_click(data.get("platform"), data.get("agree_protocol"))
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("game_authorize", data.get("request_id"),
                                    {"platform": data.get("platform"),
                                     "agree_protocol": agree}, _do_authorize)
    page.send_json(status, result)
    return
def post_api_account_game_authorization_revoke(page, path, body):
    payload = _json_body(body)

    def _do_revoke():
        with host._action_lock("game_revoke"):
            revoke_game_click()
        return 200, {"ok": True}

    status, result = run_idempotent("game_revoke", payload.get("request_id"), {}, _do_revoke)
    page.send_json(status, result)
    return
def post_api_account_game_login(page, path, body):
    payload = _json_body(body)

    def _do_game_login():
        with host._action_lock("game_login"):
            if host.task_snapshot().get("status") == "running":
                return 409, {"ok": False, "error": "task_running"}
            if not host._profile_has_login():
                return 409, {"ok": False, "error": "start_login_required"}
            ok, error = host.start_task("game")
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("game_login", payload.get("request_id"), {},
                                    _do_game_login)
    page.send_json(status, result)
    return
def post_api_account_game_relogin(page, path, body):
    payload = _json_body(body)

    def _do_game_relogin():
        with host._action_lock("game_relogin"):
            host.stop_task()
            state = load_game_state()
            state.update({
                "authenticated": False,
                "next_entry_requires_reverify": False,
                "checked_at": None,
                "main_screen_confirmed_by": None,
                "reason": "relogin_requested",
            })
            _write_game_state(state)
            ok, error = host.start_task("game")
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("game_relogin", payload.get("request_id"), {},
                                    _do_game_relogin)
    page.send_json(status, result)
    return
def post_api_account_game_clear(page, path, body):
    payload = _json_body(body)

    def _do_game_clear():
        with host._action_lock("game_clear"):
            host.stop_task()
            ok, error = clear_game_login_state()
        if ok:
            return 200, {"ok": True, "next_entry_requires_reverify": True}
        return 400, {"ok": False, "error": error}

    status, result = run_idempotent("game_clear", payload.get("request_id"), {},
                                    _do_game_clear)
    page.send_json(status, result)
    return
def post_api_account_prelogin(page, path, body):
    ok, error = host.prelogin()
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_accounts_save(page, path, body):
    try:
        name = str((json.loads(body or "{}") or {}).get("name") or "")
    except Exception:
        name = ""
    ok, error = save_account(name)
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_accounts_switch(page, path, body):
    try:
        name = str((json.loads(body or "{}") or {}).get("name") or "")
    except Exception:
        name = ""
    ok, error = switch_account(name)
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_account_clear(page, path, body):
    ok, error = account_clear()
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return

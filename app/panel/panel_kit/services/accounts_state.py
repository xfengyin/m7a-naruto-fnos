"""面板账号与游戏登录状态服务（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

28 个账号/游戏登录状态函数 + `START_STATUS_TEXT` / `GAME_STATUS_TEXT` 两张文案表共置本模块。

搬移口径：函数体与两张表逐字保留，**唯一改动是入口全局的裸读改 `host.<name>`**（§5.35 第 3 条口径）；
标准库名字改本模块顶层直接导入，不改调用形态；`panel.py` 以导入形态再导出（§5.48 第 1 条，禁 `def` 委托壳）。
本模块**没有**可变模块状态（无 `global` 语句），故不涉及 §5.50 第 4 条「可变状态不得导入式再导出」。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
from datetime import datetime
from pathlib import Path

from panel_kit import host

def active_start_profile_dir():
    """runner / panel 共用的实际 START profile 路径（环境变量优先）。"""
    value = os.environ.get("NARUTO_PROFILE_DIR")
    return Path(value) if value else host.DATA / "private" / "profiles" / "s2-webpc-6"
def _game_auth_path():
    return host.DATA / "game_login_auth.json"
def _game_state_path():
    return host.DATA / "game_login_state.json"
def _default_game_state():
    return {
        "authenticated": False,
        "next_entry_requires_reverify": False,
        "checked_at": None,
        "main_screen_confirmed_by": None,
        "reason": None,
    }
def load_game_state():
    state = host._default_game_state()
    raw = host.read_json(host._game_state_path(), None)
    if isinstance(raw, dict):
        for key in state:
            if key in raw:
                state[key] = raw[key]
    return state
def _write_game_state(state):
    path = host._game_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
def clear_game_login_state():
    state = host.load_game_state()
    state.update({
        "authenticated": False,
        "next_entry_requires_reverify": True,
        "checked_at": host.now_text(),
        "main_screen_confirmed_by": None,
        "reason": "cleared_local_game_confirmation",
    })
    host._write_game_state(state)
    return True, None
def _default_game_auth():
    return {
        "preferred_platform": None,
        "click_authorized": False,
        "authorized_platform": None,
        "consent_version": None,
        "authorized_at": None,
    }
def load_game_auth():
    data = host._default_game_auth()
    raw = host.read_json(host._game_auth_path(), None)
    if isinstance(raw, dict):
        for key in data:
            if key in raw:
                data[key] = raw[key]
    if data.get("preferred_platform") not in host.GAME_PLATFORMS:
        data["preferred_platform"] = None
    if data.get("authorized_platform") not in host.GAME_PLATFORMS:
        data["authorized_platform"] = None
    if (data.get("click_authorized") is not True
            or not data.get("authorized_platform")
            or data.get("authorized_platform") != data.get("preferred_platform")):
        data["click_authorized"] = False
        if data.get("authorized_platform") != data.get("preferred_platform"):
            data["authorized_platform"] = None
            data["consent_version"] = None
            data["authorized_at"] = None
    return data
def _write_game_auth(data):
    path = host._game_auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
def set_preferred_platform(platform):
    if platform not in host.GAME_PLATFORMS:
        return False, "非法平台"
    data = host.load_game_auth()
    data["preferred_platform"] = platform
    if data.get("authorized_platform") != platform or not data.get("click_authorized"):
        data["click_authorized"] = False
        data["authorized_platform"] = None
        data["consent_version"] = None
        data["authorized_at"] = None
    host._write_game_auth(data)
    return True, None
def authorize_game_click(platform, agree_protocol):
    if platform not in host.GAME_PLATFORMS:
        return False, "非法平台"
    if agree_protocol is not True:
        return False, "未明确确认协议授权"
    data = host.load_game_auth()
    data.update({
        "preferred_platform": platform,
        "click_authorized": True,
        "authorized_platform": platform,
        "consent_version": host.GAME_AUTH_CONSENT_VERSION,
        "authorized_at": host.now_text(),
    })
    host._write_game_auth(data)
    return True, None
def revoke_game_click():
    data = host.load_game_auth()
    data.update({
        "click_authorized": False,
        "authorized_platform": None,
        "consent_version": None,
        "authorized_at": None,
    })
    host._write_game_auth(data)
    return True, None
def game_login_can_click(platform):
    data = host.load_game_auth()
    return (platform in host.GAME_PLATFORMS
            and data.get("click_authorized") is True
            and data.get("preferred_platform") == platform
            and data.get("authorized_platform") == platform)
def _profile_has_login():
    profile = host.active_start_profile_dir()
    if not profile.exists():
        return False
    candidates = []
    for pattern in ("Default/Cookies", "*/Default/Cookies", "Default/Network/Cookies", "*/Default/Network/Cookies"):
        candidates.extend(profile.glob(pattern))
    for target in candidates:
        try:
            if target.is_file() and target.stat().st_size > 100:
                return True
        except Exception:
            pass
    return False
def clean_lines(path, count):
    return [ANSI_RE.sub("", line) for line in host.tail_lines(path, count)]
START_STATUS_TEXT = {
    "logged_in": "已登录",
    "signed_out": "未登录",
    "checking": "校验中",
    "authorizing": "待扫码",
    "blocked": "阻断",
    "unknown": "待核验",
}
GAME_STATUS_TEXT = {
    "authenticated": "已登录",
    "blocked": "阻断",
    "unknown": "待核验",
}
def load_start_session():
    """真实页面会话快照（由引擎探测写入）；缺失即 unknown，不按 profile 存在推断。"""
    state = {"status": "unknown", "reused": False, "reason": None, "checked_at": None}
    raw = host.read_json(host.START_SESSION_PATH, None)
    if isinstance(raw, dict) and raw.get("status") in START_STATUS_TEXT:
        for key in state:
            if key in raw:
                state[key] = raw[key]
    return state
def account_state():
    profile = host.active_start_profile_dir()
    auth = host.load_game_auth()
    game_state = host.load_game_state()
    session = host.load_start_session()
    task = host.task_snapshot()
    active = task.get("status") == "running"
    run = host.latest_run() or {}
    start_status = "checking" if active else session["status"]
    reused = bool(session.get("reused")) and start_status == "logged_in"
    if reused:
        start_text = "已登录（会话复用）"
    else:
        start_text = START_STATUS_TEXT.get(start_status, "待核验")
    game_status = "authenticated" if game_state.get("authenticated") is True else "unknown"
    if game_state.get("reason") and game_status != "authenticated":
        game_status = "blocked" if game_state.get("reason") == "security_check" else "unknown"
    # 本轮被挡的真实原因优先（来自 logs/runs/<id>.json），其次才是持久化的游戏状态原因。
    blocked_reason = host.run_blocked_reason(run)
    if blocked_reason is None and host.next_action(game_state.get("reason")):
        blocked_reason = game_state.get("reason")
    return {
        "mode": "single",
        "start": {
            "status": start_status,
            "reused": reused,
            "status_text": start_text,
            "account_label": None,
            "method": "qr",
            "profile_present": profile.is_dir(),
            "checked_at": session.get("checked_at"),
            "reason": session.get("reason"),
            "can_login": not active,
            "can_relogin": not active,
            "can_clear": not active,
        },
        "game": {
            "status": game_status,
            "reused": bool(game_state.get("authenticated") is True),
            "status_text": GAME_STATUS_TEXT.get(game_status, "待核验"),
            "account_label": None,
            "platform": None,
            "last_platform": auth.get("preferred_platform"),
            "authorization": {
                "click_authorized": bool(auth.get("click_authorized")),
                "authorized_platform": auth.get("authorized_platform"),
                "consent_version": auth.get("consent_version"),
                "authorized_at": auth.get("authorized_at"),
            },
            "main_screen_confirmed_by": game_state.get("main_screen_confirmed_by"),
            "checked_at": game_state.get("checked_at"),
            "reason": game_state.get("reason"),
            "can_login": not active,
            "can_reselect_platform": not active,
            "can_authorize": not active,
            "can_revoke_authorization": bool(auth.get("click_authorized")),
            "can_relogin": not active,
            "can_clear": not active,
            "next_entry_requires_reverify": bool(game_state.get("next_entry_requires_reverify")),
            # 顺序契约：只有半自动登录判定主界面稳定才会 authenticated=true；
            # 未确认时直接告诉前端下一步该跑什么，不让用户自己猜顺序。
            "needs_manual_login": game_state.get("authenticated") is not True,
            "next_task": None if game_state.get("authenticated") is True else "game_manual",
        },
        "run": {
            "active": active,
            "run_id": run.get("id"),
            "stage": run.get("stage"),
            "substage": run.get("substage"),
            "blocked_reason": blocked_reason,
            "next_action": host.next_action(blocked_reason),
            "manual_hint": (host.next_action(blocked_reason) or {}).get("hint"),
        },
    }
def account_relogin():
    if not host.installed():
        return False, "资源还没装好"
    host.stop_task()
    if not host.invalidate_qr():
        return False, "旧二维码未能作废"
    profile = host.active_start_profile_dir()
    if profile.exists() or profile.is_symlink():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = host.DATA / ("profile.bak." + stamp)
        try:
            profile.rename(backup)
        except OSError as exc:
            return False, "旧登录态备份失败：%s" % exc
    try:
        profile.mkdir(parents=True, exist_ok=True)
        os.chmod(profile, 0o700)
    except OSError as exc:
        return False, "登录目录准备失败：%s" % exc
    return host.start_task("login")
def account_clear():
    host.stop_task()
    if not host.invalidate_qr():
        return False, "旧二维码未能作废"
    # 换了 START 账号：本机游戏登录确认必须同步作废，不能继续显示旧的游戏已登录。
    host.clear_game_login_state()
    try:
        (host.DATA / "start_session_state.json").unlink(missing_ok=True)
    except OSError:
        pass
    profile = host.active_start_profile_dir()
    if profile.exists():
        try:
            shutil.rmtree(profile)
        except OSError as exc:
            return False, "清除登录态失败：%s" % exc
    if profile.exists():
        return False, "清除登录态失败：目录仍存在"
    try:
        profile.mkdir(parents=True, exist_ok=True)
        os.chmod(profile, 0o700)
    except OSError as exc:
        return False, "清除后重置登录目录失败：%s" % exc
    return True, None
def character_names():
    data = host.read_json(host.CHARACTER_NAMES, {})
    return data if isinstance(data, dict) else {}
def list_accounts():
    if not host.ACCOUNTS.is_dir():
        return []
    return sorted(p.name for p in host.ACCOUNTS.iterdir() if p.is_dir())
def _profile_ignore(path, names):
    skip = set()
    for name in names:
        if name in ("SingletonLock", "SingletonSocket", "SingletonCookie") or name.endswith(".lock"):
            skip.add(name)
            continue
        try:
            st = os.lstat(os.path.join(path, name))
            if stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode):
                skip.add(name)
        except Exception:
            skip.add(name)
    return skip
def _copy_profile(source, dest):
    shutil.copytree(source, dest, ignore=host._profile_ignore, symlinks=True)
def save_account(name):
    if not host._profile_has_login():
        return False, "当前没有登录态，先扫码登录再保存"
    safe = re.sub(r"[^\w\u4e00-\u9fff-]", "_", (name or "").strip())
    if not safe:
        return False, "名字不能为空"
    dest = host.ACCOUNTS / safe
    host.ACCOUNTS.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    host._copy_profile(host.BROWSER, dest)
    return True, None
def _relink_profile():
    profile = host.SRC / "3rdparty/WebBrowser/UserProfile" if host.SRC.is_dir() else None
    if profile is None:
        return
    try:
        if profile.is_symlink() or profile.exists():
            if profile.is_symlink() or profile.is_file():
                profile.unlink()
            else:
                shutil.rmtree(profile, ignore_errors=True)
        if os.name == "posix":
            os.symlink(host.BROWSER, profile)
    except Exception:
        pass
def switch_account(name):
    source = host.ACCOUNTS / (name or "")
    if not source.is_dir():
        return False, "存档不存在"
    host.stop_task()
    if not host.invalidate_qr():
        return False, "旧二维码未能作废"
    if host.BROWSER.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        host.BROWSER.rename(host.DATA / ("browser.bak." + stamp))
    shutil.copytree(source, host.BROWSER, ignore=host._profile_ignore, symlinks=True)
    host._relink_profile()
    return host.start_task("game")
def prelogin():
    return host.start_task("login")

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""火影日常小助手 · 飞牛原生控制台（基于三月七飞牛NAS版二次开发）

不依赖 Docker。面板负责：
- 安装源码、Python 运行时、依赖、浏览器、OCR 模型
- 运行任务、定时调度、停止任务
- 配置表单、队伍编辑、日志、登录二维码
- 更新源码

只依赖 Python 标准库。
"""

import base64
import hashlib
import hmac
import html
import importlib.util
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

# ---- 面板兄弟模块（panel_kit）注册：三种加载方式均无包上下文，按文件路径显式注册后再顶层绝对导入 ----
# 不把 panel 自身目录插进 sys.path：那会让 `import panel` 命中 panel.py 文件本身，
# 破坏既有 `from panel import panel`（panel 作为命名空间包，tests/test_qr_expired_028_qa.py）。
if "panel_kit" not in sys.modules:
    _PANEL_KIT_DIR = Path(__file__).resolve().parent / "panel_kit"
    _panel_kit_spec = importlib.util.spec_from_file_location(
        "panel_kit", _PANEL_KIT_DIR / "__init__.py",
        submodule_search_locations=[str(_PANEL_KIT_DIR)],
    )
    _panel_kit_module = importlib.util.module_from_spec(_panel_kit_spec)
    sys.modules["panel_kit"] = _panel_kit_module
    _panel_kit_spec.loader.exec_module(_panel_kit_module)
    del _PANEL_KIT_DIR, _panel_kit_module, _panel_kit_spec

from panel_kit.auth import basic_credentials, bearer_token, cookie_matches  # noqa: E402
from panel_kit.routes import ROUTES  # noqa: E402
import panel_kit  # noqa: E402  （host 桥：`panel_kit.bind_host(globals())` 见模块末尾）
from panel_kit.http import (  # noqa: E402  阶段 3b：HTTP 传输层（原 panel.py 尾部 Handler + 分发表，再导出供旧读点）
    Handler, MAX_BODY, _GET_NON_DISPATCH, _GET_ROUTES, _POST_BY_PATH, _POST_ROUTES, _match_get,
)
from panel_kit.actions import NEXT_ACTION, next_action, run_blocked_reason  # noqa: E402
from panel_kit.qr_state import qr_display_path  # noqa: E402
from panel_kit.render import index_url, render_template  # noqa: E402
from panel_kit.idempotency import (  # noqa: E402
    _request_error, _request_log, _save_request_log, _validate_request_id,
    idempotent_write, run_idempotent,
)
# ---- 阶段 3b 再导出（导入形态，禁 `def` 委托壳，§5.48 第 1 条）----
# services/install.py：31 个安装函数 + INSTALL_STEPS/STEP_FUNCS；
# services/tasks.py：6 个任务函数 + TASKS/DIAGNOSTIC_TASKS/TASK_RUNNER_FLAGS + _task_proc。
# 必须早于 TASK_NAME/DIAGNOSTIC_NAME/RUN_NAME 的派生（依赖 TASKS/DIAGNOSTIC_TASKS）。
from panel_kit.services.install import (  # noqa: E402
    INSTALL_STEPS, STEP_FUNCS, build_env, cleanup_browser, default_install_state,
    detect_chromium_version, download_arm64_browser, download_chrome_for_testing,
    download_chromedriver, ensure_chromedriver, ensure_headless_config, ensure_uv,
    fetch_file, find_uv, install_scheduler_cron, install_worker, installed,
    link_or_copy, load_install, py_exe, resolve_engine, run_cmd, save_install,
    set_step, stale_install_check, start_install, step_browser, step_deps,
    step_engine, step_finalize, step_ocr, step_runtime, _npmmirror_cf_versions,
)
from panel_kit.services.tasks import (  # noqa: E402
    DIAGNOSTIC_TASKS, TASKS, TASK_RUNNER_FLAGS, _task_proc,
    poll_task, process_alive, save_task, start_task, stop_task, task_snapshot,
)

APP_DEST = Path(os.environ.get("NARUTO_APP_DEST", Path(__file__).resolve().parent.parent))
DATA = Path(os.environ.get("NARUTO_DATA_DIR", "/var/apps/naruto-daily/var"))
PANEL_DIR = Path(__file__).resolve().parent
PORT = int(os.environ.get("NARUTO_PANEL_PORT", "18765"))
def allow_lan():
    try:
        with open(DATA / "network.json", encoding="utf-8") as handle:
            return bool(json.load(handle).get("allow_lan", True))
    except Exception:
        return True


# port 形态入口：浏览器直连 NAS LAN IP，必须默认绑 0.0.0.0（三月七壳同行为）；
# 面板设置里显式关 LAN（network.json allow_lan=false）才回 127.0.0.1。
BIND = os.environ.get("NARUTO_BIND") or ("0.0.0.0" if allow_lan() else "127.0.0.1")
PASSWORD = os.environ.get("NARUTO_PANEL_PASSWORD", "")
USERNAME = os.environ.get("NARUTO_PANEL_USER", "narutodaily")
MIRROR = os.environ.get("NARUTO_MIRROR", "cn")

SRC = DATA / "src"
VENV = SRC / ".venv"
LOGS = DATA / "logs"
RUNS = LOGS / "runs"
CDP_INPUT_LOG = LOGS / "cdp-input.log"  # 0.1.15：人工导航审计（只记坐标/时间，不记页面内容）
# 二维码只落 private/（0700，取证红线：码不落公共日志/证据目录）
PRIVATE = DATA / "private"
QR_FILE = PRIVATE / "qrcode_login.png"
QR_VALID = QR_FILE.with_name(QR_FILE.name + ".valid")
BROWSER = DATA / "browser"
CONFIG = DATA / "config.yaml"
INSTALL_STATE = DATA / "install_state.json"
INSTALL_LOG = DATA / "install.log"
TASK_STATE = DATA / "task_state.json"
SCHEDULE = DATA / "schedule.json"
SCHEDULE_STATE = DATA / "schedule_state.json"
RUNTIME = DATA / "runtime"
PYTHON_DIR = DATA / "python"

COOKIE_NAME = "m7a_session"
SETTINGS_FILE = DATA / "settings.json"
PASSWORD_FILE = DATA / "panel_password"


def ensure_initial_password():
    try:
        if PASSWORD_FILE.exists() and PASSWORD_FILE.read_text(encoding="utf-8").strip():
            return
    except Exception:
        pass
    if PASSWORD:
        return
    password = "naruto-" + secrets.token_hex(4)
    PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
    PASSWORD_FILE.write_text(password, encoding="utf-8")
    os.chmod(PASSWORD_FILE, 0o600)
    note = DATA / "initial_password.txt"
    note.write_text("首次登录密码：%s\n登录后请在设置里修改。\n" % password, encoding="utf-8")
    os.chmod(note, 0o600)
    append_log("[security] initial password generated, see initial_password.txt")


def current_password():
    try:
        saved = PASSWORD_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except Exception:
        pass
    if PASSWORD:
        try:
            PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
            PASSWORD_FILE.write_text(PASSWORD, encoding="utf-8")
            os.chmod(PASSWORD_FILE, 0o600)
        except Exception:
            pass
    return PASSWORD


def session_token():
    return hmac.new(current_password().encode("utf-8"), b"narutodaily-v1", hashlib.sha256).hexdigest()


def load_settings():
    data = read_json(SETTINGS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("mirror", MIRROR)
    data.setdefault("channel", "stable")
    return data


MAX_LOG_LINES = 500

INDEX_MIRROR = {
    "cn": "https://mirrors.aliyun.com/pypi/simple/",
    "global": "https://pypi.org/simple",
}
PYTHON_MIRROR = "https://registry.npmmirror.com/-/binary/python-build-standalone"
TASK_NAME = {tid: name for tid, name, _ in TASKS}
# 诊断任务（默认关、不进调度）：必须人工显式触发一次；不带标志时仍走原 fail-closed 路径。
DIAGNOSTIC_NAME = {tid: name for tid, name, _ in DIAGNOSTIC_TASKS}
# 诊断任务在 runner 上走 game 分支 + 显式标志；普通任务一律不带标志。
RUN_NAME = {**TASK_NAME, **DIAGNOSTIC_NAME}

INSTANCE_TYPES = ["拟造花萼（金）", "拟造花萼（赤）", "凝滞虚影", "侵蚀隧洞", "饰品提取"]
FORM_FIELDS = [
    {"key": "power_enable", "label": "清体力总开关", "type": "bool"},
    {"key": "instance_type", "label": "默认副本", "type": "select", "options": INSTANCE_TYPES},
    {"key": "use_reserved_trailblaze_power", "label": "使用后备开拓力", "type": "bool"},
    {"key": "use_fuel", "label": "使用燃料", "type": "bool"},
    {"key": "echo_of_war_enable", "label": "优先打历战余响", "type": "bool"},
    {"key": "notify_pushplus_enable", "label": "PushPlus 推送", "type": "bool"},
    {"key": "notify_pushplus_token", "label": "PushPlus Token", "type": "text"},
    {"key": "notify_pushdeer_enable", "label": "PushDeer 推送", "type": "bool"},
    {"key": "notify_pushdeer_token", "label": "PushDeer Token", "type": "text"},
]
TEAM_KEYS = [
    ("forgottenhall_team1", "混沌回忆一队"),
    ("forgottenhall_team2", "混沌回忆二队"),
    ("purefiction_team1", "虚构叙事一队"),
    ("purefiction_team2", "虚构叙事二队"),
    ("apocalyptic_team1", "末日幻影一队"),
    ("apocalyptic_team2", "末日幻影二队"),
]


# ---------------------------------------------------------------- util


def now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def append_log(text):
    DATA.mkdir(parents=True, exist_ok=True)
    with INSTALL_LOG.open("a", encoding="utf-8") as handle:
        handle.write(text + "\n")


def tail_lines(path, count):
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        return list(deque(handle, maxlen=count))


def fmt_ts(ts):
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""



def invalidate_qr():
    """作废旧码（先删有效标记，再删码图）；返回是否确认失效。"""
    ok = True
    try:
        QR_VALID.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
        try:
            QR_VALID.write_bytes(b"")
        except OSError:
            pass
    try:
        QR_FILE.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
    try:
        if QR_VALID.exists() or QR_VALID.is_symlink() or QR_FILE.exists() or QR_FILE.is_symlink():
            ok = False
    except OSError:
        ok = False
    return ok



# ---------------------------------------------------------------- install














ARM64_BROWSER_VERSIONS = ("158.0.8127.107", "153.0.8001.0")
















# ---------------------------------------------------------------- task











GAME_PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")
GAME_AUTH_CONSENT_VERSION = "game-login-v1"


def active_start_profile_dir():
    """runner / panel 共用的实际 START profile 路径（环境变量优先）。"""
    value = os.environ.get("NARUTO_PROFILE_DIR")
    return Path(value) if value else DATA / "private" / "profiles" / "s2-webpc-6"


def _game_auth_path():
    return DATA / "game_login_auth.json"


def _game_state_path():
    return DATA / "game_login_state.json"


_WRITE_LOCK = threading.Lock()
_REQUEST_LOG_PATH = DATA / "write_requests.json"

# 幂等记录锁只保护 write_requests.json；真正的长动作按 action 串行，避免并发同 id 请求被卡住。
_ACTION_LOCKS: dict[str, threading.Lock] = {}
_ACTION_LOCKS_GUARD = threading.Lock()


def _action_lock(action: str) -> threading.Lock:
    with _ACTION_LOCKS_GUARD:
        lock = _ACTION_LOCKS.get(action)
        if lock is None:
            lock = threading.Lock()
            _ACTION_LOCKS[action] = lock
        return lock





def _json_body(body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}





def record_request_result(request_id, result, status=200):
    with _WRITE_LOCK:
        log = _request_log()
        item = log.get(request_id)
        if isinstance(item, dict):
            item.update({"state": "done", "status": status, "body": result})
            _save_request_log(log)


def _default_game_state():
    return {
        "authenticated": False,
        "next_entry_requires_reverify": False,
        "checked_at": None,
        "main_screen_confirmed_by": None,
        "reason": None,
    }


def load_game_state():
    state = _default_game_state()
    raw = read_json(_game_state_path(), None)
    if isinstance(raw, dict):
        for key in state:
            if key in raw:
                state[key] = raw[key]
    return state


def _write_game_state(state):
    path = _game_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def clear_game_login_state():
    state = load_game_state()
    state.update({
        "authenticated": False,
        "next_entry_requires_reverify": True,
        "checked_at": now_text(),
        "main_screen_confirmed_by": None,
        "reason": "cleared_local_game_confirmation",
    })
    _write_game_state(state)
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
    data = _default_game_auth()
    raw = read_json(_game_auth_path(), None)
    if isinstance(raw, dict):
        for key in data:
            if key in raw:
                data[key] = raw[key]
    if data.get("preferred_platform") not in GAME_PLATFORMS:
        data["preferred_platform"] = None
    if data.get("authorized_platform") not in GAME_PLATFORMS:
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
    path = _game_auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def set_preferred_platform(platform):
    if platform not in GAME_PLATFORMS:
        return False, "非法平台"
    data = load_game_auth()
    data["preferred_platform"] = platform
    if data.get("authorized_platform") != platform or not data.get("click_authorized"):
        data["click_authorized"] = False
        data["authorized_platform"] = None
        data["consent_version"] = None
        data["authorized_at"] = None
    _write_game_auth(data)
    return True, None


def authorize_game_click(platform, agree_protocol):
    if platform not in GAME_PLATFORMS:
        return False, "非法平台"
    if agree_protocol is not True:
        return False, "未明确确认协议授权"
    data = load_game_auth()
    data.update({
        "preferred_platform": platform,
        "click_authorized": True,
        "authorized_platform": platform,
        "consent_version": GAME_AUTH_CONSENT_VERSION,
        "authorized_at": now_text(),
    })
    _write_game_auth(data)
    return True, None


def revoke_game_click():
    data = load_game_auth()
    data.update({
        "click_authorized": False,
        "authorized_platform": None,
        "consent_version": None,
        "authorized_at": None,
    })
    _write_game_auth(data)
    return True, None


def game_login_can_click(platform):
    data = load_game_auth()
    return (platform in GAME_PLATFORMS
            and data.get("click_authorized") is True
            and data.get("preferred_platform") == platform
            and data.get("authorized_platform") == platform)


def _profile_has_login():
    profile = active_start_profile_dir()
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


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def clean_lines(path, count):
    return [ANSI_RE.sub("", line) for line in tail_lines(path, count)]


START_SESSION_PATH = DATA / "start_session_state.json"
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
    raw = read_json(START_SESSION_PATH, None)
    if isinstance(raw, dict) and raw.get("status") in START_STATUS_TEXT:
        for key in state:
            if key in raw:
                state[key] = raw[key]
    return state


def account_state():
    profile = active_start_profile_dir()
    auth = load_game_auth()
    game_state = load_game_state()
    session = load_start_session()
    task = task_snapshot()
    active = task.get("status") == "running"
    run = latest_run() or {}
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
    blocked_reason = run_blocked_reason(run)
    if blocked_reason is None and next_action(game_state.get("reason")):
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
            "next_action": next_action(blocked_reason),
            "manual_hint": (next_action(blocked_reason) or {}).get("hint"),
        },
    }


def account_relogin():
    if not installed():
        return False, "资源还没装好"
    stop_task()
    if not invalidate_qr():
        return False, "旧二维码未能作废"
    profile = active_start_profile_dir()
    if profile.exists() or profile.is_symlink():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = DATA / ("profile.bak." + stamp)
        try:
            profile.rename(backup)
        except OSError as exc:
            return False, "旧登录态备份失败：%s" % exc
    try:
        profile.mkdir(parents=True, exist_ok=True)
        os.chmod(profile, 0o700)
    except OSError as exc:
        return False, "登录目录准备失败：%s" % exc
    return start_task("login")


def account_clear():
    stop_task()
    if not invalidate_qr():
        return False, "旧二维码未能作废"
    # 换了 START 账号：本机游戏登录确认必须同步作废，不能继续显示旧的游戏已登录。
    clear_game_login_state()
    try:
        (DATA / "start_session_state.json").unlink(missing_ok=True)
    except OSError:
        pass
    profile = active_start_profile_dir()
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


CHARACTER_NAMES = SRC / "assets/config/character_names.json" if SRC.is_dir() else None
ACCOUNTS = DATA / "accounts"


def character_names():
    data = read_json(CHARACTER_NAMES, {})
    return data if isinstance(data, dict) else {}


def list_accounts():
    if not ACCOUNTS.is_dir():
        return []
    return sorted(p.name for p in ACCOUNTS.iterdir() if p.is_dir())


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
    shutil.copytree(source, dest, ignore=_profile_ignore, symlinks=True)


def save_account(name):
    if not _profile_has_login():
        return False, "当前没有登录态，先扫码登录再保存"
    safe = re.sub(r"[^\w\u4e00-\u9fff-]", "_", (name or "").strip())
    if not safe:
        return False, "名字不能为空"
    dest = ACCOUNTS / safe
    ACCOUNTS.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    _copy_profile(BROWSER, dest)
    return True, None


def _relink_profile():
    profile = SRC / "3rdparty/WebBrowser/UserProfile" if SRC.is_dir() else None
    if profile is None:
        return
    try:
        if profile.is_symlink() or profile.exists():
            if profile.is_symlink() or profile.is_file():
                profile.unlink()
            else:
                shutil.rmtree(profile, ignore_errors=True)
        if os.name == "posix":
            os.symlink(BROWSER, profile)
    except Exception:
        pass


def switch_account(name):
    source = ACCOUNTS / (name or "")
    if not source.is_dir():
        return False, "存档不存在"
    stop_task()
    if not invalidate_qr():
        return False, "旧二维码未能作废"
    if BROWSER.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        BROWSER.rename(DATA / ("browser.bak." + stamp))
    shutil.copytree(source, BROWSER, ignore=_profile_ignore, symlinks=True)
    _relink_profile()
    return start_task("game")


def prelogin():
    return start_task("login")


def backup_data():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = DATA / ("backup-" + stamp)
    dest.mkdir(parents=True, exist_ok=True)
    if CONFIG.is_file():
        shutil.copy2(CONFIG, dest / "config.yaml")
    if LOGS.is_dir():
        shutil.copytree(LOGS, dest / "logs", ignore=shutil.ignore_patterns("runs"), dirs_exist_ok=True)
    return True, str(dest)


# ---------------------------------------------------------------- schedule

def load_schedule():
    data = read_json(SCHEDULE, None)
    if not isinstance(data, list):
        return [{"time": "04:00", "task": "main", "enabled": True}]
    return data


def scheduler_tick():
    if not installed():
        return
    schedule = load_schedule()
    state = read_json(SCHEDULE_STATE, {})
    now = datetime.now()
    minute_key = now.strftime("%Y-%m-%d %H:%M")
    changed = False
    for index, job in enumerate(schedule):
        if not isinstance(job, dict) or not job.get("enabled", True):
            continue
        if str(job.get("time") or "") != now.strftime("%H:%M"):
            continue
        fire_key = "%s@%s" % (minute_key, index)
        if state.get(fire_key):
            continue
        ok, error = start_task(job.get("task"))
        state[fire_key] = "fired" if ok else ("skipped: %s" % error)
        changed = True
    if changed:
        today = now.strftime("%Y-%m-%d")
        write_json(SCHEDULE_STATE, {k: v for k, v in state.items() if k[:10] >= today})


def scheduler_tick_locked():
    lock_path = DATA / "scheduler.lock"
    try:
        import fcntl
        with open(lock_path, "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            scheduler_tick()
    except BlockingIOError:
        return
    except Exception:
        try:
            scheduler_tick()
        except Exception:
            pass


def scheduler_loop():
    while True:
        try:
            poll_task()
        except Exception as exc:
            print("poll error:", exc, flush=True)
        try:
            scheduler_tick_locked()
        except Exception as exc:
            print("schedule error:", exc, flush=True)
        time.sleep(15)


# ---------------------------------------------------------------- config

def read_config_text():
    try:
        return CONFIG.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def scalar_pattern(key):
    return re.compile(r"^(" + re.escape(key) + r":)[ \t]*(.*)$", re.M)


def get_scalar(text, key, default=None):
    match = scalar_pattern(key).search(text)
    if not match:
        return default
    raw = match.group(2).strip()
    if raw and raw[0] in "\"'":
        quote = raw[0]
        end = raw.find(quote, 1)
        return raw[1:end] if end > 0 else raw[1:]
    return raw.split(" #", 1)[0].strip()


def yaml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def set_scalar(text, key, value):
    pattern = scalar_pattern(key)
    replacement = yaml_value(value)
    if pattern.search(text):
        return pattern.sub(lambda m: "%s %s" % (m.group(1), replacement), text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "%s: %s\n" % (key, replacement)


def parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _key_line_index(lines, key):
    for index, line in enumerate(lines):
        if re.match(r"^" + re.escape(key) + r":", line):
            return index
    return -1


def _block_end(lines, start):
    last = start
    index = start + 1
    while index < len(lines):
        line = lines[index]
        if line.strip() == "":
            probe = index + 1
            while probe < len(lines) and lines[probe].strip() == "":
                probe += 1
            if probe < len(lines) and lines[probe].startswith((" ", "\t", "-")):
                index = probe
                continue
            break
        if line.startswith((" ", "\t", "-")):
            last = index
            index += 1
            continue
        break
    return last + 1


def get_team(text, key):
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index < 0:
        return []
    rest = lines[index][lines[index].find(":") + 1:]
    inline = rest.split("#", 1)[0].strip()
    value = None
    if inline and inline not in ("[]", "null", "~"):
        try:
            value = __import__("ast").literal_eval(inline)
        except Exception:
            return []
    else:
        end = _block_end(lines, index)
        block = [line.strip() for line in lines[index + 1:end] if line.strip()]
        parsed = []
        cursor = 0
        while cursor < len(block):
            item = block[cursor]
            if not item.startswith("- "):
                cursor += 1
                continue
            content = item[2:].strip()
            if content.startswith("- "):
                name = content[2:].strip()
                count = 0
                if cursor + 1 < len(block) and re.match(r"^- -?\d+$", block[cursor + 1]):
                    try:
                        count = int(block[cursor + 1][2:].strip())
                    except Exception:
                        count = 0
                    cursor += 1
                parsed.append([name, count])
            else:
                try:
                    v = __import__("ast").literal_eval(content)
                    if isinstance(v, (list, tuple)) and len(v) >= 2:
                        parsed.append([str(v[0]), int(v[1]) if isinstance(v[1], int) else 0])
                except Exception:
                    pass
            cursor += 1
        value = parsed
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            result.append([str(item[0]), int(item[1]) if isinstance(item[1], int) else 0])
    return result


def set_team(text, key, team):
    cleaned = []
    for item in team[:4]:
        name = str(item[0]).strip() if item else ""
        count = int(item[1]) if len(item) > 1 and str(item[1]).strip() not in ("", "-") else 0
        if name:
            cleaned.append([name, count])
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    new_block = ["  - " + repr(item) for item in cleaned] or ["  []"]
    if index < 0:
        lines.append(key + ":")
        lines.extend(new_block)
        return "\n".join(lines) + "\n"
    head = lines[index]
    colon = head.find(":")
    comment = ""
    rest = head[colon + 1:]
    if "#" in rest:
        comment = "  " + rest[rest.find("#"):].strip()
    lines[index:_block_end(lines, index)] = [head[:colon + 1] + comment] + new_block
    return "\n".join(lines) + "\n"


def config_form():
    text = read_config_text()
    scalars = {}
    for field in FORM_FIELDS:
        if field["type"] == "bool":
            scalars[field["key"]] = parse_bool(get_scalar(text, field["key"]))
        else:
            scalars[field["key"]] = get_scalar(text, field["key"], "")
    teams = {key: get_team(text, key) for key, _ in TEAM_KEYS}
    return {"scalars": scalars, "teams": teams}


def backup_config():
    if CONFIG.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            CONFIG.with_name(CONFIG.name + ".bak." + stamp).write_bytes(CONFIG.read_bytes())
        except Exception:
            pass


SCHEMA_RUNTIME = DATA / "schema.json"
SCHEMA_FILE = SCHEMA_RUNTIME if SCHEMA_RUNTIME.exists() else PANEL_DIR / "schema.json"
_schema_cache = None


def schema_file():
    return SCHEMA_RUNTIME if SCHEMA_RUNTIME.exists() else SCHEMA_FILE


def regenerate_schema():
    gen = PANEL_DIR / "gen_schema_runtime.py"
    if not gen.exists():
        return False
    env = build_env({"NARUTO_SRC": str(SRC), "NARUTO_SCHEMA_OUT": str(SCHEMA_RUNTIME)})
    subprocess.run([str(py_exe()), str(gen)], cwd=str(PANEL_DIR), env=env, timeout=180,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    global _schema_cache
    _schema_cache = read_json(SCHEMA_RUNTIME, _schema_cache or {"pages": []})
    return True


def load_schema():
    global _schema_cache
    if _schema_cache is None:
        _schema_cache = read_json(schema_file(), {"pages": []})
    return _schema_cache


def schema_types():
    types = {}
    for page in load_schema().get("pages", []):
        for group in page.get("groups", []):
            for field in group.get("fields", []):
                types[field["key"]] = field["type"]
    return types


def get_block_value(text, key):
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index < 0:
        return None
    inline = lines[index][lines[index].find(":") + 1:].split("#", 1)[0].strip()
    if inline and inline not in ("[]", "{}", "null", "~"):
        try:
            return __import__("ast").literal_eval(inline)
        except Exception:
            return inline
    end = _block_end(lines, index)
    block = "\n".join(lines[index + 1:end]).strip()
    if not block:
        return None
    try:
        return __import__("ast").literal_eval(block)
    except Exception:
        return None


def get_value(text, key, ftype):
    if "." in key:
        base, sub = key.split(".", 1)
        obj = get_block_value(text, base)
        return obj.get(sub, "") if isinstance(obj, dict) else ""
    if ftype == "team":
        return get_team(text, key)
    if ftype == "kv_select":
        try:
            import yaml
            data = yaml.safe_load(text) or {}
            value = data.get(key)
            return value if isinstance(value, dict) else None
        except Exception:
            return None
    if ftype in ("power_plan", "kv", "kv_number", "friend_list", "team_list", "template", "channels"):
        return get_block_value(text, key)
    raw = get_scalar(text, key)
    if ftype == "switch":
        return parse_bool(raw)
    if ftype == "number":
        try:
            return int(raw)
        except Exception:
            try:
                return float(raw)
            except Exception:
                return 0
    return raw if raw is not None else ""


def set_json_value(text, key, value):
    payload = json.dumps(value, ensure_ascii=False)
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index >= 0:
        end = _block_end(lines, index)
        lines[index:end] = ["%s: %s" % (key, payload)]
        return "\n".join(lines) + "\n"
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "%s: %s\n" % (key, payload)


def set_value(text, key, ftype, value):
    if "." in key:
        base, sub = key.split(".", 1)
        obj = get_block_value(text, base)
        if not isinstance(obj, dict):
            obj = {}
        obj[sub] = value
        return set_json_value(text, base, obj)
    if ftype == "team":
        return set_team(text, key, value if isinstance(value, list) else [])
    if ftype in ("power_plan", "kv", "kv_number", "friend_list", "team_list", "template", "channels", "kv_select"):
        return set_json_value(text, key, value)
    if ftype == "switch":
        return set_scalar(text, key, bool(value))
    if ftype == "number":
        try:
            return set_scalar(text, key, int(value))
        except Exception:
            return set_scalar(text, key, value)
    return set_scalar(text, key, "" if value is None else str(value))


def apply_values(payload):
    text = read_config_text()
    if not text:
        return False, "config.yaml 还没生成"
    types = schema_types()
    values = payload.get("values") or {}
    for key, value in values.items():
        ftype = types.get(key)
        if not ftype:
            continue
        text = set_value(text, key, ftype, value)
    backup_config()
    try:
        import yaml
        yaml.safe_load(text)
    except ImportError:
        pass
    except Exception as exc:
        return False, "配置格式校验失败：%s" % exc
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, CONFIG)
    return True, None


def apply_config_form(payload):
    text = read_config_text()
    if not text:
        return False, "config.yaml 还没生成"
    scalars = payload.get("scalars") or {}
    for field in FORM_FIELDS:
        key = field["key"]
        if key not in scalars:
            continue
        value = scalars[key]
        if field["type"] == "bool":
            text = set_scalar(text, key, bool(value))
        elif field["type"] == "select":
            if value not in field["options"]:
                return False, "无效选项：%s" % key
            text = set_scalar(text, key, value)
        else:
            text = set_scalar(text, key, str(value))
    teams = payload.get("teams") or {}
    valid = {key for key, _ in TEAM_KEYS}
    for key, team in teams.items():
        if key in valid and isinstance(team, list):
            text = set_team(text, key, team)
    backup_config()
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, CONFIG)
    return True, None


def _read_exact(sock, count):
    buf = b""
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise ConnectionError("websocket closed")
        buf += chunk
    return buf


def _ws_connect(host, port, path):
    sock = socket.create_connection((host, port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    request = (
        "GET %s HTTP/1.1\r\nHost: %s:%s\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ) % (path, host, port, key)
    sock.sendall(request.encode())
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("handshake failed")
        response += chunk
    return sock


def _ws_send(sock, text):
    data = text.encode()
    header = bytearray([0x81])
    mask = os.urandom(4)
    length = len(data)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", length)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", length)
    header += mask
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    sock.sendall(bytes(header) + masked)


def _ws_recv(sock):
    payload = b""
    while True:
        head = _read_exact(sock, 2)
        fin = head[0] & 0x80
        opcode = head[0] & 0x0F
        masked = head[1] & 0x80
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", _read_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack(">Q", _read_exact(sock, 8))[0]
        mask = _read_exact(sock, 4) if masked else None
        data = _read_exact(sock, length)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise ConnectionError("closed")
        if opcode == 0x9:
            continue
        payload += data
        if fin:
            return payload


def _debug_port():
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    for pid_dir in proc.iterdir():
        if not pid_dir.name.isdigit():
            continue
        try:
            raw = (pid_dir / "cmdline").read_bytes().decode("utf-8", "replace")
        except Exception:
            continue
        if "naruto" not in raw:
            continue
        for arg in raw.split("\0"):
            if arg.startswith("--remote-debugging-port="):
                try:
                    return int(arg.split("=", 1)[1])
                except ValueError:
                    return None
    return None


def manual_nav_enabled() -> bool:
    """采集辅助·人工导航开关：默认关闭，仅采集期开启。

    开启方式（二取一）：
    - config.yaml 顶层键 `manual_nav: true`；
    - 环境变量 `NARUTO_MANUAL_NAV=1`（面板进程 env）。
    普通运行默认不可用；未开启时 /api/nav/click 一律 403。
    """
    if os.environ.get("NARUTO_MANUAL_NAV") == "1":
        return True
    try:
        raw = CONFIG.read_text(encoding="utf-8")
    except OSError:
        return False
    import re as _re

    for line in raw.splitlines():
        m = _re.match(r"^\s*manual_nav\s*:\s*(true|yes|1)\s*(#.*)?$", line.strip())
        if m:
            return True
    return False


def _nav_audit(x: int, y: int, result: str) -> None:
    """0.1.19：人工导航审计——每次 /api/nav/click 都写一行（含失败分支），只记坐标/结果。

    0.1.15 只在成功转发时写审计，403/400/503/502 全不留痕（故障无现场可查）。
    本函数各出口都调用：result=ok / 403_manual_nav_off / 400_bad_args /
    503_no_cdp / 502_no_target。红线：只记 ts、x、y、result（参数解析失败 x/y=-1），
    不记页面内容、URL、二维码值、账号密码（沿用不记码值纪律）。
    """
    LOGS.mkdir(parents=True, exist_ok=True)
    with CDP_INPUT_LOG.open("a", encoding="utf-8") as fh:
        fh.write("manual_click ts=%s x=%d y=%d source=manual result=%s\n" % (
            now_text(), int(x), int(y), result))


def collecting_active() -> bool:
    """0.1.17 采集互斥：DATA/collecting.lock 存在且 pid 存活 → 采集中。"""
    lock = DATA / "collecting.lock"
    if not lock.is_file():
        return False
    try:
        payload = json.loads(lock.read_text(encoding="utf-8"))
        pid = int(payload.get("pid") or 0)
    except (OSError, ValueError, TypeError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)  # 探活：进程存在才认采集中（残留锁不拦）
    except OSError:
        return False
    return True


def _ws_click(port: int, x: int, y: int) -> bool:
    """经 CDP 把一次鼠标点击转发到 start.qq.com 目标页（人工导航采集辅助）。

    只认 start.qq.com 的 page target（与 /api/live 同口径，防截/点错页）；
    mousePressed + mouseReleased 一次显式动作；不自动补点/连点。
    """
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=3) as resp:
            pages = json.loads(resp.read())
    except Exception:
        return False
    target = None
    for page in pages:
        if page.get("type") != "page" or not page.get("webSocketDebuggerUrl"):
            continue
        if "start.qq.com" in (page.get("url") or ""):
            target = page["webSocketDebuggerUrl"]
            break
    if not target:
        return False
    parsed = urlparse(target)
    sock = None
    try:
        sock = _ws_connect(parsed.hostname, parsed.port, parsed.path)
        params = {"type": "mousePressed", "x": int(x), "y": int(y), "button": "left", "clickCount": 1}
        _ws_send(sock, json.dumps({"id": 1, "method": "Input.dispatchMouseEvent", "params": params}))
        for _ in range(10):
            message = json.loads(_ws_recv(sock))
            if message.get("id") == 1:
                break
        params2 = {"type": "mouseReleased", "x": int(x), "y": int(y), "button": "left", "clickCount": 1}
        _ws_send(sock, json.dumps({"id": 2, "method": "Input.dispatchMouseEvent", "params": params2}))
        for _ in range(10):
            message = json.loads(_ws_recv(sock))
            if message.get("id") == 2:
                break
        return True
    except Exception:
        return False
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass


def cdp_screenshot():
    port = _debug_port()
    if not port:
        return None
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=3) as resp:
            pages = json.loads(resp.read())
    except Exception:
        return None
    target = None
    pages_info = []
    for page in pages:
        if page.get("type") != "page" or not page.get("webSocketDebuggerUrl"):
            continue
        url = page.get("url") or ""
        pages_info.append(url)
        # 0.1.14：只截 START 云游戏页（start.qq.com），绝不截 Chromium 新标签页/其他页面
        if "start.qq.com" in url:
            target = page["webSocketDebuggerUrl"]
            break
    append_log("[live] CDP targets=%d 命中=%s（只认 start.qq.com）" % (
        len(pages_info), "yes" if target else "no"))
    if not target:
        return None
    parsed = urlparse(target)
    sock = None
    try:
        sock = _ws_connect(parsed.hostname, parsed.port, parsed.path)
        _ws_send(sock, json.dumps({"id": 1, "method": "Page.captureScreenshot",
                                   "params": {"format": "jpeg", "quality": 60}}))
        for _ in range(20):
            message = json.loads(_ws_recv(sock))
            if message.get("id") == 1:
                data = (message.get("result") or {}).get("data")
                return base64.b64decode(data) if data else None
    except Exception:
        return None
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass
    return None


def panel_version():
    try:
        value = (PANEL_DIR / "VERSION").read_text(encoding="utf-8").strip()
        if value:
            return value
    except Exception:
        pass
    for manifest in (Path(__file__).resolve().parents[1] / "manifest", Path("/var/apps/naruto-daily/manifest")):
        try:
            match = re.search(r"^version\s*=\s*(\S+)", manifest.read_text(encoding="utf-8"), re.M)
            if match:
                return match.group(1)
        except Exception:
            continue
    return "1.0.45"


def overview_reading(text, key):
    match = re.search(
        r"^%s:\s*(?:#.*)?\n\s+value:\s*([^\s#]+)\s*\n\s+timestamp:\s*([^\s#]+)" % re.escape(key),
        text, re.M)
    if not match:
        return None
    try:
        return {"value": float(match.group(1)), "timestamp": float(match.group(2))}
    except ValueError:
        return None


def _version_key(value):
    return tuple(int(part) for part in re.findall(r"\d+", str(value or "")))


ENGINE_REPO = "xfengyin/m7a-naruto-fnos"  # 火影二次开发仓：引擎/FPK 均随本仓发版（基座 Nosafari/March7thAssistant-fnos 仅作版权归属）
FPK_ASSET_NAME = "com.naruto.daily.fpk"


def _valid_release_tag(tag):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag or ""))


def _is_github_release_url(url, repo, tag):
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and parsed.path == "/%s/releases/tag/%s" % (repo, quote(tag, safe=""))
    )


def _is_github_asset_url(url, repo, tag):
    parsed = urlparse(url)
    expected = "/%s/releases/download/%s/%s" % (repo, quote(tag, safe=""), FPK_ASSET_NAME)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and unquote(parsed.path) == unquote(expected)
    )


def _is_github_expanded_url(url, repo, tag):
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and parsed.path == "/%s/releases/expanded_assets/%s" % (repo, quote(tag, safe=""))
    )


UPDATE_TIMEOUT = 10


def _update_error_detail(exc):
    """只输出固定错误类别，不把 URL、响应正文或 token 带到面板。"""
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        if code == 403:
            body = ""
            try:
                body = exc.read(4096).decode("utf-8", "replace").lower()
            except Exception:
                pass
            try:
                remaining = str((exc.headers or {}).get("X-RateLimit-Remaining") or "")
            except Exception:
                remaining = ""
            if remaining == "0" or "rate limit" in body:
                return "API 限流（HTTP 403）"
        return "HTTP %s" % code
    if isinstance(exc, (urllib.error.URLError, TimeoutError, socket.timeout)):
        return "网络不可达"
    if isinstance(exc, (json.JSONDecodeError, ET.ParseError, ValueError)):
        return "响应格式异常"
    return "请求异常"


def _update_request(url, timeout=UPDATE_TIMEOUT):
    request = urllib.request.Request(url, headers={"User-Agent": "naruto-daily-fnos"})
    return urllib.request.urlopen(request, timeout=timeout)


def _release_from_api(repo):
    urls = (
        ("GitHub API", "https://api.github.com/repos/%s/releases/latest" % repo),
        ("备用镜像", "https://github.kotori.top/https://api.github.com/repos/%s/releases/latest" % repo),
    )
    errors = []
    for label, url in urls:
        try:
            with _update_request(url) as response:
                data = json.loads(response.read())
            if not isinstance(data, dict):
                raise ValueError("invalid release json")
            tag = str(data.get("tag_name") or "").strip()
            if not _valid_release_tag(tag):
                raise ValueError("missing tag_name")
            assets = data.get("assets") or []
            fpk = next((item for item in assets if item.get("name") == FPK_ASSET_NAME), None)
            asset_url = (fpk or {}).get("browser_download_url") or ""
            if not _is_github_asset_url(asset_url, repo, tag):
                asset_url = ""
            return {
                "tag": tag,
                "release_url": "https://github.com/%s/releases/tag/%s" % (repo, quote(tag, safe="")),
                "notes": data.get("body") or "",
                "asset_url": asset_url,
                "asset_name": FPK_ASSET_NAME if asset_url else "",
                "source": label,
            }, errors
        except Exception as exc:
            errors.append("%s：%s" % (label, _update_error_detail(exc)))
    return None, errors


def _release_from_html(repo):
    latest_url = "https://github.com/%s/releases/latest" % repo
    try:
        with _update_request(latest_url) as response:
            final_url = response.geturl() or latest_url
            response.read()
        match = re.search(r"/releases/tag/([^/?#]+)", urlparse(final_url).path)
        if not match:
            raise ValueError("missing release tag")
        tag = unquote(match.group(1))
        if not _valid_release_tag(tag) or not _is_github_release_url(final_url, repo, tag):
            raise ValueError("untrusted release redirect")
        release_url = "https://github.com/%s/releases/tag/%s" % (repo, quote(tag, safe=""))
        asset_url = ""
        asset_name = ""
        errors = []
        expanded_url = "https://github.com/%s/releases/expanded_assets/%s" % (
            repo, quote(tag, safe=""))
        try:
            with _update_request(expanded_url) as response:
                final_expanded = response.geturl() or expanded_url
                page = response.read().decode("utf-8", "replace")
            if not _is_github_expanded_url(final_expanded, repo, tag):
                raise ValueError("untrusted expanded assets redirect")
        except Exception as exc:
            page = ""
            errors.append("Releases 网页资产：%s" % _update_error_detail(exc))
        if page:
            for href in re.findall(r'href="([^"]+)"', page):
                href = html.unescape(href)
                candidate = urljoin("https://github.com/", href)
                if _is_github_asset_url(candidate, repo, tag):
                    asset_url = candidate
                    asset_name = FPK_ASSET_NAME
                    break
            if not asset_url:
                errors.append("Releases 网页资产：未找到本仓 FPK 链接")
        return {
            "tag": tag,
            "release_url": release_url,
            "notes": "",
            "asset_url": asset_url,
            "asset_name": asset_name,
            "source": "GitHub Releases HTML",
        }, errors
    except Exception as exc:
        return None, ["Releases 网页：%s" % _update_error_detail(exc)]


def _release_from_atom(repo):
    url = "https://github.com/%s/releases.atom" % repo
    try:
        with _update_request(url) as response:
            root = ET.fromstring(response.read())
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            raise ValueError("missing release entry")
        tag = ""
        release_url = ""
        for link in entry.findall("atom:link", ns):
            href = link.get("href") or ""
            match = re.search(r"/releases/tag/([^/?#]+)", urlparse(href).path)
            if match:
                candidate = unquote(match.group(1))
                if not _valid_release_tag(candidate) or not _is_github_release_url(href, repo, candidate):
                    continue
                tag = candidate
                release_url = "https://github.com/%s/releases/tag/%s" % (
                    repo, quote(tag, safe=""))
                break
        if not tag:
            raise ValueError("missing release tag")
        notes = entry.findtext("atom:content", default="", namespaces=ns) or ""
        return {
            "tag": tag,
            "release_url": release_url,
            "notes": html.unescape(notes),
            "asset_url": "",
            "asset_name": "",
            "source": "GitHub Releases Atom",
        }, []
    except Exception as exc:
        return None, ["Releases Atom：%s" % _update_error_detail(exc)]


def _release_info(repo):
    info, errors = _release_from_api(repo)
    if info:
        return info, errors
    html_info, html_errors = _release_from_html(repo)
    errors.extend(html_errors)
    if html_info:
        return html_info, errors
    atom_info, atom_errors = _release_from_atom(repo)
    errors.extend(atom_errors)
    return atom_info, errors


def _update_failure_message(errors):
    detail = "；".join(errors)
    return "无法访问 GitHub Releases" + ("：" + detail if detail else "")


def github_update():
    info, _ = _release_info(ENGINE_REPO)
    if not info:
        return None
    return {"latest": info["tag"], "url": info["release_url"], "notes": info["notes"]}


def check_update():
    current = str((latest_run() or {}).get("version") or "").strip()
    info, errors = _release_info(ENGINE_REPO)
    if info:
        latest = info["tag"]
        if current and _version_key(latest) <= _version_key(current):
            return {"ok": True, "up_to_date": True, "current": current, "latest": current, "source": "GitHub"}
        return {"ok": True, "up_to_date": False, "current": current, "latest": latest,
                "url": info["release_url"], "notes": info["notes"], "source": "GitHub"}
    return {"ok": False, "error": _update_failure_message(errors), "current": current}


def weekly_status(text):
    now = datetime.now()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    start = monday.timestamp()

    def number(key):
        try:
            return float(get_scalar(text, key) or 0)
        except Exception:
            return 0.0

    def enabled(key):
        return parse_bool(get_scalar(text, key))

    items = [
        (enabled("echo_of_war_enable"), number("echo_of_war_timestamp")),
        (enabled("currencywars_enable"), number("currencywars_timestamp")),
        (enabled("weekly_divergent_enable"), number("weekly_divergent_timestamp")),
        (any(enabled(k) for k in ("forgottenhall_enable", "purefiction_enable", "apocalyptic_enable")),
         max(number("forgottenhall_timestamp"), number("purefiction_timestamp"), number("apocalyptic_timestamp"))),
    ]
    active = [(on, ts) for on, ts in items if on]
    done = sum(1 for _, ts in active if ts >= start)
    return {"done": done, "total": len(active), "week_start": start}


def uninstall_all(dry_run=True):
    names = ["src", "python", "browser", "ocr", "logs", "config.yaml", "accounts",
             "update", "schema.json", "install_state.json", "task_state.json",
             "schedule_state.json", "schedule.json", "panel.log", "scheduler.log"]
    targets = []
    for name in names:
        path = DATA / name
        if path.exists() or path.is_symlink():
            targets.append(path)
    targets.extend(DATA.glob("backup-*"))
    targets.extend(DATA.glob("config.yaml.bak*"))
    if dry_run:
        return {"ok": True, "dry_run": True, "items": [str(path) for path in targets]}
    try:
        stop_task()
    except Exception:
        pass
    invalidate_qr()
    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        lines = [line for line in (result.stdout or "").splitlines() if "panel/scheduler.py" not in line]
        subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, timeout=10)
    except Exception:
        pass
    removed = []
    for path in targets:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed.append(str(path))
        except Exception:
            continue
    return {"ok": True, "removed": removed}


FPK_REPO = ENGINE_REPO  # 本仓发版 FPK（基座版权归属见 LICENSE）


def client_release():
    info, _ = _release_info(FPK_REPO)
    if not info:
        return None
    return {
        "tag": info["tag"],
        "url": info["asset_url"],
        "name": info["asset_name"],
        "notes": info["notes"],
    }


def check_client_update():
    current = panel_version()
    info, errors = _release_info(FPK_REPO)
    if not info:
        return {"ok": False, "error": _update_failure_message(errors), "current": current}
    latest = info["tag"].lstrip("v")
    if _version_key(latest) <= _version_key(current):
        return {"ok": True, "up_to_date": True, "current": current, "latest": current}
    if not info["asset_url"] or info["asset_name"] != FPK_ASSET_NAME:
        return {"ok": False, "error": "发现新版本 %s，但未找到本仓 FPK 下载地址" % latest,
                "current": current, "latest": latest}
    return {"ok": True, "up_to_date": False, "current": current, "latest": latest,
            "url": info["asset_url"], "name": info["asset_name"], "notes": info["notes"]}


def download_client_update():
    info = check_client_update()
    if not info.get("ok"):
        return False, info.get("error") or "检查更新失败"
    if info.get("up_to_date"):
        return False, "已经是最新版本"
    if not info.get("url"):
        return False, "没有找到 FPK 下载地址"
    target_dir = DATA / "updates"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / (info["name"] or ("naruto-daily-" + info["latest"] + ".fpk"))
    with urllib.request.urlopen(info["url"], timeout=120) as response, target.open("wb") as out:
        shutil.copyfileobj(response, out)
    return True, str(target)


def channel_catalog_data():
    text = read_config_text()
    added = get_value(text, "notification_added_channels", "channels") or []
    try:
        if str(SRC) not in sys.path:
            sys.path.insert(0, str(SRC))
        from module.channel_catalog import CHANNELS
    except Exception:
        return {"channels": [], "added": added}
    channels = []
    for channel in CHANNELS:
        if channel.id == "winotify":
            continue
        fields = []
        for field in channel.fields:
            fields.append({
                "key": field.key, "label": field.label, "kind": field.kind,
                "description": field.description, "required": field.required,
                "secret": field.secret, "choices": list(field.choices),
                "placeholder": field.placeholder, "value": get_value(text, field.key,
                    "switch" if field.kind == "switch" else ("number" if field.kind == "number" else "text")),
            })
        channels.append({
            "id": channel.id, "name": channel.name, "description": channel.description,
            "enable_key": channel.enable_key, "enable": get_value(text, channel.enable_key, "switch"),
            "fields": fields,
        })
    return {"channels": channels, "added": added}


WORKFLOWS = DATA / "workflows"


def list_workflows():
    items = []
    if WORKFLOWS.is_dir():
        for path in sorted(WORKFLOWS.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            items.append({
                "name": path.stem,
                "title": data.get("name") or path.stem,
                "steps": len(data.get("steps") or []),
                "mtime": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    return items


def gacha_overview():
    directory = DATA / "gacha"
    accounts = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            info = data.get("info") or {}
            records = data.get("list") or []
            uid = str(info.get("uid") or path.stem)
            five = sum(1 for row in records if str(row.get("rank_type")) == "5")
            times = [row.get("time") for row in records if row.get("time")]
            accounts.append({
                "uid": uid, "count": len(records), "five": five,
                "updated": info.get("updated") or (max(times) if times else ""),
            })
    return {"accounts": accounts}


def latest_run():
    if not RUNS.is_dir():
        return None
    active = read_json(RUNS / "active.json", None)
    if isinstance(active, dict):
        run_id = active.get("id") or active.get("run_id")
        if run_id:
            data = read_json(RUNS / (str(run_id) + ".json"), None)
            if isinstance(data, dict):
                return data
    files = [p for p in RUNS.glob("*.json") if p.name != "active.json"]
    if not files:
        return None
    newest = max(files, key=lambda p: p.stat().st_mtime)
    data = read_json(newest, None)
    return data if isinstance(data, dict) else None


def latest_log():
    # 0.1.13：runner 实时输出在 DATA/task.log（start_task 写），优先返回它——
    # 面板「等待输出…」根因是 latest_log 只扫 LOGS/ 与 SRC/logs，读不到 task.log。
    task_log = DATA / "task.log"
    if task_log.is_file():
        return task_log
    candidates = []
    for folder in (LOGS, SRC / "logs"):
        if folder.is_dir():
            candidates.extend(p for p in folder.glob("*.log") if p.is_file())
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------- http

TEMPLATES = PANEL_DIR / "templates"


# ---------------------------------------------------------------- GET 分派（阶段 3b / 清单 §2.4）
# 分发表 `_GET_ROUTES` / `_GET_NON_DISPATCH` 与 `_match_get` 已搬到 `panel_kit/http.py`（再导出见文件头）。

def get_healthz(page, path):
    page.send_text(200, "ok")
    return

def get_login(page, path):
    page.send_text(200, render_template("login.html", error=""), "text/html; charset=utf-8")
    return

def get_index(page, path):
    html = render_template(
        "index.html",
        tasks=json.dumps(TASKS, ensure_ascii=False),
        fields=json.dumps(FORM_FIELDS, ensure_ascii=False),
        teams=json.dumps(TEAM_KEYS, ensure_ascii=False),
    )
    page.send_text(200, html, "text/html; charset=utf-8")
    return

def get_assets_avatar_png(page, path):
    file = PANEL_DIR / "assets" / "avatar.png"
    if file.is_file():
        page.send_bytes(200, file.read_bytes(), "image/png")
    else:
        page.send_text(404, "not found")
    return

def get_assets_mascot_webp(page, path):
    file = PANEL_DIR / "assets" / "mascot.webp"
    if file.is_file():
        page.send_bytes(200, file.read_bytes(), "image/webp")
    else:
        page.send_text(404, "not found")
    return

def get_assets_poses(page, path):
    name = path.rsplit("/", 1)[-1]
    if re.match(r"^[a-z_]+\.webp$", name):
        file = PANEL_DIR / "assets" / "poses" / name
        if file.is_file():
            page.send_bytes(200, file.read_bytes(), "image/webp")
            return
    page.send_text(404, "not found")
    return

def get_api_status(page, path):
    state = stale_install_check()
    config_text = read_config_text()
    overview = {
        "power": overview_reading(config_text, "overview_power"),
        "daily": overview_reading(config_text, "overview_daily_activity"),
    }
    page.send_json(200, {
        "installed": installed(),
        "install": state,
        "task": task_snapshot(),
        "overview": overview,
        "weekly": weekly_status(config_text),
        "data_dir": str(DATA),
        "mirror": load_settings().get("mirror", MIRROR),
        "channel": load_settings().get("channel", "stable"),
        "source_label": state.get("source_label"),
        "password_set": bool(current_password()),
        "auth_enabled": bool(current_password()),
        "panel_version": panel_version(),
        "arch": platform.machine(),
        "collecting": collecting_active(),
        "source_version": (latest_run() or {}).get("version") or state.get("source_version") or "",
    })
    return

def get_api_settings(page, path):
    page.send_json(200, {
        "mirror": load_settings().get("mirror", MIRROR),
        "channel": load_settings().get("channel", "stable"),
        "password_set": bool(current_password()),
    })
    return

def get_api_schema(page, path):
    page.send_json(200, load_schema())
    return

def get_api_account(page, path):
    page.send_json(200, account_state())
    return

def get_api_characters(page, path):
    page.send_json(200, character_names())
    return

def get_api_accounts(page, path):
    page.send_json(200, {"accounts": list_accounts()})
    return

def get_api_backup(page, path):
    ok, result = backup_data()
    if ok:
        page.send_json(200, {"ok": True, "path": result})
    else:
        page.send_text(500, result)
    return

def get_api_run(page, path):
    run = latest_run()
    page.send_json(200, {"exists": run is not None, "run": run})
    return

def get_api_live(page, path):
    data = cdp_screenshot()
    if data:
        page.send_bytes(200, data, "image/jpeg")
    else:
        page.send_text(404, "no live view")
    return

def get_api_check_update(page, path):
    page.send_json(200, check_update())
    return

def get_api_client_update_check(page, path):
    page.send_json(200, check_client_update())
    return

def get_api_network(page, path):
    page.send_json(200, {"allow_lan": allow_lan()})
    return

def get_api_channels(page, path):
    page.send_json(200, channel_catalog_data())
    return

def get_api_workflows(page, path):
    page.send_json(200, {"workflows": list_workflows()})
    return

def get_api_workflow(page, path):
    name = (parse_qs(urlparse(page.path).query).get("name") or [""])[0]
    target = WORKFLOWS / (name + ".json")
    if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
        page.send_json(200, json.loads(target.read_text(encoding="utf-8")))
    else:
        page.send_text(404, "not found")
    return

def get_api_values(page, path):
    text = read_config_text()
    types = schema_types()
    values = {key: get_value(text, key, ftype) for key, ftype in types.items()}
    page.send_json(200, values)
    return

def get_api_install_log(page, path):
    query = parse_qs(urlparse(page.path).query)
    try:
        count = max(1, min(MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
    except ValueError:
        count = 200
    if INSTALL_LOG.is_file():
        page.send_text(200, "".join(clean_lines(INSTALL_LOG, count)))
    else:
        page.send_text(200, "")
    return

def get_api_tasks(page, path):
    page.send_json(200, TASKS)
    return

def get_api_tasks_diagnostics(page, path):
    page.send_json(200, [
        {"id": tid, "name": name, "desc": desc,
         "zero_click": True, "schedulable": False}
        for tid, name, desc in DIAGNOSTIC_TASKS
    ])
    return

def get_api_logs(page, path):
    query = parse_qs(urlparse(page.path).query)
    try:
        count = max(1, min(MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
    except ValueError:
        count = 200
    log_path = latest_log()
    if not log_path:
        page.send_text(200, "", headers={"X-Log-File": ""})
        return
    try:
        lines = clean_lines(log_path, count)
    except Exception as exc:
        page.send_text(500, "读取日志失败：%s" % exc)
        return
    page.send_text(200, "".join(lines).lstrip("\ufeff"), headers={"X-Log-File": log_path.name})
    return

def get_api_qrcode(page, path):
    qr = qr_display_path()
    if qr is not None:
        try:
            info = qr.stat()
        except OSError:
            qr = None
    if qr is not None:
        page.send_json(200, {"exists": True, "mtime": int(info.st_mtime), "mtime_text": fmt_ts(info.st_mtime)})
    else:
        page.send_json(200, {"exists": False})
    return

def get_api_qrcode_png(page, path):
    qr = qr_display_path()
    if qr is not None:
        try:
            data = qr.read_bytes()
        except OSError:
            data = None
        if data is not None:
            page.send_bytes(200, data, "image/png")
            return
    page.send_text(404, "not found")
    return

def get_api_config(page, path):
    if not CONFIG.is_file():
        page.send_text(404, "config.yaml 还没生成")
        return
    page.send_text(200, read_config_text())
    return

def get_api_form(page, path):
    page.send_json(200, config_form())
    return

def get_api_schedule(page, path):
    page.send_json(200, load_schedule())
    return

def get_logout(page, path):
    page.redirect("/login", cookie="%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % COOKIE_NAME)
    return

# ---------------------------------------------------------------- POST 分派（阶段 3b / 清单 §2.4）
# 分发表 `_POST_ROUTES` / `_POST_BY_PATH` 已搬到 `panel_kit/http.py`（再导出见文件头），此处只留处理函数。

def post_login(page, path, _body):
    body = page.read_body(8192) or ""
    password = (parse_qs(body).get("password") or [""])[0]
    expected = current_password()
    if not expected:
        page.redirect("/")
        return
    if hmac.compare_digest(password, expected):
        cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000" % (COOKIE_NAME, session_token())
        page.redirect("/?t=" + session_token(), cookie=cookie)
    else:
        page.send_text(401, render_template("login.html", error="密码不正确"), "text/html; charset=utf-8")
    return

def post_api_nav_click(page, path, body):
    if not manual_nav_enabled():
        _nav_audit(-1, -1, "403_manual_nav_off")
        page.send_json(403, {"ok": False, "error": "manual_nav 未开启（采集辅助默认关闭）"})
        return
    try:
        payload = json.loads(body or "{}")
        x = int(payload["x"])
        y = int(payload["y"])
    except (ValueError, KeyError, TypeError):
        _nav_audit(-1, -1, "400_bad_args")
        page.send_json(400, {"ok": False, "error": "参数非法：需要 {x, y} 整数像素坐标"})
        return
    if x < 0 or y < 0:
        _nav_audit(x, y, "400_bad_args")
        page.send_json(400, {"ok": False, "error": "参数非法：坐标不能为负"})
        return
    # 截图原始像素 → 游戏页 CSS 坐标：截图即整页 viewport（DPR=1），
    # 图片 naturalWidth 与游戏视口一致时坐标直接透传（前端已按比例换算）。
    port = _debug_port()
    if not port:
        _nav_audit(x, y, "503_no_cdp")
        page.send_json(503, {"ok": False, "error": "未找到引擎浏览器（CDP 端口）"})
        return
    if not _ws_click(port, x, y):
        _nav_audit(x, y, "502_no_target")
        page.send_json(502, {"ok": False, "error": "未找到 start.qq.com 页面或转发失败"})
        return
    _nav_audit(x, y, "ok")
    page.send_json(200, {"ok": True, "x": x, "y": y})
    return

def post_api_backup(page, path, body):
    ok, result = backup_data()
    if ok:
        page.send_json(200, {"ok": True, "path": result})
    else:
        page.send_text(500, result)
    return

def post_api_uninstall(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        payload = {}
    page.send_json(200, uninstall_all(dry_run=bool(payload.get("dry_run"))))
    return

def post_api_network(page, path, body):
    try:
        data = json.loads(body or "{}")
        allow = bool(data.get("allow_lan", True))
        (DATA / "network.json").write_text(json.dumps({"allow_lan": allow}, ensure_ascii=False), encoding="utf-8")
        page.send_json(200, {"ok": True, "allow_lan": allow, "restart": True})
    except Exception as exc:
        page.send_text(500, "保存失败：%s" % exc)
    return

def post_api_client_update_download(page, path, body):
    ok, result = download_client_update()
    if ok:
        page.send_json(200, {"ok": True, "path": result})
    else:
        page.send_text(409, result)
    return

def post_api_upload_banner(page, path, body):
    try:
        payload = json.loads(body or "{}")
        raw = str(payload.get("data") or "")
        if "," in raw:
            raw = raw.split(",", 1)[1]
        data = base64.b64decode(raw)
    except Exception:
        page.send_json(400, {"error": "invalid image"})
        return
    if not data or len(data) > 8 * 1024 * 1024:
        page.send_json(400, {"error": "image too large"})
        return
    target = DATA / "banner.png"
    target.write_bytes(data)
    ok, error = apply_values({"values": {"banner_path": str(target)}})
    if ok:
        page.send_json(200, {"ok": True, "path": str(target)})
    else:
        page.send_json(500, {"error": error})
    return

def post_api_workflow_new(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        payload = {}
    name = str(payload.get("name") or "").strip()
    if not re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name):
        page.send_json(400, {"error": "invalid name"})
        return
    WORKFLOWS.mkdir(parents=True, exist_ok=True)
    target = WORKFLOWS / (name + ".json")
    if target.exists():
        page.send_json(409, {"error": "exists"})
        return
    target.write_text(json.dumps({"name": name, "steps": []}, ensure_ascii=False, indent=2), encoding="utf-8")
    page.send_json(200, {"ok": True, "name": name})
    return

def post_api_workflow_delete(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        payload = {}
    name = str(payload.get("name") or "").strip()
    target = WORKFLOWS / (name + ".json")
    if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
        target.unlink()
        page.send_json(200, {"ok": True})
    else:
        page.send_json(404, {"error": "not found"})
    return

def post_api_install_start(page, path, body):
    force = False
    try:
        force = bool(json.loads(body or "{}").get("force"))
    except Exception:
        pass
    ok, error = start_install(force)
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(409, error)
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
        with _action_lock("start_login"):
            ok, error = account_relogin() if mode == "relogin" else prelogin()
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("start_login", payload.get("request_id"),
                                    {"mode": mode}, _do_start)
    page.send_json(status, result)
    return

def post_api_account_start_clear(page, path, body):
    payload = _json_body(body)

    def _do_clear():
        with _action_lock("start_clear"):
            ok, error = account_clear()
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("start_clear", payload.get("request_id"), {}, _do_clear)
    page.send_json(status, result)
    return

def post_api_account_game_preferred_platform(page, path, body):
    payload = _json_body(body)
    platform = str(payload.get("platform") or "")

    def _do_platform():
        with _action_lock("game_preferred_platform"):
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
        with _action_lock("game_authorize"):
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
        with _action_lock("game_revoke"):
            revoke_game_click()
        return 200, {"ok": True}

    status, result = run_idempotent("game_revoke", payload.get("request_id"), {}, _do_revoke)
    page.send_json(status, result)
    return

def post_api_account_game_login(page, path, body):
    payload = _json_body(body)

    def _do_game_login():
        with _action_lock("game_login"):
            if task_snapshot().get("status") == "running":
                return 409, {"ok": False, "error": "task_running"}
            if not _profile_has_login():
                return 409, {"ok": False, "error": "start_login_required"}
            ok, error = start_task("game")
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("game_login", payload.get("request_id"), {},
                                    _do_game_login)
    page.send_json(status, result)
    return

def post_api_account_game_relogin(page, path, body):
    payload = _json_body(body)

    def _do_game_relogin():
        with _action_lock("game_relogin"):
            stop_task()
            state = load_game_state()
            state.update({
                "authenticated": False,
                "next_entry_requires_reverify": False,
                "checked_at": None,
                "main_screen_confirmed_by": None,
                "reason": "relogin_requested",
            })
            _write_game_state(state)
            ok, error = start_task("game")
        return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

    status, result = run_idempotent("game_relogin", payload.get("request_id"), {},
                                    _do_game_relogin)
    page.send_json(status, result)
    return

def post_api_account_game_clear(page, path, body):
    payload = _json_body(body)

    def _do_game_clear():
        with _action_lock("game_clear"):
            stop_task()
            ok, error = clear_game_login_state()
        if ok:
            return 200, {"ok": True, "next_entry_requires_reverify": True}
        return 400, {"ok": False, "error": error}

    status, result = run_idempotent("game_clear", payload.get("request_id"), {},
                                    _do_game_clear)
    page.send_json(status, result)
    return

def post_api_account_prelogin(page, path, body):
    ok, error = prelogin()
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

def post_api_task_start(page, path, body):
    try:
        task_id = (json.loads(body or "{}") or {}).get("task")
    except Exception:
        task_id = None
    ok, error = start_task(task_id)
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return

def post_api_task_stop(page, path, body):
    ok, error = stop_task()
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return

def post_api_schedule(page, path, body):
    try:
        schedule = json.loads(body or "[]")
    except Exception:
        page.send_text(400, "计划格式不正确")
        return
    if not isinstance(schedule, list):
        page.send_text(400, "计划格式不正确")
        return
    cleaned = []
    for job in schedule[:20]:
        if not isinstance(job, dict):
            continue
        when = str(job.get("time") or "")
        if not re.match(r"^\d{2}:\d{2}$", when):
            continue
        if job.get("task") not in TASK_NAME:
            continue
        cleaned.append({"time": when, "task": job["task"], "enabled": bool(job.get("enabled", True))})
    write_json(SCHEDULE, cleaned)
    page.send_json(200, {"ok": True, "schedule": cleaned})
    return

def post_api_values(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "格式不正确")
        return
    ok, error = apply_values(payload or {})
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return

def post_api_form(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "表单格式不正确")
        return
    ok, error = apply_config_form(payload or {})
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return

def post_api_config(page, path, body):
    if not body or not body.strip():
        page.send_text(400, "内容为空")
        return
    try:
        backup_config()
        tmp = CONFIG.with_name(CONFIG.name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, CONFIG)
        page.send_json(200, {"ok": True})
    except Exception as exc:
        page.send_text(500, "保存失败：%s" % exc)
    return

def post_api_settings(page, path, body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "格式不正确")
        return
    settings = load_settings()
    if "mirror" in data:
        if data["mirror"] not in INDEX_MIRROR:
            page.send_text(400, "无效的下载源")
            return
        settings["mirror"] = data["mirror"]
    if "channel" in data:
        if data["channel"] not in ("stable", "beta"):
            page.send_text(400, "无效的更新通道")
            return
        settings["channel"] = data["channel"]
    write_json(SETTINGS_FILE, settings)
    page.send_json(200, {"ok": True})
    return

def post_api_settings_password(page, path, body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "格式不正确")
        return
    old = str(data.get("old") or "")
    new = str(data.get("new") or "")
    if not hmac.compare_digest(old, current_password()):
        page.send_text(400, "原密码不正确")
        return
    try:
        if new == "":
            PASSWORD_FILE.unlink(missing_ok=True)
            page.send_json(200, {"ok": True, "disabled": True})
            return
        if len(new) < 4:
            page.send_text(400, "新密码至少 4 位")
            return
        PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
        PASSWORD_FILE.write_text(new, encoding="utf-8")
        os.chmod(PASSWORD_FILE, 0o600)
    except Exception as exc:
        page.send_text(500, "保存失败：%s" % exc)
        return
    page.send_json(200, {"ok": True})
    return

def post_api_update(page, path, body):
    ok, error = start_install(force=True, update_only=installed())
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(409, error)
    return

# ---- HTTP 层（阶段 3b / 清单 §2.4）：`Handler`、`_match_get`、`MAX_BODY` 与四张分发表常量
# 已搬到 `panel_kit/http.py`；本模块仍在文件头 `from panel_kit.http import …` 再导出（导入形态，非委托壳）。


# ---- host 桥（阶段 3a / §5.34 第 1 条）：把本模块命名空间交给兄弟模块晚绑定读取 ----
# 传 globals()（字典）而不是 sys.modules[__name__]：按路径 exec_module 的加载方式不会注册
# sys.modules，取 sys.modules[__name__] 会 KeyError（18 个测试文件即是这种加载方式）。
panel_kit.bind_host(globals())


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    PRIVATE.mkdir(parents=True, exist_ok=True)
    os.chmod(PRIVATE, 0o700)
    ensure_initial_password()
    stale_install_check()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    server.daemon_threads = True
    print("naruto daily panel listening on :%d, data=%s" % (PORT, DATA), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

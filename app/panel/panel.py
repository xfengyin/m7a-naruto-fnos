#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""火影日常小助手 · 飞牛原生控制台（基于三月七飞牛NAS版二次开发）

不依赖 Docker。面板负责：
- 安装源码/运行时/依赖/浏览器/OCR，运行与调度任务，配置表单，日志与二维码，更新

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
# ---- 阶段 3b 再导出：导入形态（§5.48）；`global` 状态/私有辅助不外导（§5.50/§5.51）；handler 供 host.resolve 分派。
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
    DIAGNOSTIC_TASKS, TASKS, TASK_RUNNER_FLAGS,
    poll_task, process_alive, save_task, start_task, stop_task, task_snapshot,
)
from panel_kit.services.accounts_state import (  # noqa: E402
    GAME_STATUS_TEXT, START_STATUS_TEXT, account_clear, account_relogin, account_state,
    active_start_profile_dir, authorize_game_click, character_names, clean_lines,
    clear_game_login_state, game_login_can_click, list_accounts, load_game_auth,
    load_game_state, load_start_session, prelogin, revoke_game_click, save_account,
    set_preferred_platform, switch_account,
    # 私有辅助：模块内以 `host.<name>` 调用，故必须在入口 globals 里（P-6）；测试也直接
    # 调 panel._write_game_state（tests/test_state_writeback_020_qa.py、test_diagnostics_contract_020.py）。
    _profile_has_login, _write_game_state,
)
from panel_kit.services.backup import backup_config, backup_data, uninstall_all  # noqa: E402
from panel_kit.services.scheduler import (  # noqa: E402
    load_schedule, scheduler_loop, scheduler_tick, scheduler_tick_locked,
)
from panel_kit.services.update import (  # noqa: E402
    check_client_update, check_update, client_release, github_update, latest_log,
    latest_run, panel_version,
)
from panel_kit.views.tasks import (  # noqa: E402
    get_api_live, get_api_run, get_api_tasks, get_api_tasks_diagnostics,
    post_api_task_start, post_api_task_stop,
)
from panel_kit.views.update import (  # noqa: E402
    get_api_check_update, get_api_client_update_check, post_api_client_update_download,
    post_api_install_start, post_api_uninstall, post_api_upload_banner, post_api_update,
)
from panel_kit.views.accounts import (  # noqa: E402
    get_api_account, get_api_accounts, get_api_characters, invalidate_qr, post_api_account_clear,
    post_api_account_game_authorization, post_api_account_game_authorization_revoke,
    post_api_account_game_clear, post_api_account_game_login,
    post_api_account_game_preferred_platform, post_api_account_game_relogin,
    post_api_account_prelogin, post_api_account_relogin, post_api_account_start_clear,
    post_api_account_start_login, post_api_accounts_save, post_api_accounts_switch,
)
from panel_kit.views.settings import (  # noqa: E402
    apply_values, get_api_backup, get_api_channels, get_api_config, get_api_form, get_api_network,
    get_api_schedule, get_api_schema, get_api_settings, get_api_values, get_api_workflow,
    get_api_workflows, get_scalar, get_value, parse_bool, post_api_backup, post_api_config,
    post_api_form, post_api_network, post_api_schedule, post_api_settings,
    post_api_settings_password, post_api_values, post_api_workflow_delete, post_api_workflow_new,
    read_config_text, set_scalar,
)
from panel_kit.views.system import (  # noqa: E402
    _debug_port, _ws_click, _ws_connect, _ws_recv, _ws_send, cdp_screenshot, collecting_active,
    get_api_install_log, get_api_logs, get_api_status, get_assets_avatar_png, get_assets_mascot_webp,
    get_assets_poses, get_healthz, get_index, get_login, get_logout, manual_nav_enabled,
    post_api_nav_click, post_login, get_api_qrcode, get_api_qrcode_png,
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

# port 形态入口：默认绑 0.0.0.0；panel 设置显式关 LAN（network.json allow_lan=false）才回 127.0.0.1。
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
# 诊断任务（默认关、不进调度）：必须人工显式触发；不带标志走原 fail-closed 路径。
DIAGNOSTIC_NAME = {tid: name for tid, name, _ in DIAGNOSTIC_TASKS}
# 诊断任务在 runner 上走 game 分支 + 显式标志；普通任务不带标志。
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

ARM64_BROWSER_VERSIONS = ("158.0.8127.107", "153.0.8001.0")

GAME_PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")
GAME_AUTH_CONSENT_VERSION = "game-login-v1"

_WRITE_LOCK = threading.Lock()
_REQUEST_LOG_PATH = DATA / "write_requests.json"

_ACTION_LOCKS: dict[str, threading.Lock] = {}
_ACTION_LOCKS_GUARD = threading.Lock()

def _action_lock(action: str) -> threading.Lock:
    with _ACTION_LOCKS_GUARD:
        lock = _ACTION_LOCKS.get(action)
        if lock is None:
            lock = threading.Lock()
            _ACTION_LOCKS[action] = lock
        return lock

def record_request_result(request_id, result, status=200):
    with _WRITE_LOCK:
        log = _request_log()
        item = log.get(request_id)
        if isinstance(item, dict):
            item.update({"state": "done", "status": status, "body": result})
            _save_request_log(log)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

START_SESSION_PATH = DATA / "start_session_state.json"

CHARACTER_NAMES = SRC / "assets/config/character_names.json" if SRC.is_dir() else None
ACCOUNTS = DATA / "accounts"

SCHEMA_RUNTIME = DATA / "schema.json"
SCHEMA_FILE = SCHEMA_RUNTIME if SCHEMA_RUNTIME.exists() else PANEL_DIR / "schema.json"

ENGINE_REPO = "xfengyin/m7a-naruto-fnos"  # 火影二次开发仓：引擎/FPK 均随本仓发版（基座 Nosafari/March7thAssistant-fnos 仅作版权归属）
FPK_ASSET_NAME = "com.naruto.daily.fpk"

FPK_REPO = ENGINE_REPO  # 本仓发版 FPK（基座版权归属见 LICENSE）

WORKFLOWS = DATA / "workflows"

TEMPLATES = PANEL_DIR / "templates"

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

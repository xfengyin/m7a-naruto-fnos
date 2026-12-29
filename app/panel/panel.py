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


def resolve_engine() -> Path:
    """L1 批1：火影 START 协议层随包进仓（$APPDEST/engine），不再下载上游星铁源码。"""
    engine = APP_DEST / "engine" / "start_cloud.py"
    if not engine.is_file():
        raise RuntimeError("引擎缺失：%s（L1 批1 应随包分发）" % engine)
    return engine

def index_url():
    mirror = load_settings().get("mirror", MIRROR)
    return INDEX_MIRROR.get(mirror, INDEX_MIRROR["cn"])

MAX_LOG_LINES = 500
MAX_BODY = 1024 * 1024

INDEX_MIRROR = {
    "cn": "https://mirrors.aliyun.com/pypi/simple/",
    "global": "https://pypi.org/simple",
}
PYTHON_MIRROR = "https://registry.npmmirror.com/-/binary/python-build-standalone"
TASKS = [
    ("main", "完整运行", "按固定顺序执行邮箱→活跃宝箱→月签到/一乐拉面"),
    ("login", "仅登录", "只完成 START 登录，不启动游戏或任务"),
    ("game", "游戏登录", "只执行启动游戏与游戏内登录检测，不运行任务"),
    ("mail", "邮箱", "领取邮件奖励"),
    ("chest", "活跃宝箱", "领取活跃宝箱"),
    ("sign", "月签到/一乐拉面", "签到与拉面领取"),
]
TASK_NAME = {tid: name for tid, name, _ in TASKS}
# 诊断任务（默认关、不进调度）：必须人工显式触发一次；不带标志时仍走原 fail-closed 路径。
DIAGNOSTIC_TASKS = [
    ("game_probe", "采集游戏登录页画面", "零点击：只截一帧存 private/，不点任何东西"),
    ("game_manual", "半自动游戏登录", "平台/协议/扫码由你本人在画面上完成，程序零点击"),
]
DIAGNOSTIC_NAME = {tid: name for tid, name, _ in DIAGNOSTIC_TASKS}
# 诊断任务在 runner 上走 game 分支 + 显式标志；普通任务一律不带标志。
TASK_RUNNER_FLAGS = {
    "game_probe": ("game", ("--probe-game-login",)),
    "game_manual": ("game", ("--manual-login",)),
}
RUN_NAME = {**TASK_NAME, **DIAGNOSTIC_NAME}

INSTALL_STEPS = [
    ("engine", "检查引擎（仓内 START 协议层）"),
    ("runtime", "准备 Python 3.12"),
    ("deps", "安装依赖"),
    ("browser", "准备浏览器"),
    ("ocr", "初始化 OCR"),
    ("finalize", "收尾"),
]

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

# 门禁原因 → 可执行的下一步：前端据此渲染可点引导，不再只甩枚举字符串。
# 原因名保持固定枚举，不新造；未知原因一律返回 None（不猜）。
NEXT_ACTION = {
    # 0.1.28：START 登录二维码过期（QQ 登录码约 2 分钟有效）。
    "qr_expired": {
        "task": "login",
        "label": "二维码已过期，重新出码",
        "hint": "START 登录二维码已过期（约 2 分钟有效）。程序已尝试换新码；"
                "若二维码区没有刷新，请再跑一次「仅登录」重新出码，然后用 QQ 手机版扫码。",
    },
    # 0.1.28：云端排队未轮到（外部服务限制，不是程序故障）。
    "queue_timeout": {
        "task": "game_manual",
        "label": "云端排队未轮到，稍后重试",
        "hint": "云游戏排队未轮到服务器（外部拥堵，非程序故障）。稍后再跑一次半自动登录即可，"
                "运行记录里有排队位次与等待时长。",
    },
    # 0.1.28：排队位次停滞且重排次数用尽。
    "queue_stalled": {
        "task": "game_manual",
        "label": "排队停滞，请稍后重试",
        "hint": "排队位次长时间没有前进，已自动重排过并用尽次数。稍后再跑一次半自动登录。",
    },
    # 0.1.30：START 会话快照显示已退出，需交还第一道门重新扫码（零自动点击、零代扫）。
    "start_session_expired": {
        "task": "login",
        "label": "START 会话已退出，请重新登录",
        "hint": "START 会话已失效，本轮已停手（未自动扫码、未代点）。请重新发起半自动登录，"
                "在实时画面上本人扫码；运行记录里保留了排队位次、等待时长与重排计数。",
    },
    # 0.1.30：会话快照显示已退出但当前排队仍有效，保队列不回页重排。
    "queue_session_expired": {
        "task": None,
        "label": "会话快照显示已退出，但当前排队仍有效",
        "hint": "START 会话快照显示已退出，但当前云游戏排队仍有效，本次不回页重排；"
                "若队列失效会提示重新登录。",
    },
    # 0.1.29：回页失败导致重排未能执行（外部页面状态导致，非程序逻辑故障）。
    "queue_requeue_failed": {
        "task": "game_manual",
        "label": "重排未能执行，请稍后重试",
        "hint": "排队停滞后的自动重排没能回到 START 详情页（外部页面状态导致）。"
                "请稍后再跑一次半自动登录；运行记录里有排队位次、等待时长与重排计数。",
    },
    "mfa_blocked_game_login": {
        "task": "game_manual",
        "label": "先运行半自动游戏登录",
        "hint": "游戏账号还没确认登录：先跑一次半自动游戏登录（你本人在画面上选平台、"
                "勾协议、手机扫码），判定主界面稳定后再点「完整运行」。",
    },
    "mfa_blocked_start_login": {
        "task": "login",
        "label": "先完成 START 登录",
        "hint": "START 还没登录：先跑「仅登录」完成扫码，再继续。",
    },
    "mfa_blocked_main_screen_unstable": {
        "task": "game_manual",
        "label": "重新确认游戏主界面",
        "hint": "主界面没能连续稳定确认：再跑一次半自动游戏登录，期间不要切换画面。",
    },
    "mfa_task_pending_real_device": {
        "task": None,
        "label": "该任务待真机验证",
        "hint": "这个任务还没有真机验证通过，暂不放行；当前只有邮箱任务可离线回放。",
    },
    "mfa_blocked_security_check": {
        "task": None,
        "label": "检测到安全验证，请本人处理",
        "hint": "画面出现验证码/人机/安全验证提示，程序已停手；请在页面上自行完成后继续，"
                "程序不会重试或绕过。",
    },
    "mfa_blocked_screen_unknown": {
        "task": "game_manual",
        "label": "先确认游戏画面",
        "hint": "当前画面无法判定（不是主界面也不是登录页）：先跑一次半自动游戏登录，"
                "把画面带到游戏主界面后再试。",
    },
    "mfa_legacy_anchor_mixed": {
        "task": None,
        "label": "旧锚点未清理",
        "hint": "还存在旧自研锚点与当前流程混用，已停手；请先在采集辅助里清理旧锚点再运行。",
    },
    "security_check": {
        "task": None,
        "label": "检测到安全验证，请本人处理",
        "hint": "画面出现验证码/人机/安全验证提示，程序已停手；请在页面上自行完成后再继续。",
    },
    "mfa_runtime_unavailable": {
        "task": None,
        "label": "MFA 运行时不可用",
        "hint": "缺少 MaaFramework 运行依赖或无法初始化：请重新安装应用后再试。",
    },
    "mfa_assets_missing": {
        "task": None,
        "label": "MFA 任务资源缺失",
        "hint": "任务资源闭包缺少文件或包含不允许的动作：请重新安装应用后再试。",
    },
    "mfa_geometry_unverified": {
        "task": None,
        "label": "画面几何无法确认",
        "hint": "游戏画面不是 16:9 居中显示（object-fit 非 contain 或元素异常），已停手不点击；"
                "请保持窗口为标准大小后再试。",
    },
    "mfa_task_security_check": {
        "task": None,
        "label": "检测到安全验证，请本人处理",
        "hint": "游戏画面出现验证码/人机/安全验证提示，程序已停手；请本人在页面上处理后再试，"
                "程序不会重试或绕过。",
    },
    "mfa_swipe_sink_unavailable": {
        "task": None,
        "label": "滑动操作不可用，已停手",
        "hint": "任务需要滑动手势，但当前滑动通道被禁用（未执行滑动）；"
                "请更新到最新版本或重新安装应用后再试。",
    },
    "mfa_task_security_probe_failed": {
        "task": "main",
        "label": "安全词检测失败，已停手",
        "hint": "安全提示检测未能完成（取帧或 OCR 异常），程序已停手不点击；"
                "请稍后重试，必要时重新安装应用。",
    },
    "mfa_task_timeout": {
        "task": "main",
        "label": "任务超时，可重试",
        "hint": "上一轮任务超时停手；确认游戏仍停在主界面后，可点「完整运行」重试。",
    },
    "mfa_task_pipeline_failed": {
        "task": "main",
        "label": "任务异常停手，可重试",
        "hint": "任务流程未能到达完成节点，已停手；确认游戏在主界面后，可点「完整运行」重试。",
    },
}


def next_action(reason):
    """固定门禁枚举 → 可执行下一步；未知/空原因返回 None。"""
    return NEXT_ACTION.get(str(reason or ""))


def run_blocked_reason(run):
    """取最近一轮第一个 blocked 原因；没有则 None（不推断）。"""
    for item in (run or {}).get("tasks") or []:
        if isinstance(item, dict) and item.get("status") == "blocked" and item.get("reason"):
            return str(item["reason"])
    return None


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


def qr_display_path():
    """仅当码图与有效标记一致、文件正常时才允许面板提供扫码。

    失效/异常/状态不明一律按不存在处理：非普通文件（含符号链接）、标记缺失或
    内容不可解析、尺寸或 mtime 不一致、PNG 头不合法都拒绝。
    """
    try:
        info = QR_FILE.lstat()
        if not stat.S_ISREG(info.st_mode) or not 8 < info.st_size <= 4 * 1024 * 1024:
            return None
        mark = QR_VALID.lstat()
        if not stat.S_ISREG(mark.st_mode) or not 0 < mark.st_size <= 256:
            return None
        meta = json.loads(QR_VALID.read_text(encoding="utf-8"))
        if (not isinstance(meta, dict) or type(meta.get("size")) is not int
                or type(meta.get("mtime_ns")) is not int
                or meta["size"] != info.st_size or meta["mtime_ns"] != info.st_mtime_ns):
            return None
        with open(QR_FILE, "rb") as handle:
            if handle.read(8) != b"\x89PNG\r\n\x1a\n":
                return None
        return QR_FILE
    except (OSError, ValueError, TypeError):
        return None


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


def build_env(extra=None):
    """应用用户没有可写的 HOME，uv 和 pip 的缓存全部落在数据目录。"""
    home = DATA / "home"
    cache = DATA / "cache"
    for path in (home, cache, DATA / "share"):
        path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    env.update({
        "HOME": str(home),
        "XDG_CACHE_HOME": str(cache),
        "XDG_DATA_HOME": str(DATA / "share"),
        "UV_CACHE_DIR": str(cache / "uv"),
        "UV_PYTHON_INSTALL_DIR": str(PYTHON_DIR),
        "UV_PYTHON_INSTALL_MIRROR": PYTHON_MIRROR,
        "UV_DEFAULT_INDEX": index_url(),
        "UV_INDEX_URL": index_url(),
    })
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------- install

def default_install_state():
    return {
        "status": "idle",
        "current": None,
        "steps": {key: "pending" for key, _ in INSTALL_STEPS},
        "error": None,
        "started_at": None,
        "finished_at": None,
        "source_version": None,
    }


def load_install():
    state = read_json(INSTALL_STATE, None)
    if not isinstance(state, dict):
        return default_install_state()
    base = default_install_state()
    base.update(state)
    steps = base.get("steps") or {}
    for key, _ in INSTALL_STEPS:
        steps.setdefault(key, "pending")
    base["steps"] = steps
    return base


def save_install(state):
    write_json(INSTALL_STATE, state)


def stale_install_check():
    """面板重启后安装线程已不存在，把残留的 running 判为中断。"""
    state = load_install()
    if state.get("status") == "running":
        alive = _install_thread is not None and _install_thread.is_alive()
        if not alive:
            state["status"] = "failed"
            state["error"] = "上次安装中断，可以重试"
            state["finished_at"] = now_text()
            for key, value in state.get("steps", {}).items():
                if value == "running":
                    state["steps"][key] = "pending"
            save_install(state)
    return state


def set_step(key, status, error=None):
    state = load_install()
    state["steps"][key] = status
    state["current"] = key
    if error:
        state["error"] = error
    save_install(state)


def installed():
    state = load_install()
    return state.get("status") == "done" and all(
        state["steps"].get(key) == "done" for key, _ in INSTALL_STEPS
    ) and VENV.exists() and CONFIG.exists()


def run_cmd(cmd, cwd=None, env=None, logfile=None, timeout=None):
    env = env or os.environ.copy()
    DATA.mkdir(parents=True, exist_ok=True)
    with (logfile or INSTALL_LOG).open("a", encoding="utf-8") as handle:
        handle.write("\n$ " + " ".join(str(x) for x in cmd) + "\n")
        handle.flush()
        proc = subprocess.Popen(
            cmd, cwd=str(cwd) if cwd else None, env=env,
            stdout=handle, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = -1
        handle.write("[exit %s]\n" % code)
        handle.flush()
    return code


def find_uv():
    candidates = [
        RUNTIME / "bin" / "uv",
        Path("/usr/local/bin/uv"),
        Path.home() / ".local/bin/uv",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("uv")
    return Path(found) if found else None


def ensure_uv():
    uv = find_uv()
    if uv:
        return uv
    index = index_url()
    append_log("[install] uv not found, installing via pip --target")
    code = run_cmd([sys.executable, "-m", "pip", "install", "--target", str(RUNTIME), "uv", "-i", index])
    if code != 0:
        raise RuntimeError("uv 安装失败，系统缺少 pip 或网络不通")
    uv = RUNTIME / "bin" / "uv"
    if not uv.exists():
        raise RuntimeError("uv 安装后找不到可执行文件")
    return uv


def step_engine(force=False):
    """L1 批1：校验仓内引擎（app/engine/start_cloud.py）并备好依赖清单；不下载任何源码。"""
    DATA.mkdir(parents=True, exist_ok=True)
    engine = resolve_engine()
    code = subprocess.run(
        [sys.executable, "-m", "py_compile", str(engine)],
        capture_output=True, text=True, timeout=60,
    )
    if code.returncode != 0:
        raise RuntimeError("引擎语法检查失败：%s" % code.stderr.strip()[-200:])
    SRC.mkdir(parents=True, exist_ok=True)
    requirements = SRC / "requirements-engine.txt"
    in_repo = APP_DEST / "engine" / "requirements.txt"
    if not in_repo.is_file():
        raise RuntimeError("引擎依赖清单缺失：%s" % in_repo)
    shutil.copy2(in_repo, requirements)
    append_log("[install] engine ready: %s" % engine)


def step_runtime():
    uv = ensure_uv()
    PYTHON_DIR.mkdir(parents=True, exist_ok=True)
    env = build_env()
    code = run_cmd([str(uv), "python", "install", "3.12"], env=env)
    if code != 0:
        raise RuntimeError("Python 3.12 安装失败")
    append_log("[install] python ready")


def step_deps():
    uv = ensure_uv()
    env = build_env()
    code = run_cmd([str(uv), "venv", "--clear", "--python", "3.12", str(VENV)], cwd=SRC, env=env)
    if code != 0:
        raise RuntimeError("创建虚拟环境失败")
    requirements = SRC / "requirements-engine.txt"
    if not requirements.is_file():
        raise RuntimeError("缺少引擎依赖清单（先跑 engine 步骤）")
    code = run_cmd(
        [str(uv), "pip", "install", "-r", str(requirements),
         "--index-url", env["UV_DEFAULT_INDEX"],
         "--python", str(VENV / "bin" / "python")],
        cwd=SRC, env=env,
    )
    if code != 0:
        raise RuntimeError("安装 Python 依赖失败")
    append_log("[install] deps ready")


def py_exe():
    return VENV / "bin" / "python"


ARM64_BROWSER_VERSIONS = ("158.0.8127.107", "153.0.8001.0")


def fetch_file(url, target, timeout=120):
    existing = target.stat().st_size if target.exists() else 0
    headers = {"User-Agent": "naruto-daily-fnos"}
    if existing:
        headers["Range"] = "bytes=%d-" % existing
    request = urllib.request.Request(url, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:
            return
        raise
    with response:
        status = getattr(response, "status", 200)
        total = 0
        content_range = response.headers.get("Content-Range")
        if content_range and "/" in content_range:
            try:
                total = int(content_range.rsplit("/", 1)[1])
            except ValueError:
                total = 0
        elif response.headers.get("Content-Length"):
            total = existing + int(response.headers["Content-Length"])
        mode = "ab" if existing and status == 206 else "wb"
        if mode == "wb":
            existing = 0
        done = existing
        last_report = done
        step = max(total // 10, 1024 * 1024) if total else 1024 * 1024
        with target.open(mode) as out:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if done - last_report >= step:
                    last_report = done
                    append_log("[install] arm64 下载 %d%% (%d/%d)" % (done * 100 // total, done, total) if total else "[install] arm64 下载 %d MB" % (done // 1024 // 1024))
    if total and target.stat().st_size != total:
        raise RuntimeError("下载大小不匹配: %d/%d" % (target.stat().st_size, total))


def download_arm64_browser():
    target = DATA / "browser_arm64"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    last_error = None
    for version in ARM64_BROWSER_VERSIONS:
        for base in (
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/linux-arm64/" % version,
            "https://storage.googleapis.com/chrome-for-testing-public/%s/linux-arm64/" % version,
        ):
            try:
                for name in ("chrome-linux-arm64.zip", "chromedriver-linux-arm64.zip"):
                    archive = target / name
                    append_log("[install] arm64 下载 %s" % (base + name))
                    fetch_file(base + name, archive)
                    with zipfile.ZipFile(archive) as zf:
                        zf.extractall(target)
                    archive.unlink(missing_ok=True)
                browser = target / "chrome-linux-arm64" / "chrome"
                driver = target / "chromedriver-linux-arm64" / "chromedriver"
                if not browser.is_file() or not driver.is_file():
                    raise RuntimeError("解压后找不到 chrome/chromedriver")
                browser.chmod(0o755)
                driver.chmod(0o755)
                for root_dir, _, files in os.walk(target):
                    for name in files:
                        try:
                            (Path(root_dir) / name).chmod(0o755)
                        except Exception:
                            pass
                write_json(DATA / "browser_env.json", {
                    "MARCH7TH_BROWSER_PATH": str(browser),
                    "MARCH7TH_DRIVER_PATH": str(driver),
                })
                append_log("[install] arm64 内置浏览器就绪: %s" % version)
                return
            except Exception as exc:
                last_error = exc
                continue
    raise RuntimeError("arm64 内置浏览器下载失败: %s" % last_error)


def detect_chromium_version(browser: str) -> str | None:
    """`<browser> --version` 输出如 "Chromium 156.0.8078.79"，取版本号。"""
    try:
        out = subprocess.run([browser, "--version"], capture_output=True, text=True, timeout=15)
        tokens = (out.stdout or out.stderr or "").split()
        for i, tok in enumerate(tokens):
            if i and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", tok):
                return tok
    except Exception:
        pass
    return None


def _npmmirror_cf_versions() -> list[str]:
    """GET npmmirror chrome-for-testing 版本目录，返回按版本号倒序的可用版本（新→旧）。"""
    with urllib.request.urlopen(
        "https://registry.npmmirror.com/-/binary/chrome-for-testing/", timeout=15
    ) as resp:
        data = json.loads(resp.read())
    versions = [
        str(entry["name"]).strip("/")
        for entry in data
        if isinstance(entry, dict) and entry.get("name")
    ]
    return sorted(versions, reverse=True)


def download_chromedriver(version: str, dest_dir: Path, *, timeout: int = 180) -> Path:
    """从 npmmirror chrome-for-testing CDN 下载匹配 chromedriver-linux64（本机实测可达）。

    先试精确版本；404/失败时 GET npmmirror 版本目录筛同主版本最新版重试（chromedriver 与
    Chromium 同主版本兼容、selenium 可配对；本机 chromium 156.0.8078.79 在 npmmirror 无精确
    版——实测 404，156 系列只有 8060–8065+，必须走模糊匹配）。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidates = [version]
    try:
        major = version.split(".", 1)[0]
        fuzzy = [v for v in _npmmirror_cf_versions() if v.split(".", 1)[0] == major]
        candidates += fuzzy[:3]
    except Exception:
        pass
    last_error = None
    for cand in candidates:
        for base in (
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/linux64/" % cand,
            "https://storage.googleapis.com/chrome-for-testing-public/%s/linux64/" % cand,
        ):
            try:
                archive = dest_dir / "chromedriver-linux64.zip"
                append_log("[install] x86_64 下载 chromedriver %s（%s）" % (cand, base))
                fetch_file(base + "chromedriver-linux64.zip", archive)
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(dest_dir)
                archive.unlink(missing_ok=True)
                driver = dest_dir / "chromedriver-linux64" / "chromedriver"
                if not driver.is_file():
                    raise RuntimeError("解压后找不到 chromedriver")
                driver.chmod(0o755)
                return driver
            except Exception as exc:
                last_error = exc
                continue
    raise RuntimeError(
        "chromedriver %s 下载失败（含同主版本模糊匹配）：%s" % (version, last_error)
    )


def download_chrome_for_testing():
    """x86_64 Chrome for Testing 下载（仓内逻辑，不再依赖上游 build.py；镜像优先）。"""
    target = DATA / "browser_cft"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    last_error = None
    for version in ARM64_BROWSER_VERSIONS:
        for base in (
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/linux64/" % version,
            "https://storage.googleapis.com/chrome-for-testing-public/%s/linux64/" % version,
        ):
            try:
                for name in ("chrome-linux64.zip",):
                    archive = target / name
                    append_log("[install] x86_64 下载 %s" % (base + name))
                    fetch_file(base + name, archive)
                    with zipfile.ZipFile(archive) as zf:
                        zf.extractall(target)
                    archive.unlink(missing_ok=True)
                browser = target / "chrome-linux64" / "chrome"
                if not browser.is_file():
                    raise RuntimeError("解压后找不到 chrome")
                browser.chmod(0o755)
                append_log("[install] x86_64 内置浏览器就绪: %s" % version)
                return browser
            except Exception as exc:
                last_error = exc
                continue
    raise RuntimeError("Chrome for Testing 下载失败: %s" % last_error)


def step_browser():
    """浏览器步（L1 接线残留修复，0.1.3）：不再依赖上游 build.py。

    优先宿主系统 Chromium（本机 /usr/bin/chromium 156.0.8078.79 已实测可用），
    未找到才回退 Chrome for Testing 下载（仓内逻辑，镜像可配）；就绪写标记。
    """
    if platform.machine().lower() in ("aarch64", "arm64"):
        browser = os.environ.get("NARUTO_BROWSER") or shutil.which("chromium") or shutil.which("chromium-browser")
        driver = os.environ.get("NARUTO_DRIVER") or shutil.which("chromedriver") or shutil.which("chromium-driver")
        if browser and driver:
            write_json(DATA / "browser_env.json", {"NARUTO_BROWSER": browser, "NARUTO_DRIVER": driver})
            append_log("[install] arm64 使用系统浏览器: %s / %s" % (browser, driver))
            return
        try:
            download_arm64_browser()
            return
        except Exception as exc:
            append_log("[install] arm64 内置浏览器不可用: %s" % exc)
        raise RuntimeError("arm64 内置浏览器下载失败，且未找到系统 chromium/chromedriver。请安装 chromium 和 chromium-driver，或设置 NARUTO_BROWSER / NARUTO_DRIVER")
    browser = os.environ.get("NARUTO_BROWSER") or (
        shutil.which("chromium") or shutil.which("chromium-browser")
        or shutil.which("google-chrome") or shutil.which("google-chrome-stable"))
    driver = os.environ.get("NARUTO_DRIVER") or shutil.which("chromedriver") or shutil.which("chromium-driver")
    if browser:
        BROWSER.mkdir(parents=True, exist_ok=True)
        if not driver:
            # 0.1.9：宿主系统 Chromium 但缺 chromedriver → 从 npmmirror 下载匹配版本
            version = detect_chromium_version(browser)
            try:
                if version:
                    driver = str(download_chromedriver(version, BROWSER / "chromedriver"))
                else:
                    raise RuntimeError("无法识别 chromium 版本")
            except Exception as exc:
                append_log("[install] chromedriver 获取失败（%s），回退 Chrome for Testing 双件套" % exc)
                path = download_chrome_for_testing()
                driver = str(download_chromedriver(detect_chromium_version(str(path)) or "", BROWSER / "chromedriver"))
        write_json(DATA / "browser_env.json", {"NARUTO_BROWSER": browser, "NARUTO_DRIVER": driver or ""})
        write_json(DATA / "browser_ready.json", {"path": browser, "driver": driver or "", "at": now_text()})
        append_log("[install] 浏览器使用宿主系统 Chromium: %s / driver: %s" % (browser, driver or "<无>"))
        return
    path = download_chrome_for_testing()
    driver2 = str(download_chromedriver(detect_chromium_version(str(path)) or "", BROWSER / "chromedriver"))
    write_json(DATA / "browser_env.json", {"NARUTO_BROWSER": str(path), "NARUTO_DRIVER": driver2})
    write_json(DATA / "browser_ready.json", {"path": str(path), "driver": driver2, "at": now_text()})
    append_log("[install] 浏览器已下载: %s" % path)


def step_ocr():
    """OCR 步（0.1.3）：rapidocr-onnxruntime 已随 deps 装；仓内校验导入+模型+实例化，
    不再调用上游 build.py --task ocr。"""
    code = run_cmd([
        str(py_exe()), "-c",
        "from rapidocr_onnxruntime import RapidOCR; import rapidocr_onnxruntime, pathlib;"
        " m = pathlib.Path(rapidocr_onnxruntime.__file__).parent;"
        " assert any(m.rglob('*.onnx')), 'rapidocr 模型文件缺失';"
        " RapidOCR();",
    ], cwd=str(APP_DEST), env=build_env())
    if code != 0:
        raise RuntimeError("OCR 就绪校验失败（rapidocr 导入/模型缺失）")
    append_log("[install] ocr ready")


def link_or_copy(src, dst):
    if dst.exists() or dst.is_symlink():
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        else:
            shutil.rmtree(dst, ignore_errors=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.symlink(src, dst)
    else:
        shutil.copytree(src, dst)


def install_scheduler_cron():
    scheduler = PANEL_DIR / "scheduler.py"
    python = VENV / "bin" / "python"
    if not python.exists() or not scheduler.exists():
        return
    line = "* * * * * NARUTO_DATA_DIR=%s NARUTO_APP_DEST=%s %s %s >> %s 2>&1" % (
        DATA, PANEL_DIR.parent, python, scheduler, DATA / "scheduler.log")
    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        lines = [item for item in (result.stdout or "").splitlines() if "panel/scheduler.py" not in item]
        subprocess.run(["crontab", "-"], input="\n".join(lines + [line]) + "\n", text=True, timeout=10)
        append_log("[install] cron updated")
    except Exception as exc:
        append_log("[install] cron update failed: %s" % exc)


def step_finalize():
    LOGS.mkdir(parents=True, exist_ok=True)
    PRIVATE.mkdir(parents=True, exist_ok=True)
    os.chmod(PRIVATE, 0o700)
    BROWSER.mkdir(parents=True, exist_ok=True)
    # config：从仓内模板生成（0.1.4 起不依赖上游源码模板）
    if not CONFIG.exists():
        example = APP_DEST / "config" / "config.example.yaml"
        if not example.exists():
            raise RuntimeError("找不到配置模板（%s）" % example)
        shutil.copy2(example, CONFIG)
    # logs/config 软链（SRC 为引擎工作目录，engine 步骤已建；不存在则跳过）
    if SRC.is_dir():
        link_or_copy(LOGS, SRC / "logs")
        link_or_copy(CONFIG, SRC / "config.yaml")
    # browser profile：火影引擎用 DATA/browser/profile，不再做上游 3rdparty 软链
    BROWSER.mkdir(parents=True, exist_ok=True)
    try:
        install_scheduler_cron()
    except Exception:
        pass
    # schema：随包分发（app/panel/schema.json 已重建为火影三任务），不再从 SRC 引擎生成
    append_log("[install] schema in-repo (fire-naruto, not regenerated from upstream)")
    append_log("[install] finalize done")


STEP_FUNCS = {
    "engine": step_engine,
    "runtime": step_runtime,
    "deps": step_deps,
    "browser": step_browser,
    "ocr": step_ocr,
    "finalize": step_finalize,
}

_install_lock = threading.Lock()
_install_thread = None


def install_worker(force=False, update_only=False):
    state = load_install()
    state["status"] = "running"
    state["error"] = None
    state["started_at"] = now_text()
    state["finished_at"] = None
    steps = [item for item in INSTALL_STEPS if not update_only or item[0] in ("engine", "finalize")]
    if force:
        for key, _ in steps:
            state["steps"][key] = "pending"
    save_install(state)
    append_log("\n===== install start %s =====" % now_text())
    for key, label in steps:
        state = load_install()
        if state["steps"].get(key) == "done":
            continue
        set_step(key, "running")
        append_log("[install] %s" % label)
        try:
            STEP_FUNCS[key]()
        except Exception as exc:
            set_step(key, "failed", str(exc))
            state = load_install()
            state["status"] = "failed"
            state["finished_at"] = now_text()
            save_install(state)
            append_log("[install] FAILED %s: %s" % (label, exc))
            return
        set_step(key, "done")
    state = load_install()
    state["status"] = "done"
    state["current"] = None
    state["finished_at"] = now_text()
    save_install(state)
    append_log("[install] all done %s" % now_text())


def start_install(force=False, update_only=False):
    global _install_thread
    with _install_lock:
        if _install_thread and _install_thread.is_alive():
            return False, "安装正在进行"
        _install_thread = threading.Thread(target=install_worker, args=(force, update_only), daemon=True)
        _install_thread.start()
        return True, None


# ---------------------------------------------------------------- task

_task_proc = None


def task_snapshot():
    state = read_json(TASK_STATE, {"status": "idle"})
    pid = state.get("pid")
    if state.get("status") == "running" and pid:
        if not process_alive(pid):
            state["status"] = "finished"
            state["finished_at"] = now_text()
            state["exit_code"] = None
            save_task(state)
    return state


def save_task(state):
    write_json(TASK_STATE, state)


def process_alive(pid):
    try:
        os.kill(int(pid), 0)
    except Exception:
        return False
    try:
        stat = Path("/proc/%s/stat" % pid).read_text()
        if stat.rsplit(")", 1)[-1].split()[0] == "Z":
            return False
    except Exception:
        pass
    return True


def cleanup_browser():
    """清掉上次残留的 Chrome/驱动和用户目录锁，避免第二次启动失败。

    0.1.11：覆盖两类 profile——DATA/browser 与 executor 的 DATA/private/profiles/*，
    并含引擎标记 `--naruto-daily-engine`（快速重试时前一轮残留是主要干扰源）。
    """
    patterns = []
    for root in (BROWSER, DATA / "private" / "profiles"):
        if not root.is_dir():
            continue
        for profile in [root] + sorted(root.glob("*")):
            patterns.append("--user-data-dir=" + str(profile))
            patterns.append("chromedriver.*" + str(profile))
    patterns.append("--naruto-daily-engine")
    for pattern in patterns:
        try:
            subprocess.run(["pkill", "-f", "--", pattern], timeout=5)
        except Exception:
            pass
    for root in (BROWSER, DATA / "private" / "profiles"):
        if not root.is_dir():
            continue
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            targets = [root / name] + [d / name for d in root.glob("*") if d.is_dir()]
            for target in targets:
                try:
                    if target.exists() or target.is_symlink():
                        target.unlink()
                except OSError:
                    pass
    invalidate_qr()


def ensure_headless_config():
    """NAS 没有显示器，未登录时不能切有窗口模式，否则浏览器必起不来。"""
    text = read_config_text()
    if not text:
        return
    changed = False
    if parse_bool(get_scalar(text, "browser_headless_restart_on_not_logged_in"), True):
        text = set_scalar(text, "browser_headless_restart_on_not_logged_in", False)
        changed = True
    if not parse_bool(get_scalar(text, "browser_headless_enable"), False):
        text = set_scalar(text, "browser_headless_enable", True)
        changed = True
    if changed:
        backup_config()
        tmp = CONFIG.with_name(CONFIG.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, CONFIG)


def ensure_chromedriver(browser: str, driver: str | None, *, timeout: int = 180) -> tuple[str, str | None]:
    """运行前确保 NARUTO_DRIVER 可执行；缺失则 npmmirror 补装（精确→模糊 156.x 回退）。

    返回 (driver_path, error)。任何升级/重装路径都不再走 selenium-manager 联网（0.1.10）。
    """
    if driver and Path(driver).is_file() and os.access(driver, os.X_OK):
        return driver, None
    try:
        version = detect_chromium_version(browser)
        if not version:
            return "", "无法识别 chromium 版本（%s）" % browser
        driver_path = download_chromedriver(version, BROWSER / "chromedriver", timeout=timeout)
        write_json(DATA / "browser_env.json", {"NARUTO_BROWSER": browser, "NARUTO_DRIVER": str(driver_path)})
        append_log("[run] chromedriver 自动补装: %s" % driver_path)
        return str(driver_path), None
    except Exception as exc:
        return "", "chromedriver 获取失败：%s" % exc


def start_task(task_id):
    global _task_proc
    if task_id not in RUN_NAME:
        return False, "未知任务"
    if not installed():
        return False, "资源还没装好"
    state = task_snapshot()
    # 基座 task_snapshot 已把「进程已死但状态 running」自动置 finished（已核实），
    # 此处 running+alive 才拦——真悬死（如驱动获取挂起）由 ensure_chromedriver 前置防止。
    if state.get("status") == "running" and process_alive(state.get("pid")):
        return False, "已有任务在运行：%s" % state.get("name", state.get("task"))
    # 0.1.17 采集互斥：collect 采集中禁止运行任务（防另起 chromium 抢 profile 顶掉采集）
    if collecting_active():
        return False, "采集进行中，禁止运行任务（collect 采集中）"
    cleanup_browser()
    # 新一轮开始：上一轮的旧码立即失效，避免用户在正式启动引擎前扫旧码。
    if not invalidate_qr():
        return False, "旧二维码未能作废，未启动任务"
    env = build_env({
        "TZ": os.environ.get("TZ", "Asia/Shanghai"),
    })
    env["PATH"] = str(VENV / "bin") + os.pathsep + env.get("PATH", "")
    env["NARUTO_DATA_DIR"] = str(DATA)
    env["NARUTO_APP_DEST"] = str(APP_DEST)
    # 生产恒开真实执行器（浏览器拉起/出码/扫码）；门控保留给 CI/测试占位（红线安全）
    env["NARUTO_EXECUTOR"] = "1"
    browser_env = read_json(DATA / "browser_env.json", {})
    if isinstance(browser_env, dict):
        for key, value in browser_env.items():
            if value:
                env[str(key)] = str(value)
    # 0.1.10：运行前自动确保 chromedriver（升级未重跑安装步时补装，绝不悬死联网）
    browser = env.get("NARUTO_BROWSER") or ""
    driver = env.get("NARUTO_DRIVER") or ""
    if browser:
        driver_path, error = ensure_chromedriver(browser, driver)
        if error:
            return False, error
        if driver_path:
            env["NARUTO_DRIVER"] = driver_path
    log_path = DATA / "task.log"
    handle = log_path.open("a", encoding="utf-8")
    handle.write("\n===== %s %s =====\n" % (now_text(), RUN_NAME[task_id]))
    handle.flush()
    try:
        # 诊断任务映射到 runner 的 game 分支 + 显式标志；普通任务一律不带标志。
        runner_task, runner_flags = TASK_RUNNER_FLAGS.get(task_id, (task_id, ()))
        proc = subprocess.Popen(
            [str(py_exe()), "-u", "engine/task/runner.py", runner_task, *runner_flags],
            cwd=str(APP_DEST), env=env, stdout=handle, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception as exc:
        handle.close()
        return False, "启动失败：%s" % exc
    _task_proc = proc
    save_task({
        "task": task_id,
        "name": RUN_NAME[task_id],
        "pid": proc.pid,
        "status": "running",
        "started_at": now_text(),
        "finished_at": None,
        "exit_code": None,
    })
    return True, None


def stop_task():
    state = task_snapshot()
    if state.get("status") != "running":
        invalidate_qr()
        return False, "当前没有运行中的任务"
    pid = state.get("pid")
    try:
        os.killpg(int(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass
    for _ in range(10):
        if not process_alive(pid):
            break
        time.sleep(0.5)
    if process_alive(pid):
        try:
            os.killpg(int(pid), signal.SIGKILL)
        except Exception:
            pass
    state["status"] = "stopped"
    state["finished_at"] = now_text()
    save_task(state)
    if not invalidate_qr():
        return False, "任务已停止，但旧二维码未能作废"
    return True, None


def poll_task():
    global _task_proc
    state = read_json(TASK_STATE, {"status": "idle"})
    if state.get("status") != "running":
        return
    pid = state.get("pid")
    if not pid:
        return
    code = None
    if _task_proc and _task_proc.pid == int(pid):
        code = _task_proc.poll()
        if code is None:
            return
    elif process_alive(pid):
        return
    state["exit_code"] = code
    state["finished_at"] = now_text()
    state["status"] = "success" if code == 0 else ("failed" if code is not None else "finished")
    save_task(state)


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


def _request_log():
    data = read_json(_REQUEST_LOG_PATH, None)
    return data if isinstance(data, dict) else {}


def _save_request_log(data):
    path = _REQUEST_LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _request_error(status, error):
    return status, {"ok": False, "error": error}


def _json_body(body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _validate_request_id(request_id):
    """参数类错误一律 400；返回 (status, body) 表示拒绝，None 表示通过。"""
    if request_id is None:
        return _request_error(400, "request_id_required")
    if not isinstance(request_id, str):
        return _request_error(400, "request_id_invalid")
    if not request_id.strip():
        return _request_error(400, "request_id_required")
    if len(request_id) > 128:
        return _request_error(400, "request_id_invalid")
    return None


def run_idempotent(action, request_id, payload, execute):
    """统一写接口幂等入口；返回 (status, body)。

    - 缺/非法 request_id → 400
    - 同 id 不同负载 → 409 request_id_payload_mismatch
    - 同 id 执行中 → 409 request_in_progress（不阻塞、不 sleep）
    - 同 id 已完成 → 原 status + 原 body，顶层追加 idempotent_replay=true
    """
    rejected = _validate_request_id(request_id)
    if rejected is not None:
        return rejected
    fingerprint = json.dumps({"action": action, "payload": payload},
                             ensure_ascii=False, sort_keys=True)
    with _WRITE_LOCK:
        log = _request_log()
        previous = log.get(request_id)
        if isinstance(previous, dict):
            if previous.get("fingerprint") != fingerprint:
                return _request_error(409, "request_id_payload_mismatch")
            if previous.get("state") != "done":
                return _request_error(409, "request_in_progress")
            body = dict(previous.get("body") or {})
            body["idempotent_replay"] = True
            return int(previous.get("status") or 200), body
        log[request_id] = {"action": action, "fingerprint": fingerprint,
                           "state": "in_flight", "at": now_text()}
        if len(log) > 500:
            for key in list(log)[: len(log) - 500]:
                log.pop(key, None)
        _save_request_log(log)
    try:
        status, body = execute()
    except Exception:
        with _WRITE_LOCK:
            log = _request_log()
            log.pop(request_id, None)
            _save_request_log(log)
        raise
    with _WRITE_LOCK:
        log = _request_log()
        item = log.get(request_id)
        if isinstance(item, dict):
            item.update({"state": "done", "status": status, "body": body})
            _save_request_log(log)
    return status, body


def idempotent_write(action, request_id, payload):
    """兼容旧调用的薄封装：只做去重登记，返回 (duplicate, previous_body)。"""
    rejected = _validate_request_id(request_id)
    if rejected is not None:
        raise ValueError(rejected[1]["error"])
    fingerprint = json.dumps({"action": action, "payload": payload},
                             ensure_ascii=False, sort_keys=True)
    with _WRITE_LOCK:
        log = _request_log()
        previous = log.get(request_id)
        if isinstance(previous, dict):
            if previous.get("fingerprint") != fingerprint:
                raise ValueError("request_id_payload_mismatch")
            if previous.get("state") != "done":
                raise ValueError("request_in_progress")
            body = dict(previous.get("body") or {})
            body["idempotent_replay"] = True
            return True, body
        log[request_id] = {"action": action, "fingerprint": fingerprint,
                           "state": "in_flight", "at": now_text()}
        _save_request_log(log)
        return False, None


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


def render_template(name, **kwargs):
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    for key, value in kwargs.items():
        text = text.replace("__%s__" % key.upper(), value)
    return text


class Handler(BaseHTTPRequestHandler):
    server_version = "naruto-daily/3.0"

    def log_message(self, fmt, *args):
        pass

    def is_authed(self):
        if not current_password():
            return True
        token = session_token()
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            key, _, value = part.strip().partition("=")
            if key == COOKIE_NAME and cookie_matches(value, token):
                return True
        auth = self.headers.get("Authorization") or ""
        bearer = bearer_token(auth)
        if bearer is not None and hmac.compare_digest(bearer, token):
            return True
        try:
            credentials = basic_credentials(auth)
            if credentials is not None:
                user, password = credentials
                if user == USERNAME and hmac.compare_digest(password, current_password()):
                    return True
        except Exception:
            pass
        return False

    def send_bytes(self, status, data, content_type="text/plain; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def send_text(self, status, body, content_type="text/plain; charset=utf-8", headers=None):
        self.send_bytes(status, body.encode("utf-8"), content_type, headers)

    def send_json(self, status, payload):
        self.send_text(status, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

    def redirect(self, location, cookie=None):
        self.send_response(302)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_body(self, limit=MAX_BODY):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            return None
        return self.rfile.read(length).decode("utf-8", "replace")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":
            self.send_text(200, "ok")
            return
        if path == "/login":
            self.send_text(200, render_template("login.html", error=""), "text/html; charset=utf-8")
            return
        if not self.is_authed():
            if path.startswith("/api/"):
                self.send_json(401, {"error": "unauthorized"})
            else:
                self.redirect("/login")
            return

        if path == "/":
            page = render_template(
                "index.html",
                tasks=json.dumps(TASKS, ensure_ascii=False),
                fields=json.dumps(FORM_FIELDS, ensure_ascii=False),
                teams=json.dumps(TEAM_KEYS, ensure_ascii=False),
            )
            self.send_text(200, page, "text/html; charset=utf-8")
            return
        if path == "/assets/avatar.png":
            file = PANEL_DIR / "assets" / "avatar.png"
            if file.is_file():
                self.send_bytes(200, file.read_bytes(), "image/png")
            else:
                self.send_text(404, "not found")
            return
        if path == "/assets/mascot.webp":
            file = PANEL_DIR / "assets" / "mascot.webp"
            if file.is_file():
                self.send_bytes(200, file.read_bytes(), "image/webp")
            else:
                self.send_text(404, "not found")
            return
        if path.startswith("/assets/poses/"):
            name = path.rsplit("/", 1)[-1]
            if re.match(r"^[a-z_]+\.webp$", name):
                file = PANEL_DIR / "assets" / "poses" / name
                if file.is_file():
                    self.send_bytes(200, file.read_bytes(), "image/webp")
                    return
            self.send_text(404, "not found")
            return
        if path == "/api/status":
            state = stale_install_check()
            config_text = read_config_text()
            overview = {
                "power": overview_reading(config_text, "overview_power"),
                "daily": overview_reading(config_text, "overview_daily_activity"),
            }
            self.send_json(200, {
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
        if path == "/api/settings":
            self.send_json(200, {
                "mirror": load_settings().get("mirror", MIRROR),
                "channel": load_settings().get("channel", "stable"),
                "password_set": bool(current_password()),
            })
            return
        if path == "/api/schema":
            self.send_json(200, load_schema())
            return
        if path == "/api/account":
            self.send_json(200, account_state())
            return
        if path == "/api/characters":
            self.send_json(200, character_names())
            return
        if path == "/api/accounts":
            self.send_json(200, {"accounts": list_accounts()})
            return
        if path == "/api/backup":
            ok, result = backup_data()
            if ok:
                self.send_json(200, {"ok": True, "path": result})
            else:
                self.send_text(500, result)
            return
        if path == "/api/run":
            run = latest_run()
            self.send_json(200, {"exists": run is not None, "run": run})
            return
        if path == "/api/live":
            data = cdp_screenshot()
            if data:
                self.send_bytes(200, data, "image/jpeg")
            else:
                self.send_text(404, "no live view")
            return
        if path == "/api/check_update":
            self.send_json(200, check_update())
            return
        if path == "/api/client_update/check":
            self.send_json(200, check_client_update())
            return
        if path == "/api/network":
            self.send_json(200, {"allow_lan": allow_lan()})
            return
        if path == "/api/channels":
            self.send_json(200, channel_catalog_data())
            return
        if path == "/api/workflows":
            self.send_json(200, {"workflows": list_workflows()})
            return
        if path == "/api/workflow":
            name = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
            target = WORKFLOWS / (name + ".json")
            if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
                self.send_json(200, json.loads(target.read_text(encoding="utf-8")))
            else:
                self.send_text(404, "not found")
            return
        if path == "/api/values":
            text = read_config_text()
            types = schema_types()
            values = {key: get_value(text, key, ftype) for key, ftype in types.items()}
            self.send_json(200, values)
            return
        if path == "/api/install/log":
            query = parse_qs(urlparse(self.path).query)
            try:
                count = max(1, min(MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
            except ValueError:
                count = 200
            if INSTALL_LOG.is_file():
                self.send_text(200, "".join(clean_lines(INSTALL_LOG, count)))
            else:
                self.send_text(200, "")
            return
        if path == "/api/tasks":
            self.send_json(200, TASKS)
            return
        if path == "/api/tasks/diagnostics":
            # 诊断任务（默认关、不进调度）：与 /api/tasks 分开，不改已有数组形状。
            # start_task 已按 RUN_NAME 认这两个 id，前端据此渲染「诊断·零点击」区。
            self.send_json(200, [
                {"id": tid, "name": name, "desc": desc,
                 "zero_click": True, "schedulable": False}
                for tid, name, desc in DIAGNOSTIC_TASKS
            ])
            return
        if path == "/api/logs":
            query = parse_qs(urlparse(self.path).query)
            try:
                count = max(1, min(MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
            except ValueError:
                count = 200
            log_path = latest_log()
            if not log_path:
                self.send_text(200, "", headers={"X-Log-File": ""})
                return
            try:
                lines = clean_lines(log_path, count)
            except Exception as exc:
                self.send_text(500, "读取日志失败：%s" % exc)
                return
            self.send_text(200, "".join(lines).lstrip("\ufeff"), headers={"X-Log-File": log_path.name})
            return
        if path == "/api/qrcode":
            qr = qr_display_path()
            if qr is not None:
                try:
                    info = qr.stat()
                except OSError:
                    qr = None
            if qr is not None:
                self.send_json(200, {"exists": True, "mtime": int(info.st_mtime), "mtime_text": fmt_ts(info.st_mtime)})
            else:
                self.send_json(200, {"exists": False})
            return
        if path == "/api/qrcode.png":
            qr = qr_display_path()
            if qr is not None:
                try:
                    data = qr.read_bytes()
                except OSError:
                    data = None
                if data is not None:
                    self.send_bytes(200, data, "image/png")
                    return
            self.send_text(404, "not found")
            return
        if path == "/api/config":
            if not CONFIG.is_file():
                self.send_text(404, "config.yaml 还没生成")
                return
            self.send_text(200, read_config_text())
            return
        if path == "/api/form":
            self.send_json(200, config_form())
            return
        if path == "/api/schedule":
            self.send_json(200, load_schedule())
            return
        if path == "/logout":
            self.redirect("/login", cookie="%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % COOKIE_NAME)
            return
        self.send_text(404, "not found")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            body = self.read_body(8192) or ""
            password = (parse_qs(body).get("password") or [""])[0]
            expected = current_password()
            if not expected:
                self.redirect("/")
                return
            if hmac.compare_digest(password, expected):
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000" % (COOKIE_NAME, session_token())
                self.redirect("/?t=" + session_token(), cookie=cookie)
            else:
                self.send_text(401, render_template("login.html", error="密码不正确"), "text/html; charset=utf-8")
            return
        if not self.is_authed():
            self.send_json(401, {"error": "unauthorized"})
            return
        body = self.read_body()

        if path == "/api/nav/click":
            if not manual_nav_enabled():
                _nav_audit(-1, -1, "403_manual_nav_off")
                self.send_json(403, {"ok": False, "error": "manual_nav 未开启（采集辅助默认关闭）"})
                return
            try:
                payload = json.loads(body or "{}")
                x = int(payload["x"])
                y = int(payload["y"])
            except (ValueError, KeyError, TypeError):
                _nav_audit(-1, -1, "400_bad_args")
                self.send_json(400, {"ok": False, "error": "参数非法：需要 {x, y} 整数像素坐标"})
                return
            if x < 0 or y < 0:
                _nav_audit(x, y, "400_bad_args")
                self.send_json(400, {"ok": False, "error": "参数非法：坐标不能为负"})
                return
            # 截图原始像素 → 游戏页 CSS 坐标：截图即整页 viewport（DPR=1），
            # 图片 naturalWidth 与游戏视口一致时坐标直接透传（前端已按比例换算）。
            port = _debug_port()
            if not port:
                _nav_audit(x, y, "503_no_cdp")
                self.send_json(503, {"ok": False, "error": "未找到引擎浏览器（CDP 端口）"})
                return
            if not _ws_click(port, x, y):
                _nav_audit(x, y, "502_no_target")
                self.send_json(502, {"ok": False, "error": "未找到 start.qq.com 页面或转发失败"})
                return
            _nav_audit(x, y, "ok")
            self.send_json(200, {"ok": True, "x": x, "y": y})
            return
        if path == "/api/backup":
            ok, result = backup_data()
            if ok:
                self.send_json(200, {"ok": True, "path": result})
            else:
                self.send_text(500, result)
            return
        if path == "/api/uninstall":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            self.send_json(200, uninstall_all(dry_run=bool(payload.get("dry_run"))))
            return
        if path == "/api/network":
            try:
                data = json.loads(body or "{}")
                allow = bool(data.get("allow_lan", True))
                (DATA / "network.json").write_text(json.dumps({"allow_lan": allow}, ensure_ascii=False), encoding="utf-8")
                self.send_json(200, {"ok": True, "allow_lan": allow, "restart": True})
            except Exception as exc:
                self.send_text(500, "保存失败：%s" % exc)
            return
        if path == "/api/client_update/download":
            ok, result = download_client_update()
            if ok:
                self.send_json(200, {"ok": True, "path": result})
            else:
                self.send_text(409, result)
            return
        if path == "/api/upload/banner":
            try:
                payload = json.loads(body or "{}")
                raw = str(payload.get("data") or "")
                if "," in raw:
                    raw = raw.split(",", 1)[1]
                data = base64.b64decode(raw)
            except Exception:
                self.send_json(400, {"error": "invalid image"})
                return
            if not data or len(data) > 8 * 1024 * 1024:
                self.send_json(400, {"error": "image too large"})
                return
            target = DATA / "banner.png"
            target.write_bytes(data)
            ok, error = apply_values({"values": {"banner_path": str(target)}})
            if ok:
                self.send_json(200, {"ok": True, "path": str(target)})
            else:
                self.send_json(500, {"error": error})
            return
        if path == "/api/workflow/new":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            name = str(payload.get("name") or "").strip()
            if not re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name):
                self.send_json(400, {"error": "invalid name"})
                return
            WORKFLOWS.mkdir(parents=True, exist_ok=True)
            target = WORKFLOWS / (name + ".json")
            if target.exists():
                self.send_json(409, {"error": "exists"})
                return
            target.write_text(json.dumps({"name": name, "steps": []}, ensure_ascii=False, indent=2), encoding="utf-8")
            self.send_json(200, {"ok": True, "name": name})
            return
        if path == "/api/workflow/delete":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                payload = {}
            name = str(payload.get("name") or "").strip()
            target = WORKFLOWS / (name + ".json")
            if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
                target.unlink()
                self.send_json(200, {"ok": True})
            else:
                self.send_json(404, {"error": "not found"})
            return
        if path == "/api/install/start":
            force = False
            try:
                force = bool(json.loads(body or "{}").get("force"))
            except Exception:
                pass
            ok, error = start_install(force)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(409, error)
            return
        if path == "/api/account/relogin":
            ok, error = account_relogin()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/account/start/login":
            payload = _json_body(body)
            mode = str(payload.get("mode") or "login")
            if mode not in ("login", "relogin"):
                self.send_json(400, {"ok": False, "error": "invalid_mode"})
                return

            def _do_start():
                with _action_lock("start_login"):
                    ok, error = account_relogin() if mode == "relogin" else prelogin()
                return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

            status, result = run_idempotent("start_login", payload.get("request_id"),
                                            {"mode": mode}, _do_start)
            self.send_json(status, result)
            return
        if path == "/api/account/start/clear":
            payload = _json_body(body)

            def _do_clear():
                with _action_lock("start_clear"):
                    ok, error = account_clear()
                return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

            status, result = run_idempotent("start_clear", payload.get("request_id"), {}, _do_clear)
            self.send_json(status, result)
            return
        if path == "/api/account/game/preferred-platform":
            payload = _json_body(body)
            platform = str(payload.get("platform") or "")

            def _do_platform():
                with _action_lock("game_preferred_platform"):
                    ok, error = set_preferred_platform(platform)
                return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

            status, result = run_idempotent("game_preferred_platform", payload.get("request_id"),
                                            {"platform": platform}, _do_platform)
            self.send_json(status, result)
            return
        if path == "/api/account/game/authorization":
            data = _json_body(body)
            agree = data.get("agree_protocol") is True

            def _do_authorize():
                with _action_lock("game_authorize"):
                    ok, error = authorize_game_click(data.get("platform"), data.get("agree_protocol"))
                return (200, {"ok": True}) if ok else (400, {"ok": False, "error": error})

            status, result = run_idempotent("game_authorize", data.get("request_id"),
                                            {"platform": data.get("platform"),
                                             "agree_protocol": agree}, _do_authorize)
            self.send_json(status, result)
            return
        if path == "/api/account/game/authorization/revoke":
            payload = _json_body(body)

            def _do_revoke():
                with _action_lock("game_revoke"):
                    revoke_game_click()
                return 200, {"ok": True}

            status, result = run_idempotent("game_revoke", payload.get("request_id"), {}, _do_revoke)
            self.send_json(status, result)
            return
        if path == "/api/account/game/login":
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
            self.send_json(status, result)
            return
        if path == "/api/account/game/relogin":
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
            self.send_json(status, result)
            return
        if path == "/api/account/game/clear":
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
            self.send_json(status, result)
            return
        if path == "/api/account/prelogin":
            ok, error = prelogin()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/accounts/save":
            try:
                name = str((json.loads(body or "{}") or {}).get("name") or "")
            except Exception:
                name = ""
            ok, error = save_account(name)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/accounts/switch":
            try:
                name = str((json.loads(body or "{}") or {}).get("name") or "")
            except Exception:
                name = ""
            ok, error = switch_account(name)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/account/clear":
            ok, error = account_clear()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/task/start":
            try:
                task_id = (json.loads(body or "{}") or {}).get("task")
            except Exception:
                task_id = None
            ok, error = start_task(task_id)
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/task/stop":
            ok, error = stop_task()
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/schedule":
            try:
                schedule = json.loads(body or "[]")
            except Exception:
                self.send_text(400, "计划格式不正确")
                return
            if not isinstance(schedule, list):
                self.send_text(400, "计划格式不正确")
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
            self.send_json(200, {"ok": True, "schedule": cleaned})
            return
        if path == "/api/values":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "格式不正确")
                return
            ok, error = apply_values(payload or {})
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/form":
            try:
                payload = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "表单格式不正确")
                return
            ok, error = apply_config_form(payload or {})
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(400, error)
            return
        if path == "/api/config":
            if not body or not body.strip():
                self.send_text(400, "内容为空")
                return
            try:
                backup_config()
                tmp = CONFIG.with_name(CONFIG.name + ".tmp")
                tmp.write_text(body, encoding="utf-8")
                os.replace(tmp, CONFIG)
                self.send_json(200, {"ok": True})
            except Exception as exc:
                self.send_text(500, "保存失败：%s" % exc)
            return
        if path == "/api/settings":
            try:
                data = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "格式不正确")
                return
            settings = load_settings()
            if "mirror" in data:
                if data["mirror"] not in INDEX_MIRROR:
                    self.send_text(400, "无效的下载源")
                    return
                settings["mirror"] = data["mirror"]
            if "channel" in data:
                if data["channel"] not in ("stable", "beta"):
                    self.send_text(400, "无效的更新通道")
                    return
                settings["channel"] = data["channel"]
            write_json(SETTINGS_FILE, settings)
            self.send_json(200, {"ok": True})
            return
        if path == "/api/settings/password":
            try:
                data = json.loads(body or "{}")
            except Exception:
                self.send_text(400, "格式不正确")
                return
            old = str(data.get("old") or "")
            new = str(data.get("new") or "")
            if not hmac.compare_digest(old, current_password()):
                self.send_text(400, "原密码不正确")
                return
            try:
                if new == "":
                    PASSWORD_FILE.unlink(missing_ok=True)
                    self.send_json(200, {"ok": True, "disabled": True})
                    return
                if len(new) < 4:
                    self.send_text(400, "新密码至少 4 位")
                    return
                PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
                PASSWORD_FILE.write_text(new, encoding="utf-8")
                os.chmod(PASSWORD_FILE, 0o600)
            except Exception as exc:
                self.send_text(500, "保存失败：%s" % exc)
                return
            self.send_json(200, {"ok": True})
            return
        if path == "/api/update":
            ok, error = start_install(force=True, update_only=installed())
            if ok:
                self.send_json(200, {"ok": True})
            else:
                self.send_text(409, error)
            return
        self.send_text(404, "not found")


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

"""面板系统视图（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

14 个系统 handler + 11 个 WS/CDP/nav 辅助。26 桩里的 `_ws_*`/`_debug_port`/`cdp_screenshot`/
`collecting_active` 等虽定义在本模块，但测试 patch 入口，故仍经 `host.<name>` 读取以保 patch 可见；
其余按 §5.51 O1：入口常量/必留函数走 host，跨模块非打桩函数直接导入。
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import platform
import re
import socket
import struct
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from panel_kit import host
from panel_kit.qr_state import qr_display_path
from panel_kit.render import render_template
from panel_kit.services.accounts_state import clean_lines
from panel_kit.services.install import stale_install_check
from panel_kit.services.tasks import TASKS
from panel_kit.services.update import latest_log, overview_reading, weekly_status
from panel_kit.views.settings import read_config_text

def _json_body(body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}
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
        raw = host.CONFIG.read_text(encoding="utf-8")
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
    host.LOGS.mkdir(parents=True, exist_ok=True)
    with host.CDP_INPUT_LOG.open("a", encoding="utf-8") as fh:
        fh.write("manual_click ts=%s x=%d y=%d source=manual result=%s\n" % (
            host.now_text(), int(x), int(y), result))
def collecting_active() -> bool:
    """0.1.17 采集互斥：DATA/collecting.lock 存在且 pid 存活 → 采集中。"""
    lock = host.DATA / "collecting.lock"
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
        sock = host._ws_connect(parsed.hostname, parsed.port, parsed.path)
        params = {"type": "mousePressed", "x": int(x), "y": int(y), "button": "left", "clickCount": 1}
        host._ws_send(sock, json.dumps({"id": 1, "method": "Input.dispatchMouseEvent", "params": params}))
        for _ in range(10):
            message = json.loads(host._ws_recv(sock))
            if message.get("id") == 1:
                break
        params2 = {"type": "mouseReleased", "x": int(x), "y": int(y), "button": "left", "clickCount": 1}
        host._ws_send(sock, json.dumps({"id": 2, "method": "Input.dispatchMouseEvent", "params": params2}))
        for _ in range(10):
            message = json.loads(host._ws_recv(sock))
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
    port = host._debug_port()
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
    host.append_log("[live] CDP targets=%d 命中=%s（只认 start.qq.com）" % (
        len(pages_info), "yes" if target else "no"))
    if not target:
        return None
    parsed = urlparse(target)
    sock = None
    try:
        sock = host._ws_connect(parsed.hostname, parsed.port, parsed.path)
        host._ws_send(sock, json.dumps({"id": 1, "method": "Page.captureScreenshot",
                                   "params": {"format": "jpeg", "quality": 60}}))
        for _ in range(20):
            message = json.loads(host._ws_recv(sock))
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
        fields=json.dumps(host.FORM_FIELDS, ensure_ascii=False),
        teams=json.dumps(host.TEAM_KEYS, ensure_ascii=False),
    )
    page.send_text(200, html, "text/html; charset=utf-8")
    return
def get_assets_avatar_png(page, path):
    file = host.PANEL_DIR / "assets" / "avatar.png"
    if file.is_file():
        page.send_bytes(200, file.read_bytes(), "image/png")
    else:
        page.send_text(404, "not found")
    return
def get_assets_mascot_webp(page, path):
    file = host.PANEL_DIR / "assets" / "mascot.webp"
    if file.is_file():
        page.send_bytes(200, file.read_bytes(), "image/webp")
    else:
        page.send_text(404, "not found")
    return
def get_assets_poses(page, path):
    name = path.rsplit("/", 1)[-1]
    if re.match(r"^[a-z_]+\.webp$", name):
        file = host.PANEL_DIR / "assets" / "poses" / name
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
        "installed": host.installed(),
        "install": state,
        "task": host.task_snapshot(),
        "overview": overview,
        "weekly": weekly_status(config_text),
        "data_dir": str(host.DATA),
        "mirror": host.load_settings().get("mirror", host.MIRROR),
        "channel": host.load_settings().get("channel", "stable"),
        "source_label": state.get("source_label"),
        "password_set": bool(host.current_password()),
        "auth_enabled": bool(host.current_password()),
        "panel_version": host.panel_version(),
        "arch": platform.machine(),
        "collecting": host.collecting_active(),
        "source_version": (host.latest_run() or {}).get("version") or state.get("source_version") or "",
    })
    return
def get_api_install_log(page, path):
    query = parse_qs(urlparse(page.path).query)
    try:
        count = max(1, min(host.MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
    except ValueError:
        count = 200
    if host.INSTALL_LOG.is_file():
        page.send_text(200, "".join(clean_lines(host.INSTALL_LOG, count)))
    else:
        page.send_text(200, "")
    return
def get_api_logs(page, path):
    query = parse_qs(urlparse(page.path).query)
    try:
        count = max(1, min(host.MAX_LOG_LINES, int(query.get("n", ["200"])[0])))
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
        page.send_json(200, {"exists": True, "mtime": int(info.st_mtime), "mtime_text": host.fmt_ts(info.st_mtime)})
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
def get_logout(page, path):
    page.redirect("/login", cookie="%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % host.COOKIE_NAME)
    return
def post_login(page, path, _body):
    body = page.read_body(8192) or ""
    password = (parse_qs(body).get("password") or [""])[0]
    expected = host.current_password()
    if not expected:
        page.redirect("/")
        return
    if hmac.compare_digest(password, expected):
        cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000" % (host.COOKIE_NAME, host.session_token())
        page.redirect("/?t=" + host.session_token(), cookie=cookie)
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
    port = host._debug_port()
    if not port:
        _nav_audit(x, y, "503_no_cdp")
        page.send_json(503, {"ok": False, "error": "未找到引擎浏览器（CDP 端口）"})
        return
    if not host._ws_click(port, x, y):
        _nav_audit(x, y, "502_no_target")
        page.send_json(502, {"ok": False, "error": "未找到 start.qq.com 页面或转发失败"})
        return
    _nav_audit(x, y, "ok")
    page.send_json(200, {"ok": True, "x": x, "y": y})
    return

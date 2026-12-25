"""游戏登录门生产传输层：CDP 截图 / 视频矩形 / 点击 / 像素判定。

只连本机引擎浏览器（--naruto-daily-engine 标记 + --remote-debugging-port），
只认 /game/ 目标页；不注入任何绕过标记，不落盘帧，不解码二维码。
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import urllib.request
from pathlib import Path
from urllib.parse import urlparse


def _debug_endpoint():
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
        if "naruto-daily-engine" not in raw:
            continue
        for arg in raw.split("\0"):
            if arg.startswith("--remote-debugging-port="):
                try:
                    return int(arg.split("=", 1)[1])
                except ValueError:
                    return None
    return None


def ws_connect(host, port, path):
    """最小 WebSocket 握手（与面板同款，不引入第三方依赖）。"""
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


def _read_exact(sock, count):
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


def ws_send(sock, text):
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


def ws_recv(sock):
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


class CdpTransport:
    """最小 CDP 传输；等待调用方注入 _ws_connect/_ws_send/_ws_recv（与面板同款实现）。"""

    GAME_HINT = "/game/"

    def __init__(self, *, connect=ws_connect, send=ws_send, recv=ws_recv,
                 port=None, urlopen=None) -> None:
        self._ws_connect = connect
        self._ws_send = send
        self._ws_recv = recv
        self._port = port
        self._urlopen = urlopen or urllib.request.urlopen

    def _target(self):
        port = self._port or _debug_endpoint()
        if not port:
            return None
        try:
            with self._urlopen("http://127.0.0.1:%d/json" % port, timeout=3) as resp:
                pages = json.loads(resp.read())
        except Exception:
            return None
        for page in pages:
            if page.get("type") != "page" or not page.get("webSocketDebuggerUrl"):
                continue
            if self.GAME_HINT in (page.get("url") or ""):
                return page["webSocketDebuggerUrl"]
        return None

    def _call(self, method, params):
        target = self._target()
        if not target:
            return None
        parsed = urlparse(target)
        sock = None
        try:
            sock = self._ws_connect(parsed.hostname, parsed.port, parsed.path)
            self._ws_send(sock, json.dumps({"id": 1, "method": method, "params": params}))
            for _ in range(30):
                message = json.loads(self._ws_recv(sock))
                if message.get("id") == 1:
                    return message.get("result")
        except Exception:
            return None
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass
        return None

    def screenshot(self):
        result = self._call("Page.captureScreenshot", {"format": "png"})
        data = (result or {}).get("data")
        return base64.b64decode(data) if data else None

    def video_rect(self):
        """返回视频元素在页面坐标中的矩形 [x, y, w, h]（CSS px，dpr=1）。"""
        result = self._call("Runtime.evaluate", {
            "expression": (
                "(()=>{const v=document.querySelector('video');if(!v)return null;"
                "const r=v.getBoundingClientRect();"
                "return [Math.round(r.x),Math.round(r.y),"
                "Math.round(r.width),Math.round(r.height)];})()"
            ),
            "returnByValue": True,
        })
        value = ((result or {}).get("result") or {}).get("value")
        if (isinstance(value, list) and len(value) == 4
                and all(type(n) is int and n >= 0 for n in value) and value[2] > 0 and value[3] > 0):
            return value
        return None

    def click(self, x: int, y: int) -> bool:
        rect = self.video_rect()
        if not rect:
            return False
        x0, y0, w, h = rect
        if not (x0 <= x <= x0 + w and y0 <= y <= y0 + h):
            return False
        for kind in ("mousePressed", "mouseReleased"):
            result = self._call("Input.dispatchMouseEvent", {
                "type": kind, "x": int(x), "y": int(y), "button": "left", "clickCount": 1,
            })
            if result is None:
                return False
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 200) -> bool:
        """拖动手势（视口 CSS 坐标）：mousePressed → 分步 mouseMoved → mouseReleased。

        坐标必须落在 video 元素矩形内；任何一步派发失败返回 False（不重试、不猜）。
        """
        rect = self.video_rect()
        if not rect:
            return False
        x0, y0, w, h = rect
        for px, py in ((x1, y1), (x2, y2)):
            if not (x0 <= px <= x0 + w and y0 <= py <= y0 + h):
                return False
        duration = max(0, int(duration_ms))
        steps = max(2, min(10, duration // 50 or 2))
        if self._call("Input.dispatchMouseEvent", {
                "type": "mousePressed", "x": int(x1), "y": int(y1),
                "button": "left", "clickCount": 1, "buttons": 1}) is None:
            return False
        for i in range(1, steps + 1):
            mx = int(round(x1 + (x2 - x1) * i / steps))
            my = int(round(y1 + (y2 - y1) * i / steps))
            if self._call("Input.dispatchMouseEvent", {
                    "type": "mouseMoved", "x": mx, "y": my,
                    "button": "left", "buttons": 1}) is None:
                return False
        if self._call("Input.dispatchMouseEvent", {
                "type": "mouseReleased", "x": int(x2), "y": int(y2),
                "button": "left", "clickCount": 1}) is None:
            return False
        return True

    def hit_check_frame(self, evidence, x_rel: float, y_rel: float, frame, rect):
        """在调用方给定的同一帧/同一矩形上做像素判定；缺证据或缺帧返回 None（不猜）。"""
        checks = (evidence or {}).get("pixel_checks") or {}
        key = "%.4f,%.4f" % (float(x_rel), float(y_rel))
        spec = checks.get(key)
        if not isinstance(spec, dict) or not frame or not rect:
            return None
        return _sample_matches(frame, rect, float(x_rel), float(y_rel), spec)

    def hit_check(self, evidence, x_rel: float, y_rel: float):
        """兼容单点调用：自行取一帧，语义与 hit_check_frame 一致。"""
        return self.hit_check_frame(evidence, x_rel, y_rel, self.screenshot(), self.video_rect())


def _rel_to_pixel(rect, x_rel: float, y_rel: float) -> tuple[int, int]:
    """与 GameLoginDriver.click_rel 完全同一套映射：矩形原点 + 相对偏移 × 矩形尺寸。

    旧实现用 x_rel * image.width，一旦视频区有偏移/letterbox 就会读到矩形外的像素。
    """
    x0, y0, w, h = rect
    return int(round(x0 + x_rel * w)), int(round(y0 + y_rel * h))


def _sample_matches(frame: bytes, rect, x_rel: float, y_rel: float, spec: dict) -> bool | None:
    """在帧上采样一个点并与期望 RGB 比对；依赖 Pillow，缺失时返回 None。"""
    try:
        import io  # noqa: PLC0415

        from PIL import Image  # noqa: PLC0415

        image = Image.open(io.BytesIO(frame)).convert("RGB")
    except Exception:
        return None
    px, py = _rel_to_pixel(rect, x_rel, y_rel)
    if not (0 <= px < image.width and 0 <= py < image.height):
        return None
    actual = image.getpixel((px, py))
    expect = spec.get("rgb")
    tol = int(spec.get("tolerance") or 24)
    if not isinstance(expect, list) or len(expect) != 3:
        return None
    return all(abs(int(actual[i]) - int(expect[i])) <= tol for i in range(3))

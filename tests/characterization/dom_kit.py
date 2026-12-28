"""DOM 行为用例的公共夹具（切片 0.6 · DOM-1…DOM-6）。

规则（测试计划 §2.6，裁定 1.8）：
- 页面经 **HTTP** 加载，不用 file://（index.html 的 api() 用相对路径 /api/…）。
- `GET /` 由真实 panel.Handler 渲染（按路径加载 panel.py，不依赖包上下文）；
  `/api/*` 一律固定 200 + JSON，**绝不 401**（api() 遇 401 直接跳 /login）。
- 桩服务记录每个 `/api/*` 的调用次数与请求体，供轮询节奏与坐标断言。
- 探针脚本在页面里跑断言，把 JSON 结果写进 <body data-dom-probe>，用 --dump-dom 取回。

不改 app/、不改既有测试。
"""
from __future__ import annotations

import html as html_mod
import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import zlib
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from freeze_kit import PanelServer, load_panel  # noqa: E402


def png_bytes(width: int, height: int) -> bytes:
    """纯标准库生成一张 w×h 的纯色 PNG（无 Pillow 依赖），让 #live-img 有可控的 naturalWidth/Height。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x30\x60\x90" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def base_status(**over) -> dict:
    """固定形状的 /api/status 应答（键集取自 panel.py 真实响应）。"""
    status = {
        "installed": True, "collecting": False, "auth_enabled": False, "panel_version": "0.1.30",
        "data_dir": "/tmp/nd-dom", "source_version": "dom-stub", "arch": "x86_64", "source_label": "stub",
        "mirror": "stub", "channel": "stub",
        "task": {"name": None, "status": "idle", "started_at": None},
        "install": {"status": "done", "current": "", "error": ""},
        "daily": {}, "weekly": {}, "power": {}, "overview": {},
    }
    status.update(over)
    return status


def base_account() -> dict:
    return {
        "logged_in": True, "uid": "dom-stub", "account_label": "dom-stub", "profile_present": True,
        "authenticated": False, "checked_at": None, "mode": "manual", "reused": False,
        "status": "login_required", "status_text": "需登录", "method": "qr",
        "start": {"status": "logged_in", "reused": False, "reason": None, "checked_at": None,
                  "account_label": "dom-stub", "method": "qr"},
        "game": {"status": "login_required", "authorization": {}},
        "run": {"blocked_reason": None, "next_action": None},
    }


def base_tasks() -> list:
    return [
        {"id": "main", "name": "完整运行", "desc": "按固定顺序执行邮箱 → 活跃宝箱 → 月签到 / 一乐拉面"},
        {"id": "mail", "name": "邮箱", "desc": "领取邮件奖励"},
        {"id": "chest", "name": "活跃宝箱", "desc": "领取活跃宝箱"},
        {"id": "sign", "name": "月签到 / 一乐拉面", "desc": "签到与拉面领取"},
        {"id": "game_probe", "name": "采集游戏登录页画面", "desc": "零点击：只截一帧存 private/"},
        {"id": "game_manual", "name": "半自动游戏登录", "desc": "平台/协议/扫码由本人完成，程序零点击"},
    ]


class DomStubServer:
    """HTTP 桩：`GET /` 返回注入的真实页面，`/api/*` 固定应答并记录调用。"""

    def __init__(self, index_html: str, api: dict[str, object]):
        self.index_html = index_html
        self.api = dict(api)          # 路径（不含查询串）→ dict | list | bytes | int(状态码) | callable(method, body)
        self.calls: list[tuple[str, str, str]] = []   # (method, path_without_query, body)
        self.lock = threading.Lock()
        self.port = 0

    # ---- helpers -------------------------------------------------------------
    def count(self, path: str) -> int:
        with self.lock:
            return sum(1 for _, p, _ in self.calls if p == path)

    def bodies(self, path: str) -> list[str]:
        with self.lock:
            return [b for _, p, b in self.calls if p == path]

    def set(self, path: str, answer) -> None:
        self.api[path] = answer

    def reset(self) -> None:
        """清空调用记录：同一桩上先后加载两次页面（短/长虚拟时间预算）做对照时使用。"""
        with self.lock:
            self.calls = []

    # ---- HTTP ----------------------------------------------------------------
    def _serve(self, req) -> None:
        path = req.path.partition("?")[0]
        with self.lock:
            self.calls.append((req.command, path, ""))
        if path == "/":
            self._send(req, 200, self.index_html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if not path.startswith("/api/"):
            self._send(req, 404, b"not found", "text/plain; charset=utf-8")
            return
        length = int(req.headers.get("Content-Length") or 0)
        body = req.rfile.read(length).decode("utf-8", "replace") if length else ""
        with self.lock:
            self.calls[-1] = (req.command, path, body)
        ans = self.api.get(path)
        if callable(ans):
            ans = ans(req.command, body)
        if isinstance(ans, int):                     # 显式错误码（如 403）；测试计划禁止 401
            assert ans != 401, "桩不得返回 401（api() 会跳 /login）"
            self._send(req, ans, json.dumps({"error": "stub_%d" % ans}).encode("utf-8"), "application/json; charset=utf-8")
        elif isinstance(ans, bytes):
            self._send(req, 200, ans, "image/png")
        else:
            extra = {"X-Log-File": "dom-stub.log"} if path == "/api/logs" else {}
            self._send(req, 200, json.dumps(ans, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", extra)

    @staticmethod
    def _send(req, status: int, data: bytes, ctype: str, extra: dict | None = None) -> None:
        req.send_response(status)
        req.send_header("Content-Type", ctype)
        req.send_header("Content-Length", str(len(data)))
        req.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            req.send_header(key, value)
        req.end_headers()
        req.wfile.write(data)

    def __enter__(self):
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                stub._serve(self)

            def do_POST(self):
                stub._serve(self)

            def log_message(self, fmt, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def require_chrome() -> str:
    exe = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not exe:
        raise AssertionError("缺少 google-chrome / chromium（GitHub 托管 ubuntu-latest 与一次性 QA 容器均预装）")
    return exe


def run_probe(server: DomStubServer, probe_js: str, virtual_time_ms: int = 0, hash_fragment: str = "",
              settle_ms: int = 400, ready: str | None = None,
              settle_cap_ms: int | None = None) -> dict:
    """打开页面，等首屏请求沉淀后跑探针脚本，返回探针写回的 JSON。

    settle_ms：探针开始前的等待，让 init() 的首屏异步请求（/api/status、/api/account、/api/tasks、
    /api/schedule、/api/run、/api/tasks/diagnostics …）全部完成。virtual_time_ms：探针之后再让页面
    跑多久（观察轮询节奏）。
    ready：可选的 JS 表达式（布尔）。给了就改为**确定性等待**——先保底等 settle_ms（与既有口径
    完全一致），若 ready 仍为假再每 20ms 轮询，上限 settle_cap_ms（默认 1000）；到上限仍不成立就按当前
    DOM 记录（断言该红就红，不放宽）。不给则只有固定 settle_ms 沉睡，用于对调用次数敏感的轮询节奏对照。
    settle_cap_ms 是「保底之后的额外等待上限」，总预算不变。

    每次调用都是一次全新的页面加载（独立 user-data-dir，不共享 localStorage / 缓存）；桩的调用计数
    跨加载累计，需要对照时在两次调用之间 server.reset()。

    虚拟时间预算固定为 settle_ms + virtual_time_ms + 1500ms：--dump-dom 在 load 事件就 dump、不等异步
    探针，必须给预算；Chrome 虚拟时间在网络请求挂起时不前进，所以首屏请求序列与定时器触发点都是确定的。
    virtual_time_ms=0 时预算 ≤1900ms，2000ms 及以上的轮询定时器不会触发。

    确定性等待（ready）：预算不变——先照旧睡满 settle_ms，再轮询到 ready 为真；额外等待上限
    settle_cap_ms（默认 1000ms），给断言与 dump 留出 1500ms 预算尾。表达式不得含 </script>。
    """
    if settle_cap_ms is None:
        settle_cap_ms = 1000
    if ready is not None and "</script>" in ready:
        raise ValueError("ready 表达式不得包含 </script>")
    ready_js = "null" if ready is None else "() => (%s)" % ready
    chrome = require_chrome()
    probe = """
<script>
(async function () {
  function done(out) { document.body.setAttribute('data-dom-probe', JSON.stringify(out)); }
  try {
    const __readyFn = %s;
    await new Promise((r) => setTimeout(r, %d));
    if (__readyFn !== null) {
      const __t0 = Date.now();
      while (!__readyFn()) {
        if (Date.now() - __t0 >= %d) break;
        await new Promise((r) => setTimeout(r, 20));
      }
    }
    const out = await (async () => { const result = {}; %s
      return result; })();
    done(out);
  } catch (e) { done({__probe_error: String(e && e.stack || e)}); }
})();
</script>
""" % (ready_js, settle_ms, int(settle_cap_ms), probe_js)
    html = server.index_html.replace("</body>", probe + "</body>")
    server.index_html = html
    profile_dir = tempfile.mkdtemp(prefix="nd-dom-")
    env = dict(os.environ)
    env.setdefault("HOME", "/tmp")
    try:
        cmd = [chrome, "--headless", "--disable-gpu", "--no-sandbox", "--disable-background-networking",
               "--disable-sync", "--no-first-run", "--hide-scrollbars", "--force-device-scale-factor=1",
               "--window-size=1280,900", "--user-data-dir=%s" % profile_dir,
               "--virtual-time-budget=%d" % (settle_ms + virtual_time_ms + 1500),
               "--dump-dom", "http://127.0.0.1:%d/%s" % (server.port, hash_fragment)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
    finally:
        server.index_html = html.replace(probe, "")
        shutil.rmtree(profile_dir, ignore_errors=True)
    out = proc.stdout
    marker = 'data-dom-probe="'
    idx = out.find(marker)
    if idx < 0:
        raise AssertionError("探针结果未写回 DOM；chrome rc=%s stderr=%s\nstdout=%s" % (
            proc.returncode, proc.stderr[-800:], out[-800:]))
    result = json.loads(html_mod.unescape(out[idx + len(marker):out.find('"', idx + len(marker))]))
    if "__probe_error" in result:
        raise AssertionError("探针脚本抛错：%s" % result["__probe_error"])
    return result


def load_index_html(tmp_path: Path) -> str:
    """用真实 panel.Handler 渲染 GET /（空数据目录，无密码）。"""
    panel = load_panel(tmp_path / "data")
    with PanelServer(panel) as ps:
        status, _, body = ps.request("GET", "/")
    assert status == 200, status
    return body.decode("utf-8")

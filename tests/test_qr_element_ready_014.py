"""0.1.14 追加两项修复单测（Chief 放行条件）：
①QR_ELEMENT_JS 等 img.complete && naturalWidth>0（防裁白图）；
②cdp_screenshot 只截 start.qq.com 页面（防截 Chromium 新标签页「Web Store」）。
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
from pathlib import Path


def test_qr_element_js_requires_loaded_image() -> None:
    """0.1.14：QR 元素判定必须检查 IMG 已加载完成（complete+naturalWidth>0），
    否则点击后 ~1.45s 码图未画好就被裁成白图（Chief 真机复现实证）。"""
    from engine.start_cloud import StartCloudController

    js = StartCloudController.QR_ELEMENT_JS
    assert "complete" in js and "naturalWidth" in js, "必须等 img 加载完成"
    assert "IMG" in js, "加载检查须限定在 IMG 元素"
    # 红线：不得含码值/URL token
    for banned in ("login-platform/mobile.html", "?tk=", "二维码图像", "expire="):
        assert banned not in js


def test_qr_element_rect_skips_unready_img(tmp_path: Path) -> None:
    """未加载完成的 IMG 不应被当作二维码元素（返回 None → 下一轮重试而非裁白图）。"""
    from engine.start_cloud import StartCloudController

    ready = {"n": 0}

    class FakeFrame:
        def get_attribute(self, name):
            return "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=1" if name == "src" else ""

    class FakeDriver:
        class _Switch:
            def frame(self, f):  # noqa: ANN001
                pass

            def default_content(self):
                pass

        switch_to = _Switch()

        def find_elements(self, by, value):
            return [FakeFrame()]

        def execute_script(self, js, *args):
            ready["n"] += 1
            # 模拟未加载完成的 IMG → vis() 返回 false → 走 candidates（也为空）
            return {"candidates": []}

    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda m: None, browser="/usr/bin/chromium")
    ctl.driver = FakeDriver()
    assert ctl._qr_element_rect(285, 142) is None, "未就绪的码图不应返回裁剪 rect"
    assert ready["n"] >= 1


def load_panel(tmp: Path) -> object:
    os.environ["NARUTO_DATA_DIR"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_cdp_screenshot_only_start_page(monkeypatch, tmp_path: Path) -> None:
    """/api/live 只截 start.qq.com 页面：新标签页（Web Store）在首位时不得被截。"""
    panel = load_panel(tmp_path)
    calls = {"debug_port": 0, "ws_connect": 0}

    def fake_debug_port():
        calls["debug_port"] += 1
        return 9222

    def fake_urlopen(req, timeout=3):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps([
                    {"type": "page", "url": "chrome://newtab/", "webSocketDebuggerUrl": "ws://x/newtab"},
                    {"type": "page", "url": "https://start.qq.com/webgame/gamedetail/700724",
                     "webSocketDebuggerUrl": "ws://x/start"},
                ]).encode()
        return Resp()

    captured = {"conn": None}

    def fake_ws_connect(host, port, path):
        calls["ws_connect"] += 1
        captured["conn"] = (host, port, path)
        return object()

    def fake_ws_send(sock, payload):  # noqa: ANN001
        pass

    def fake_ws_recv(sock):  # noqa: ANN001
        return json.dumps({"id": 1, "result": {"data": base64.b64encode(b"JPEG").decode()}})

    monkeypatch.setattr(panel, "_debug_port", fake_debug_port)
    monkeypatch.setattr(panel.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(panel, "_ws_connect", fake_ws_connect)
    monkeypatch.setattr(panel, "_ws_send", fake_ws_send)
    monkeypatch.setattr(panel, "_ws_recv", fake_ws_recv)
    monkeypatch.setattr(panel, "append_log", lambda *a, **k: None)

    data = panel.cdp_screenshot()
    assert data == b"JPEG", "必须返回截图"
    assert calls["ws_connect"] == 1
    assert captured["conn"][2] == "/start", "必须连 START 页的 websocket，而非新标签页"


def test_cdp_screenshot_no_start_page_returns_none(monkeypatch, tmp_path: Path) -> None:
    """没有 start.qq.com 页面时返回 None（/api/live 404），绝不随便截一个页面。"""
    panel = load_panel(tmp_path)

    def fake_debug_port():
        return 9222

    def fake_urlopen(req, timeout=3):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps([
                    {"type": "page", "url": "chrome://newtab/", "webSocketDebuggerUrl": "ws://x/newtab"},
                    {"type": "page", "url": "https://example.com/", "webSocketDebuggerUrl": "ws://x/other"},
                ]).encode()
        return Resp()

    monkeypatch.setattr(panel, "_debug_port", fake_debug_port)
    monkeypatch.setattr(panel.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(panel, "append_log", lambda *a, **k: None)

    assert panel.cdp_screenshot() is None, "无 START 页必须返回 None（面板 404），不截非 START 页"

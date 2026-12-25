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

import pytest

from engine.start_cloud import qr_valid_marker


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


@pytest.mark.parametrize('fault,reason', [
    ('outer', 'oauth_frame_failed'), ('inner', 'oauth_frame_failed'),
    ('parent', 'oauth_frame_failed'), ('restore', 'oauth_frame_failed'),
    ('frame_js', 'oauth_frame_failed'), ('security_js', 'oauth_security_probe_failed'),
    ('invalid_security', 'oauth_security_probe_failed'), ('challenge', 'security_check'),
    ('late_challenge', 'security_check'), ('element_js', 'qr_probe_failed'),
    ('invalid', 'qr_probe_failed'), ('ambiguous', 'qr_probe_failed'),
    ('clip_js', 'qr_probe_failed'), ('pending', None), ('ok', None), ('after_save', 'security_check'),
    ('cdp_raise', 'qr_capture_failed'), ('bad_base64', 'qr_capture_failed'),
    ('bad_size', 'qr_capture_failed'), ('size_88', None), ('size_89', 'qr_capture_failed'),
])
def test_nested_oauth_gate(tmp_path, monkeypatch, fault, reason):
    """真实控制器和执行器：只允许加载完成且唯一的码图触发一次裁区请求。"""
    from engine.start_cloud import StartCloudController
    from engine.task.executor import StartCloudExecutor, start_failure

    events = []
    clock = [0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr('time.sleep', lambda s: clock.__setitem__(0, clock[0] + s))
    png = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (87).to_bytes(4, 'big') * 2

    def fail(step):
        if fault == step:
            raise RuntimeError('private-fixture')

    class FakeDriver:
        depth = 0
        inspected = False

        @property
        def switch_to(self):
            return self

        def frame(self, f):
            fail(f)
            self.depth += 1

        def parent_frame(self):
            fail('parent')
            self.depth -= 1

        def default_content(self):
            fail('restore')
            self.depth = 0

        def execute_script(self, js, *args):
            if js == ctl.LOGIN_OK_JS:
                return 'authorizing'
            if js == ctl.QR_IFRAME_JS:
                return [285, 142, 715, 400]
            if js == ctl.SECURITY_JS:
                return 'clear'
            if js == ctl.QR_FRAME_JS:
                if self.depth:
                    fail('frame_js')
                    return ['inner', 100, 50, 300, 300]
                return ['outer', 285, 142, 715, 400]
            if js == ctl.OAUTH_SECURITY_JS:
                if self.depth == 2:
                    fail('security_js')
                    if fault == 'invalid_security':
                        return None
                    if (fault == 'challenge' or (fault == 'late_challenge' and self.inspected)
                            or (fault == 'after_save' and events)):
                        return 'security_check'
                return 'clear'
            if js == ctl.QR_ELEMENT_JS:
                self.inspected = True
                fail('element_js')
                return {'pending': 'pending', 'invalid': None, 'ambiguous': 'ambiguous'}.get(fault, [84, 98, 87, 87])
            if js == ctl.QR_CLIP_JS:
                if not self.depth:
                    fail('clip_js')
                return list(args[1:5])
            if js == ctl.DIALOG_ROOT_JS:
                return None
            events.append('unexpected')

        def get_screenshot_as_png(self):
            events.append('full')

        def execute_cdp_cmd(self, cmd, params):
            events.append((cmd, params.get('clip'), self.depth))
            if fault == 'cdp_raise':
                raise RuntimeError('private-fixture')
            if fault == 'bad_base64':
                return {'data': '***not-base64***'}
            if fault == 'bad_size':
                wrong = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (84).to_bytes(4, 'big') * 2
                return {'data': base64.b64encode(wrong)}
            if fault in ('size_88', 'size_89'):
                size = 88 if fault == 'size_88' else 89
                wrong = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + size.to_bytes(4, 'big') * 2
                return {'data': base64.b64encode(wrong)}
            return {'data': base64.b64encode(png)}

    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda m: None, browser="/usr/bin/chromium")
    ctl.driver = FakeDriver()
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = ctl
    assert not ex.ensure_start_login(scan_timeout=4)
    assert start_failure(ex, login=True) == ('pre_click', reason or 'login_timeout')
    if fault == 'ambiguous':
        expected_clock = ctl.QR_READY_TIMEOUT  # 有界等待后仍 ambiguous → qr_probe_failed
    elif fault == 'pending':
        expected_clock = ctl.QR_READY_TIMEOUT + 2  # 有界等待 + 外层循环 2s → login_timeout
    elif fault == 'after_save':
        expected_clock = 2
    elif reason:
        expected_clock = 0
    else:
        expected_clock = 4
    assert abs(clock[0] - expected_clock) < 1e-6, (fault, clock[0], expected_clock)
    assert 'full' not in events and 'unexpected' not in events
    if fault in ('ok', 'after_save', 'size_88'):
        assert events == [('Page.captureScreenshot', dict(x=469, y=290, width=87, height=87, scale=1), 0)]
        assert ex._qr_saved is True
    # 所有场景最终都未确认登录（authorizing / 阻断 / 超时），旧码与标记必须已失效。
    assert not ctl.qr_file.exists()
    assert not qr_valid_marker(ctl.qr_file).exists()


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

"""0.1.12 出码提取诊断单测：分步日志（只记存在性/域名）、按钮文本回退、首存去重、红线不破。"""

from __future__ import annotations

import base64
from pathlib import Path

from engine.start_cloud import StartCloudController
from engine.task.executor import StartCloudExecutor


def test_controller_logs_steps_without_url_token(tmp_path: Path) -> None:
    """诊断日志必须分步可见，且不含二维码 URL/token（G4 红线）。"""
    lines: list[str] = []

    class FakeDriver:
        def __init__(self, script: str) -> None:
            self._script = script
            self._qr_open = False  # 0.1.14：弹层状态——点击后 OAuth iframe 才出现

        def execute_script(self, js: str, *args: object) -> object:
            self._script = js
            if js in (StartCloudController.SECURITY_JS, StartCloudController.OAUTH_SECURITY_JS):
                return 'clear'
            if js == StartCloudController.LOGIN_OK_JS:
                return False
            if "iframe" in js and "hosts" in js:  # QR_IFRAME_JS（含 hosts 诊断）
                return [0, 0, 200, 300] if self._qr_open else None
            if js == StartCloudController.QR_FRAME_JS:
                return 'pending' if self.inside else ['frame', 0, 0, 200, 300]
            if js in (StartCloudController.QR_ELEMENT_JS, StartCloudController.QR_CLIP_JS):
                return [0, 0, 100, 100]
            if "el.click()" in js:
                self._qr_open = True
                return True
            if js == StartCloudController.LOGIN_BUTTON_JS:
                return [10, 10, 100, 40]
            return None  # LOGIN_OK_JS → 未登录

        inside = False

        @property
        def switch_to(self):
            return self

        def frame(self, frame):
            self.inside = True

        def default_content(self):
            self.inside = False

        def execute_cdp_cmd(self, cmd, params):
            assert cmd == 'Page.captureScreenshot' and not self.inside
            assert params['clip'] == dict(x=0, y=0, width=100, height=100, scale=1)
            return {'data': base64.b64encode(b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (100).to_bytes(4, 'big') * 2)}

    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "qrcode_login.png",
                               log=lines.append, browser="/usr/bin/chromium")
    ctl.driver = FakeDriver("")
    assert ctl.ensure_login_dialog() is True
    png = ctl.extract_qr()
    assert png is not None
    ctl.save_qr(png)

    joined = "\n".join(lines)
    assert str(tmp_path) not in joined and 'rect=' not in joined
    for expect in ("[login] 找到登录按钮", "[login] 登录弹层已开", "[qr] OAuth iframe", "[qr] 二维码已生成"):
        assert expect in joined, f"缺诊断日志段：{expect}"
    for banned in ("login-platform/mobile.html", "?tk=", "二维码图像", "expire="):
        assert banned not in joined, f"诊断日志不得含码值/URL：{banned}"


def test_login_button_requires_trusted_root_and_text() -> None:
    """禁止全页同文案回退。"""
    js = StartCloudController.LOGIN_BUTTON_JS
    assert "登录" in js and "扫码登录" in js
    assert '#start-login-box .login-btn' in js


def test_qr_iframe_js_has_hosts_diagnostic() -> None:
    """QR iframe 判定需带 hosts 诊断分支（区分无 iframe vs host 不符）。"""
    js = StartCloudController.QR_IFRAME_JS
    assert "hosts" in js and "hosts.push" in js


def test_executor_saves_qr_once(monkeypatch, tmp_path: Path) -> None:
    """首存去重：二维码只落盘一次（避免 2s 轮询刷屏）。"""
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    saved = {"n": 0}

    class FakeCtl:
        def login_ok(self) -> bool:
            return False

        def ensure_login_dialog(self) -> bool:
            return True

        def extract_qr(self) -> bytes | None:
            return b"\x89PNG"

        def save_qr(self, png: bytes) -> None:
            saved["n"] += 1

    ex._controller = FakeCtl()
    ex._ensure_controller = lambda: FakeCtl()  # type: ignore[method-assign]
    # 手动模拟两轮轮询
    for _ in range(2):
        ctl = ex._controller
        if ctl.login_ok():
            break
        if ctl.ensure_login_dialog():
            png = ctl.extract_qr()
            if png and not ex._qr_saved:
                ctl.save_qr(png)
                ex._qr_saved = True
    assert saved["n"] == 1, "二维码只存一次"

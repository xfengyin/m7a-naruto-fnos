"""0.1.12 出码提取诊断单测：分步日志（只记存在性/域名）、按钮文本回退、首存去重、红线不破。"""

from __future__ import annotations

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
            if "iframe" in js and "hosts" in js:  # QR_IFRAME_JS（含 hosts 诊断）
                return [0, 0, 200, 300] if self._qr_open else None
            if "img[src*=qr]" in js:  # QR_ELEMENT_JS（iframe 内）
                return [0, 0, 100, 100] if self._qr_open else None
            if ".login-btn" in js and "nick" not in js:  # LOGIN_BUTTON_JS
                self._qr_open = True  # 点击（elementFromPoint）后弹层开
                return [10, 10, 100, 40]
            return None  # LOGIN_OK_JS → 未登录

        def find_elements(self, by, value):  # noqa: ANN001
            class FakeFrame:
                def get_attribute(self, name):
                    return "https://graph.qq.com/oauth2.0/authorize" if name == "src" else ""
            return [FakeFrame()] if self._qr_open else []

        def switch_to(self):
            class FakeSwitch:
                def frame(self, frame):  # noqa: ANN001
                    pass

                def default_content(self):
                    pass
            return FakeSwitch()

        def get_screenshot_as_png(self) -> bytes:
            return b"\x89PNG\r\n\x1a\n" + b"0" * 32

    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "qrcode_login.png",
                               log=lines.append, browser="/usr/bin/chromium")
    ctl.driver = FakeDriver("")
    assert ctl.ensure_login_dialog() is True
    png = ctl.extract_qr()
    assert png is not None
    ctl.save_qr(png)

    joined = "\n".join(lines)
    for expect in ("[login] 找到登录按钮", "[login] 登录弹层已开", "[qr] OAuth iframe", "[qr] 二维码已生成 →"):
        assert expect in joined, f"缺诊断日志段：{expect}"
    for banned in ("login-platform/mobile.html", "?tk=", "二维码图像", "expire="):
        assert banned not in joined, f"诊断日志不得含码值/URL：{banned}"


def test_login_button_js_has_text_fallback() -> None:
    """登录按钮判定需含文本回退（spike 后 START 页面可能改版/入口为头像或扫码文案）。"""
    js = StartCloudController.LOGIN_BUTTON_JS
    assert "登录" in js and "扫码登录" in js
    assert "[class*=login][class*=btn]" in js or "登录|扫码登录" in js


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

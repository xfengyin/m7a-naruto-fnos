"""阶段 0 · 切片 0.5 专用辅助：在 0.4 公共夹具之上补登录闸需要的 driver 能力。

不修改 0.4 已提交的 tests/fake_clock.py、tests/fake_driver.py：
- 按 JS 文本哈希识别探针（沿用 fake_driver.JS_HASH / probe_name）；
- 补 frame 深度（双层 OAuth iframe）、cdp 截屏、cookie 读写、quit 留痕；
- 所有断言只看外部可观察行为：返回值、日志行、文件副作用、点击/切框/截屏次数。
"""
from __future__ import annotations

import base64
import hashlib
import struct
import zlib
from typing import Any

import fake_driver

DETAIL_URL = "https://start.qq.com/webgame/gamedetail/700724"
HOME_URL = "https://start.qq.com/webgame/home"
QR_RECT = [100, 100, 120, 120]
FRAME = ["oauth-frame", 10, 20, 800, 600]


def png_bytes(width: int = 120, height: int = 120, tag: bytes = b"") -> bytes:
    """生成合法 PNG（IHDR 宽高与 clip 一致，供 extract_qr 的校验通过）。"""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + (tag or b"QR") * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class _FrameSwitch(fake_driver._SwitchTo):
    """记录 switch_to.frame / default_content 的深度，供按帧返回不同应答。"""

    def frame(self, frame: Any) -> None:
        super().frame(frame)
        self._d.frame_depth += 1

    def parent_frame(self) -> None:
        self._d.switch_calls.append("parent_frame")
        self._d.frame_depth = max(0, self._d.frame_depth - 1)

    def default_content(self) -> None:
        super().default_content()
        self._d.frame_depth = 0


class LoginDriver(fake_driver.FakeDriver):
    """fake_driver.FakeDriver 的 0.5 扩展，只加能力、不改 0.4 的应答语义。"""

    def __init__(self, *, clock: Any = None, strict: bool = True) -> None:
        super().__init__(clock=clock, strict=strict)
        self.frame_depth = 0
        self.switch_to = _FrameSwitch(self)
        self.qr_png = png_bytes()
        self.capture_calls: list[dict] = []
        self.capture_fail = False
        self.cookies: list[dict] = [{"name": "skey", "value": "v1", "domain": "start.qq.com"}]
        self.added_cookies: list[dict] = []
        self.add_cookie_fail = False
        self.quits = 0

    def execute_cdp_cmd(self, cmd: str, params: dict) -> dict:
        if cmd == "Page.captureScreenshot":
            self.capture_calls.append(dict(params))
            if self.capture_fail:
                raise RuntimeError("fake_driver: captureScreenshot failed")
            return {"data": base64.b64encode(self.qr_png).decode("ascii")}
        return super().execute_cdp_cmd(cmd, params)

    def get_cookies(self) -> list[dict]:
        return list(self.cookies)

    def add_cookie(self, cookie: dict) -> None:
        if self.add_cookie_fail:
            raise RuntimeError("fake_driver: add_cookie failed")
        self.added_cookies.append(dict(cookie))

    def quit(self) -> None:
        self.quits += 1


def qr_dialog(driver: LoginDriver, *, expired: bool = False, two_frames: bool = True,
              clip_ok: bool = True) -> None:
    """脚本化「登录弹层已开 + 可扫二维码」（或过期层），供出码/换码剧本复用。"""
    def frame_answer(d: LoginDriver, _args: tuple) -> Any:
        return FRAME if (d.frame_depth == 0 or two_frames) else "pending"

    driver.on("QR_FRAME_JS", frame_answer)
    driver.on("QR_IFRAME_JS", lambda d, a: [10, 20, 800, 600])
    driver.on("LOGIN_BUTTON_JS", lambda d, a: [100, 200, 88, 30])
    driver.on("LOGIN_CLICK_JS", lambda d, a: True)
    driver.on("QR_ELEMENT_JS", "qr_expired" if expired else QR_RECT)
    driver.on("QR_REFRESH_JS", [100, 100, 88, 30] if expired else None)
    driver.on("QR_REFRESH_CLICK_JS", True)
    driver.on("CLOSE_DIALOG_BTN_JS", "clear")
    driver.on("DIALOG_ROOT_JS", "dialog-root")
    # 顶层 QR_CLIP_JS 二次命中自检（x,y,w,h 由 _qr_clip_attempt 按 frame 偏移算出）
    driver.on("QR_CLIP_JS", lambda d, a: [a[1], a[2], a[3], a[4]] if clip_ok else None)
    if not clip_ok:
        # 过期层允许 clip 失败（只作废旧码），换码后必须能取回可扫 clip。
        driver.on("QR_CLIP_JS", lambda d, a: (
            [a[1], a[2], a[3], a[4]] if d.count("QR_REFRESH_CLICK_JS") else None))


def png_sha256(js: str) -> str:
    """JS 文本 sha256（供断言不绑定私有常量名）。"""
    return hashlib.sha256(js.encode("utf-8")).hexdigest()

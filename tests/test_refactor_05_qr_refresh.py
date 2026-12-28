"""阶段 0 · 切片 0.5：二维码刷新与 OAuth 弹层特征测试（C05–C17）。

入口为 StartCloudController.refresh_expired_qr() / ensure_login_dialog() /
close_login_dialog() 等公开方法；断言只看返回值、login_block / login_pending()、点击与切框次数、
诊断日志行，不绑定行号与私有函数名。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import fake_clock
import fake_driver
import refactor_05_kit as kit
from engine.start_cloud import StartCloudController

FRAME = kit.FRAME
QR_RECT = kit.QR_RECT


class Ctler:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.clock = fake_clock.install(monkeypatch)
        self.lines: list[str] = []
        self.driver = kit.LoginDriver(clock=self.clock)
        self.driver.windows["h-detail"].url = kit.DETAIL_URL
        self.ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "qrcode_login.png",
                                        browser="/usr/bin/chromium", log=self.lines.append)
        self.ctl.driver = self.driver

    def dialog(self, *, expired: bool = True, two_frames: bool = True) -> None:
        kit.qr_dialog(self.driver, expired=expired, two_frames=two_frames, clip_ok=True)


# ---------------------------------------------------------------- C05–C13：refresh_expired_qr

def test_c05_second_frame_pending_returns_false_without_click(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    """C05：第二层 frame 返回 pending → 返回 False、login_block=None、点击 0。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_FRAME_JS", lambda d, a: "pending" if d.frame_depth == 0 else FRAME)
    c.driver.on("QR_REFRESH_JS", [100, 100, 88, 30])
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block is None
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0


def test_c06_frame_ambiguous_returns_false_without_click(monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
    """C06：frame ambiguous → 返回 False、login_block=None、点击 0。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_FRAME_JS", "ambiguous")
    c.driver.on("QR_REFRESH_JS", [100, 100, 88, 30])
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block is None
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0


@pytest.mark.parametrize("bad_frame", [None, [1, 2, 3], [None, 10, 20, 800, 600]])
def test_c07_bad_frame_shape_returns_false_without_click(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path, bad_frame: Any) -> None:
    """C07：frame 形状不对（pending / None / 长度不对 / 首元素 None）→ 返回 False、点击 0。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_FRAME_JS", lambda d, a: bad_frame if d.frame_depth == 0 else FRAME)
    c.driver.on("QR_REFRESH_JS", [100, 100, 88, 30])
    assert c.ctl.refresh_expired_qr() is False
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0


def test_c08_safe_page_failure_blocks_without_click(monkeypatch: pytest.MonkeyPatch,
                                                     tmp_path: Path) -> None:
    """C08：切进 OAuth frame 后安全探测失败 → oauth_security_probe_failed、点击 0、退框。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("OAUTH_SECURITY_JS", "ambiguous")
    c.driver.on("QR_REFRESH_JS", [100, 100, 88, 30])
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block == "oauth_security_probe_failed"
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0
    assert "default_content" in c.driver.switch_calls


def test_c09_refresh_control_hits_security_check(monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path) -> None:
    """C09：刷新控件命中安全验证 → login_block=security_check、点击 0。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_REFRESH_JS", "security_check")
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block == "security_check"
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0


@pytest.mark.parametrize("bad_target", [None, [1, 2, 3], "pending", {"x": 1}])
def test_c10_refresh_target_not_rect_returns_false(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path, bad_target: Any) -> None:
    """C10：目标不是矩形 → 返回 False、点击 0、不写 login_block。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_REFRESH_JS", bad_target)
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block is None
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0


def test_c11_click_script_false_never_marks_clicked(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    """C11：点击脚本返回假 → 不标记 qr_refresh_clicked、不等待恢复、点击脚本仅调用 1 次。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_REFRESH_JS", [100, 100, 88, 30])
    c.driver.on("QR_REFRESH_CLICK_JS", False)
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.qr_refresh_clicked is False
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 1
    assert c.driver.count("QR_ELEMENT_JS") == 0
    assert "[qr] 二维码已过期，已点一次刷新控件换码" not in c.lines


def test_c12_login_block_during_wait_stops_immediately(monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    """C12：点后等待中出现 login_block → 立即返回 False、不再等 QR_ELEMENT_JS 恢复。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_REFRESH_JS", [100, 100, 88, 30])
    def element_then_block(d: kit.LoginDriver, _args: tuple) -> Any:
        if d.count("QR_ELEMENT_JS") >= 2:
            c.ctl.login_block = "security_check"
        return "ambiguous"

    c.driver.on("QR_ELEMENT_JS", element_then_block)
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block == "security_check"
    assert c.ctl.qr_refresh_clicked is True
    assert c.driver.count("QR_ELEMENT_JS") == 2
    assert "[qr] 已取到刷新后的新二维码" not in c.lines


def test_c13_probe_exception_returns_false_with_default_block(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    """C13：刷新控件探测抛异常 → 返回 False、点击 0、退框、不写 security_check。"""
    c = Ctler(monkeypatch, tmp_path)
    c.dialog()
    c.driver.on("QR_REFRESH_JS", lambda d, a: (_ for _ in ()).throw(RuntimeError("probe down")))
    assert c.ctl.refresh_expired_qr() is False
    assert c.ctl.login_block is None
    assert c.driver.count("QR_REFRESH_CLICK_JS") == 0
    assert "default_content" in c.driver.switch_calls


# ---------------------------------------------------------------- C14–C17：OAuth 弹层与关闭

def test_c14_ensure_login_dialog_idempotent_when_open(monkeypatch: pytest.MonkeyPatch,
                                                      tmp_path: Path) -> None:
    """C14：弹层已开不重开、不重点登录按钮；登录态保持 signed_out。"""
    c = Ctler(monkeypatch, tmp_path)
    c.driver.on("LOGIN_OK_JS", False)
    c.driver.on("LOGIN_PENDING_JS", False)
    kit.qr_dialog(c.driver)
    assert c.ctl.ensure_login_dialog() is True
    assert c.ctl.ensure_login_dialog() is True
    assert c.driver.count("LOGIN_CLICK_JS") == 0
    assert c.ctl.login_state == "signed_out"
    assert c.ctl.login_block is None


def test_c15_ensure_login_dialog_opens_once_then_idempotent(monkeypatch: pytest.MonkeyPatch,
                                                            tmp_path: Path) -> None:
    """C15：未开时点一次登录按钮开弹层；随后重复调用幂等，不重复点击。"""
    c = Ctler(monkeypatch, tmp_path)
    c.driver.on("LOGIN_OK_JS", False)
    c.driver.on("LOGIN_PENDING_JS", False)
    c.driver.on("QR_IFRAME_JS", None)
    c.driver.on("LOGIN_BUTTON_JS", [100, 200, 88, 30])
    c.driver.on("LOGIN_CLICK_JS", True)

    def iframe_after_click(d: kit.LoginDriver, _args: tuple) -> Any:
        return [10, 20, 800, 600] if d.count("LOGIN_CLICK_JS") else None

    c.driver.on("QR_IFRAME_JS", iframe_after_click)
    kit.qr_dialog(c.driver, expired=False)
    c.driver.on("QR_IFRAME_JS", iframe_after_click)
    assert c.ctl.ensure_login_dialog() is True
    assert c.ctl.ensure_login_dialog() is True
    assert c.driver.count("LOGIN_CLICK_JS") == 1
    assert "[login] 登录弹层已开" in c.lines


def test_c16_oauth_guard_child_security_check_blocks_close(monkeypatch: pytest.MonkeyPatch,
                                                           tmp_path: Path) -> None:
    """C16：OAuth 子框内安全提示 → close_login_dialog 拒绝关闭，login_block=security_check、点击 0。"""
    c = Ctler(monkeypatch, tmp_path)
    c.driver.on("LOGIN_OK_JS", False)
    c.driver.on("LOGIN_PENDING_JS", True)
    kit.qr_dialog(c.driver, expired=False)
    c.driver.on("OAUTH_SECURITY_JS", lambda d, a: "security_check" if d.frame_depth > 0 else "clear")
    assert c.ctl.login_pending() is True
    assert c.ctl.close_login_dialog() is False
    assert c.ctl.login_block == "security_check"
    assert c.driver.count("CLOSE_DIALOG_BTN_JS") == 0


def test_c17_close_login_dialog_failure_not_treated_as_closed(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    """C17：关闭控件始终 waiting → 不视为已关闭，login_block=blocked_by_overlay，未点鼠标。"""
    c = Ctler(monkeypatch, tmp_path)
    c.driver.on("LOGIN_OK_JS", False)
    c.driver.on("LOGIN_PENDING_JS", True)
    kit.qr_dialog(c.driver, expired=False, two_frames=False)
    c.driver.on("CLOSE_DIALOG_BTN_JS", "waiting")
    assert c.ctl.close_login_dialog() is False
    assert c.ctl.login_block == "blocked_by_overlay"
    assert c.driver.count("CLOSE_DIALOG_BTN_JS") == 13
    assert c.driver.clicks() == 0
    assert "[login] 登录弹层仍在，停止本轮，未启动游戏" in c.lines

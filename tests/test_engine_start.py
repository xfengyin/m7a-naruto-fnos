"""引擎层（START 协议层）单测：参数白名单、出码红线、路径常量、逻辑（CI 无浏览器）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.start_cloud import (
    FORBIDDEN_MARKERS,
    GAME_ENTRY_URL,
    START_URL,
    StartCloudController,
    assert_no_bypass,
    resolve_browser,
)


def test_start_constants_point_at_fire_naruto_game() -> None:
    assert "700724" in START_URL
    assert "arm-game" in GAME_ENTRY_URL
    assert "naruto" in START_URL.lower() or "start.qq.com" in START_URL


def test_browser_args_have_no_bypass_flags(tmp_path: Path) -> None:
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    argv = ctl.browser_args()
    assert_no_bypass(argv)  # 参数白名单：出现绕过项即抛
    for bad in ("automationcontrolled", "excludeswitches", "enable-automation", "stealth"):
        assert not any(bad in a.lower() for a in argv), f"不得出现绕过参数：{bad}"
    assert "--naruto-daily-engine" in argv, "面板 _debug_port 靠引擎标记抓帧"
    assert any(a.startswith("--remote-debugging-port=") for a in argv)


def test_assert_no_bypass_rejects_forbidden() -> None:
    with pytest.raises(Exception):
        assert_no_bypass(["--disable-blink-features=AutomationControlled"])
    with pytest.raises(Exception):
        assert_no_bypass(["--excludeSwitches=enable-automation"])


def test_resolve_browser_uses_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = tmp_path / "chrome"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("NARUTO_BROWSER", str(fake))
    assert resolve_browser() == str(fake)


def test_save_qr_writes_private_0700(tmp_path: Path) -> None:
    private = tmp_path / "private"
    qr = private / "qrcode_login.png"
    ctl = StartCloudController(data_dir=tmp_path, qr_file=qr)
    ctl.save_qr(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    assert qr.is_file(), "二维码必须写入 private/"
    assert qr.read_bytes().startswith(b"\x89PNG")
    assert private.stat().st_mode & 0o777 == 0o700
    assert qr.stat().st_mode & 0o777 == 0o600


def test_login_js_constants_exist() -> None:
    assert "graph.qq.com" in StartCloudController.QR_IFRAME_JS
    assert ".login-btn" in StartCloudController.LOGIN_BUTTON_JS
    assert "webgame/gamedetail/700724" in StartCloudController.LOGIN_OK_JS
    assert "blocked_by_overlay" in StartCloudController.LOGIN_OK_JS
    assert "about:blank" in StartCloudController.LOGIN_OK_JS
    assert "account_selector_unverified" not in StartCloudController.LOGIN_OK_JS

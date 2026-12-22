"""0.1.14 登录闸稳定化单测：幂等不重开、首存不重裁、QR 过期才刷新、日志收敛。"""

from __future__ import annotations

import time
from pathlib import Path

from engine.start_cloud import StartCloudController
from engine.task.executor import QR_REFRESH_SECONDS, StartCloudExecutor


def test_ensure_login_dialog_idempotent_no_reclick(tmp_path: Path) -> None:
    """弹层已开时 ensure_login_dialog 不再点登录按钮（0.1.14 幂等核心）。"""
    lines: list[str] = []
    clicks = {"n": 0}

    class FakeDriver:
        _open = False

        def execute_script(self, js: str, *args: object) -> object:
            if js == StartCloudController.SECURITY_JS:
                return 'clear'
            if js == StartCloudController.LOGIN_OK_JS:
                return False
            if "elementFromPoint" in js:  # 点击登录按钮 → 弹层开
                FakeDriver._open = True
                clicks["n"] += 1
                return True
            if "iframe" in js and "hosts" in js:  # QR_IFRAME_JS
                return [0, 0, 200, 300] if FakeDriver._open else None
            if js == StartCloudController.LOGIN_BUTTON_JS:  # LOGIN_BUTTON_JS
                return [10, 10, 100, 40]
            return None  # LOGIN_OK_JS → 未登录

    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lines.append, browser="/usr/bin/chromium")
    ctl.driver = FakeDriver()

    # 第一次：未开 → 点击
    assert ctl.ensure_login_dialog() is True
    assert clicks["n"] == 1, "第一次必须点击登录"
    # 再轮询：已开 → 幂等，不再点击、不再刷日志
    assert ctl.ensure_login_dialog() is True
    assert ctl.ensure_login_dialog() is True
    assert clicks["n"] == 1, "弹层已开不得重复点击"
    joined = "\n".join(lines)
    assert joined.count("找到登录按钮") == 1, "点击日志只记一次（不刷屏）"


def test_login_gate_no_recrop_after_first_save(monkeypatch, tmp_path: Path) -> None:
    """首存后稳定等待只轮询 login_ok，不重开弹层、不重裁图（extract 只调一次）。"""
    calls = {"dialog": 0, "extract": 0, "save": 0, "login_ok": 0}

    class StableCtl:
        def driver_alive(self) -> bool:
            return True

        def relaunch(self, *, headless: bool = True) -> bool:
            return True

        def login_ok(self) -> bool:
            calls["login_ok"] += 1
            return False  # 一直未扫码

        def ensure_login_dialog(self) -> bool:
            calls["dialog"] += 1
            return True

        def extract_qr(self) -> bytes | None:
            calls["extract"] += 1
            return b"\x89PNG"

        def save_qr(self, png: bytes) -> None:
            calls["save"] += 1

    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = StableCtl()
    ex._ensure_controller = lambda: StableCtl()  # type: ignore[method-assign]
    ex.ensure_start_login(scan_timeout=6)  # ~3 轮轮询
    assert calls["dialog"] == 1, "弹层只开一次"
    assert calls["extract"] == 1, "首存后不得每轮重裁图"
    assert calls["save"] == 1, "二维码只存一次（首存去重）"


def test_login_gate_qr_refresh_after_interval(monkeypatch, tmp_path: Path) -> None:
    """QR 过期后才重提刷新（间隔 QR_REFRESH_SECONDS），常态不刷。"""
    calls = {"extract": 0, "save": 0}

    class ExpiringCtl:
        def driver_alive(self) -> bool:
            return True

        def login_ok(self) -> bool:
            return False

        def ensure_login_dialog(self) -> bool:
            return True

        def extract_qr(self) -> bytes | None:
            calls["extract"] += 1
            return b"\x89PNG"

        def save_qr(self, png: bytes) -> None:
            calls["save"] += 1

    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = ExpiringCtl()
    ex._ensure_controller = lambda: ExpiringCtl()  # type: ignore[method-assign]
    # 首次提码
    ex.ensure_start_login(scan_timeout=4)
    assert calls["extract"] == 1
    # 模拟时间流逝超过刷新间隔 → 下一轮轮询应重提刷新
    ex._qr_saved_at = time.monotonic() - QR_REFRESH_SECONDS - 1  # 相对时间（CI 新 VM uptime<90s 时绝对 0 不够旧）
    ex.ensure_start_login(scan_timeout=4)
    assert calls["extract"] == 2, "过期后应重提一次刷新"
    assert calls["save"] == 2


def test_login_gate_relaunch_resets_qr(monkeypatch, tmp_path: Path) -> None:
    """浏览器重启后 QR 状态重置：重新开弹层提码（不保留旧码）。"""
    calls = {"relaunch": 0, "dialog": 0, "extract": 0}

    class CrashCtl:
        _dead_first = True

        def driver_alive(self) -> bool:
            if CrashCtl._dead_first:
                return False
            return True

        def relaunch(self, *, headless: bool = True) -> bool:
            calls["relaunch"] += 1
            CrashCtl._dead_first = False
            return True

        def login_ok(self) -> bool:
            return False

        def ensure_login_dialog(self) -> bool:
            calls["dialog"] += 1
            return True

        def extract_qr(self) -> bytes | None:
            calls["extract"] += 1
            return b"\x89PNG"

        def save_qr(self, png: bytes) -> None:
            pass

    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._qr_saved = True  # 假设重启前已存过码
    ex._controller = CrashCtl()
    ex._ensure_controller = lambda: CrashCtl()  # type: ignore[method-assign]
    ex.ensure_start_login(scan_timeout=6)
    assert calls["relaunch"] == 1
    assert calls["dialog"] >= 1, "重启后必须重新开弹层"
    assert calls["extract"] >= 1, "重启后必须重新提码"


def test_qr_refresh_interval_defined() -> None:
    """QR 刷新间隔常量存在且在扫码超时内（保证用户有码可扫）。"""
    assert QR_REFRESH_SECONDS > 0
    assert QR_REFRESH_SECONDS < 180, "QQ 登录码约 2 分钟过期，刷新须早于过期"

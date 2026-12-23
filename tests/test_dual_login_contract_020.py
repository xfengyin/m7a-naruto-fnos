"""0.1.20 双登录/账号/授权服务端契约测试（黑盒 HTTP 层）。

这些用例按架构师 0.1.20 契约编写，实施完成后应在集成 CI 中通过。
不启动浏览器、不访问真实网络；所有状态均在 tmp_path 中隔离。
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_panel(tmp_path: Path):
    os.environ["NARUTO_DATA_DIR"] = str(tmp_path)
    import importlib.util

    spec = importlib.util.spec_from_file_location("panel_020_contract", ROOT / "app" / "panel" / "panel.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeHandler:
    def __init__(self, path: str, body: dict | str | None = None) -> None:
        self.path = path
        self.body = json.dumps(body) if isinstance(body, dict) else (body or "")
        self.headers = {
            "Content-Length": str(len(self.body.encode("utf-8"))),
            "Content-Type": "application/json",
        }
        self.rfile = io.BytesIO(self.body.encode("utf-8"))
        self.sent = None

    def is_authed(self) -> bool:
        return True

    def read_body(self, limit: int = 1024 * 1024) -> str:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            return ""
        return self.rfile.read(length).decode("utf-8", "replace")

    def send_json(self, status: int, payload: dict) -> None:
        self.sent = ("json", status, payload)

    def send_text(self, status: int, text: str, ctype: str | None = None, headers: dict | None = None) -> None:
        self.sent = ("text", status, text)

    def send_bytes(self, status: int, data: bytes, content_type: str = "text/plain") -> None:
        self.sent = ("bytes", status, data)

    def redirect(self, location: str, cookie: str | None = None) -> None:  # pragma: no cover
        self.sent = ("redirect", 302, location)


def _get(panel, path: str):
    h = FakeHandler(path)
    panel.Handler.do_GET(h)  # type: ignore[attr-defined]
    assert h.sent is not None and h.sent[0] == "json", h.sent
    return h.sent[1], h.sent[2]


def _post(panel, path: str, body: dict | str):
    h = FakeHandler(path, body)
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    assert h.sent is not None, "POST 没有返回"
    return h.sent[1], h.sent[2]


def test_account_contract_dual_login_layers(tmp_path: Path) -> None:
    panel = _load_panel(tmp_path)
    status, data = _get(panel, "/api/account")
    assert status == 200 and isinstance(data, dict)
    assert data.get("mode") == "single"
    assert isinstance(data.get("start"), dict) and isinstance(data.get("game"), dict)
    assert isinstance(data.get("run"), dict)
    start, game, run = data["start"], data["game"], data["run"]
    assert start.get("status") in {
        "unknown", "signed_out", "checking", "qr_waiting", "authorizing", "logged_in", "blocked"
    }
    assert game.get("status") in {
        "unknown", "signed_out", "login_required", "awaiting_choice", "applying",
        "qr_waiting", "main_screen_detected", "authenticated", "blocked"
    }
    assert isinstance(game.get("authorization"), dict)
    assert game["authorization"].get("click_authorized") is False
    assert game["authorization"].get("authorized_platform") is None
    assert game.get("last_platform") is None
    assert game.get("account_label") is None
    assert "logged_in" not in data and "uid" not in data
    for key in ("run_id", "stage", "substage", "manual_hint"):
        assert key in run, f"run 缺少 {key}"
    text = json.dumps(data, ensure_ascii=False).lower()
    for forbidden in ("password", "cookie", "token", "qrcode"):
        assert forbidden not in text, f"账号状态不得包含 {forbidden}"


def test_preferred_platform_and_authorization_persistence(tmp_path: Path) -> None:
    panel = _load_panel(tmp_path)
    # 平台偏好只保存偏好，不自动授权
    status, _ = _post(panel, "/api/account/game/preferred-platform", {"request_id": "c1", "platform": "android_qq"})
    assert 200 <= status < 300
    _, data = _get(panel, "/api/account")
    assert data["game"]["last_platform"] == "android_qq"
    assert data["game"]["authorization"]["click_authorized"] is False

    # 非法平台拒绝且不覆盖最近平台
    status, _ = _post(panel, "/api/account/game/preferred-platform", {"request_id": "c2", "platform": "windows_qq"})
    assert 400 <= status < 500
    _, data = _get(panel, "/api/account")
    assert data["game"]["last_platform"] == "android_qq"

    # 授权必须明确 agree_protocol=true
    status, _ = _post(panel, "/api/account/game/authorization", {"request_id": "c3", "platform": "android_qq"})
    assert 400 <= status < 500
    _, data = _get(panel, "/api/account")
    assert data["game"]["authorization"]["click_authorized"] is False

    status, _ = _post(panel, "/api/account/game/authorization", {"request_id": "c4", "platform": "android_qq", "agree_protocol": True})
    assert 200 <= status < 300
    _, data = _get(panel, "/api/account")
    auth = data["game"]["authorization"]
    assert auth["click_authorized"] is True
    assert auth["authorized_platform"] == "android_qq"
    assert auth.get("consent_version")
    assert auth.get("authorized_at")

    # 重启（重新加载面板模块）后平台与授权保留
    panel2 = _load_panel(tmp_path)
    _, data = _get(panel2, "/api/account")
    assert data["game"]["last_platform"] == "android_qq"
    assert data["game"]["authorization"]["click_authorized"] is True

    # 换平台不继承旧授权
    status, _ = _post(panel2, "/api/account/game/preferred-platform", {"request_id": "c5", "platform": "ios_qq"})
    assert 200 <= status < 300
    _, data = _get(panel2, "/api/account")
    auth = data["game"]["authorization"]
    assert auth["click_authorized"] is False
    assert auth["authorized_platform"] != "ios_qq"

    # 撤销立即生效
    status, _ = _post(panel2, "/api/account/game/authorization", {"request_id": "c6", "platform": "ios_qq", "agree_protocol": True})
    assert 200 <= status < 300
    status, _ = _post(panel2, "/api/account/game/authorization/revoke", {"request_id": "c7"})
    assert 200 <= status < 300
    _, data = _get(panel2, "/api/account")
    assert data["game"]["authorization"]["click_authorized"] is False
    assert data["game"]["authorization"]["authorized_platform"] is None

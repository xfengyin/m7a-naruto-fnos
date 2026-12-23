"""QA 独立负控：写接口 request_id 幂等/并发锁，以及 MFA 门禁顺序。

本文件按架构师 0.1.20 契约编写，不改后端源码、不启动真机。
后端尚未实现的部分会如实失败（红），不得为了变绿删除或放宽断言。
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

WRITE_ENDPOINTS = [
    ("/api/account/game/login", {"request_id": "r1"}),
    ("/api/account/game/relogin", {"request_id": "r1"}),
    ("/api/account/game/clear", {"request_id": "r1"}),
    ("/api/account/game/authorization", {"request_id": "r1", "platform": "android_qq",
                                         "agree_protocol": True}),
    ("/api/account/game/authorization/revoke", {"request_id": "r1"}),
    ("/api/account/game/preferred-platform", {"request_id": "r1", "platform": "android_qq"}),
    ("/api/account/start/login", {"request_id": "r1", "mode": "login"}),
    ("/api/account/start/clear", {"request_id": "r1"}),
]


def _load_panel(tmp_path: Path):
    os.environ["NARUTO_DATA_DIR"] = str(tmp_path)
    spec = importlib.util.spec_from_file_location(
        "panel_020_idem", ROOT / "app" / "panel" / "panel.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeHandler:
    def __init__(self, path: str, body: dict | str | None = None) -> None:
        self.path = path
        self.body = json.dumps(body) if isinstance(body, dict) else (body or "")
        self.headers = {"Content-Length": str(len(self.body.encode("utf-8")))}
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
        self.sent = (status, payload)

    def send_text(self, status: int, text: str, ctype: str | None = None,
                  headers: dict | None = None) -> None:
        self.sent = (status, text)

    def send_bytes(self, status: int, data: bytes, content_type: str = "text/plain") -> None:
        self.sent = (status, data)

    def redirect(self, location: str, cookie: str | None = None) -> None:  # pragma: no cover
        self.sent = (302, location)


def _post(panel, path: str, body: dict):
    h = FakeHandler(path, body)
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    return h.sent


def _count_calls(panel, monkeypatch, names=("start_task", "stop_task")):
    counts = {name: 0 for name in names}
    for name in names:
        original = getattr(panel, name)

        def wrapper(*args, _original=original, _name=name, **kwargs):
            counts[_name] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(panel, name, wrapper)
    return counts


@pytest.mark.parametrize("path,body", WRITE_ENDPOINTS)
def test_write_endpoint_rejects_missing_request_id(tmp_path: Path, monkeypatch, path: str, body: dict) -> None:
    panel = _load_panel(tmp_path)
    monkeypatch.setattr(panel, "start_task", lambda *a, **k: (True, None))
    monkeypatch.setattr(panel, "stop_task", lambda *a, **k: (True, None))
    payload = {k: v for k, v in body.items() if k != "request_id"}
    sent = _post(panel, path, payload)
    assert sent is not None
    status, data = sent
    assert status == 400, f"{path} 缺 request_id 必须拒绝，实际 {sent}"
    assert isinstance(data, dict) and data.get("error") == "request_id_required", sent


def test_duplicate_same_request_executes_once(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    counts = _count_calls(panel, monkeypatch)
    body = {"request_id": "dup-1"}
    first = _post(panel, "/api/account/game/login", body)
    second = _post(panel, "/api/account/game/login", body)
    assert first[0] == 200 and second[0] == 200
    assert counts["start_task"] == 1, f"同 request_id 重复提交只能启动一次，实际 {counts}"


def test_same_request_id_different_payload_rejected(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    counts = _count_calls(panel, monkeypatch)
    assert _post(panel, "/api/account/game/preferred-platform",
                 {"request_id": "mix-1", "platform": "android_qq"})[0] == 200
    sent = _post(panel, "/api/account/game/preferred-platform",
                 {"request_id": "mix-1", "platform": "ios_qq"})
    assert sent[0] == 409, f"同 id 不同负载必须拒绝，实际 {sent}"
    assert isinstance(sent[1], dict) and sent[1].get("error") == "request_id_payload_mismatch"
    assert counts["start_task"] == 0


def test_concurrent_duplicate_does_not_double_start(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    counts = _count_calls(panel, monkeypatch)
    results: list = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        results.append(_post(panel, "/api/account/game/login", {"request_id": "conc-1"}))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 2
    assert counts["start_task"] == 1, f"并发重复请求不得双启动，实际 {counts}"


def test_mfa_gate_blocks_until_both_gates_and_stable_main_screen() -> None:
    """MFA 门禁必须存在，并在任一条件未满足时返回固定阻断类别。"""
    try:
        spec = importlib.util.spec_from_file_location(
            "mfa_gate_under_test", ROOT / "app" / "engine" / "mfa_gate.py")
        assert spec and spec.loader, "未实现：缺少 app/engine/mfa_gate.py"
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except FileNotFoundError:
        pytest.fail("未实现：缺少 app/engine/mfa_gate.py（MFA 门禁未接入）")

    can_start = getattr(module, "can_start_mfa", None)
    assert callable(can_start), "mfa_gate 必须暴露 can_start_mfa(...)"

    cases = [
        ({"start_login_ok": False, "game_login_ok": True, "main_screen_stable": True,
          "security": False, "screen": "main_screen"}, "mfa_blocked_start_login"),
        ({"start_login_ok": True, "game_login_ok": False, "main_screen_stable": True,
          "security": False, "screen": "main_screen"}, "mfa_blocked_game_login"),
        ({"start_login_ok": True, "game_login_ok": True, "main_screen_stable": False,
          "security": False, "screen": "main_screen"}, "mfa_blocked_main_screen_unstable"),
        ({"start_login_ok": True, "game_login_ok": True, "main_screen_stable": True,
          "security": True, "screen": "security_check"}, "mfa_blocked_security_check"),
        ({"start_login_ok": True, "game_login_ok": True, "main_screen_stable": True,
          "security": False, "screen": "unknown"}, "mfa_blocked_screen_unknown"),
    ]
    for kwargs, reason in cases:
        ok, got = can_start(**kwargs)
        assert ok is False and got == reason, f"{kwargs} 应阻断为 {reason}，实际 {(ok, got)}"

    ok, reason = can_start(start_login_ok=True, game_login_ok=True,
                           main_screen_stable=True, security=False, screen="main_screen")
    assert ok is True, f"双门通过且稳定主界面后应允许 MFA，实际 {(ok, reason)}"


def test_legacy_anchor_pipeline_must_not_mix_with_mfa() -> None:
    """旧自研锚点不得与 MFA 任务层混跑。"""
    spec = importlib.util.spec_from_file_location(
        "mfa_gate_mix", ROOT / "app" / "engine" / "mfa_gate.py")
    if not (spec and spec.loader and Path(spec.origin or "").is_file()):
        pytest.fail("未实现：缺少 app/engine/mfa_gate.py（无法校验混跑门禁）")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    guard = getattr(module, "legacy_anchor_allowed", None)
    assert callable(guard), "mfa_gate 必须暴露 legacy_anchor_allowed(...)"
    assert guard(mfa_active=True) is False
    assert guard(mfa_active=False) is True

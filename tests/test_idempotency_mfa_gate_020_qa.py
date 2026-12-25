"""QA 独立负控：写接口 request_id 幂等/并发锁，以及 MFA 门禁顺序。

口径来源：架构师 0.1.20 仲裁（2026-12-23）。
- 参数类错误 400（request_id_required / request_id_invalid）
- 状态冲突 409（request_id_payload_mismatch / request_in_progress）
- 重放：与首次相同 status + body，并追加 idempotent_replay=true
- MFA 唯一入口 can_start_mfa(...) -> (allowed, reason)

本文件不改后端源码、不启动真机；后端未按仲裁落地处会如实为红。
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
    ("/api/account/game/login", {}),
    ("/api/account/game/relogin", {}),
    ("/api/account/game/clear", {}),
    ("/api/account/game/authorization", {"platform": "android_qq", "agree_protocol": True}),
    ("/api/account/game/authorization/revoke", {}),
    ("/api/account/game/preferred-platform", {"platform": "android_qq"}),
    ("/api/account/start/login", {"mode": "login"}),
    ("/api/account/start/clear", {}),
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


def _prepare_ready(panel, monkeypatch):
    """让 game/login 能真正走到动作执行（否则会被前置 409 短路）。"""
    monkeypatch.setattr(panel, "task_snapshot", lambda: {"status": "finished", "pid": None})
    monkeypatch.setattr(panel, "_profile_has_login", lambda: True)
    monkeypatch.setattr(panel, "start_task", lambda *a, **k: (True, None))
    monkeypatch.setattr(panel, "stop_task", lambda *a, **k: (True, None))


@pytest.mark.parametrize("path,extra", WRITE_ENDPOINTS)
def test_write_endpoint_rejects_missing_request_id(tmp_path: Path, monkeypatch,
                                                  path: str, extra: dict) -> None:
    panel = _load_panel(tmp_path)
    _prepare_ready(panel, monkeypatch)
    sent = _post(panel, path, dict(extra))
    assert sent is not None
    status, data = sent
    assert status == 400, f"{path} 缺 request_id 必须是 400，实际 {sent}"
    assert isinstance(data, dict) and data.get("error") == "request_id_required", sent


@pytest.mark.parametrize("bad", ["x" * 200, 12345, ["a"]])
def test_write_endpoint_rejects_invalid_request_id(tmp_path: Path, monkeypatch, bad) -> None:
    panel = _load_panel(tmp_path)
    _prepare_ready(panel, monkeypatch)
    sent = _post(panel, "/api/account/game/preferred-platform",
                 {"request_id": bad, "platform": "android_qq"})
    assert sent[0] == 400, f"非法 request_id 必须是 400，实际 {sent}"
    assert isinstance(sent[1], dict) and sent[1].get("error") == "request_id_invalid", sent


def test_same_request_id_different_payload_rejected(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    _prepare_ready(panel, monkeypatch)
    first = _post(panel, "/api/account/game/preferred-platform",
                  {"request_id": "mix-1", "platform": "android_qq"})
    assert first[0] == 200, first
    sent = _post(panel, "/api/account/game/preferred-platform",
                 {"request_id": "mix-1", "platform": "ios_qq"})
    assert sent[0] == 409, f"同 id 不同负载必须 409，实际 {sent}"
    assert isinstance(sent[1], dict) and sent[1].get("error") == "request_id_payload_mismatch", sent


def test_replay_returns_same_status_and_body_with_flag(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    _prepare_ready(panel, monkeypatch)
    body = {"request_id": "replay-1", "platform": "windows_qq"}  # 非法平台 → 首次 400
    first = _post(panel, "/api/account/game/preferred-platform", body)
    assert first[0] == 400, first
    second = _post(panel, "/api/account/game/preferred-platform", body)
    assert second[0] == first[0], f"重放必须保持首次 status，实际 {first} -> {second}"
    assert second[1].get("idempotent_replay") is True, second
    assert second[1].get("error") == first[1].get("error"), second


def test_replay_success_keeps_status_and_marks_replay(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    _prepare_ready(panel, monkeypatch)
    body = {"request_id": "replay-2", "platform": "android_qq"}
    first = _post(panel, "/api/account/game/preferred-platform", body)
    assert first[0] == 200, first
    second = _post(panel, "/api/account/game/preferred-platform", body)
    assert second[0] == 200 and second[1].get("idempotent_replay") is True, second
    assert second[1].get("ok") is True, second


def test_concurrent_duplicate_does_not_double_start(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path)
    _prepare_ready(panel, monkeypatch)
    calls = {"start": 0}
    entered = threading.Event()
    release = threading.Event()

    def slow_start(*a, **k):
        """首个请求停在进行中，确保第二个请求真正处于 in-flight 窗口。"""
        calls["start"] += 1
        entered.set()
        assert release.wait(timeout=10), "测试自身超时：动作未被释放"
        return True, None

    monkeypatch.setattr(panel, "start_task", slow_start)
    first_result: list = []
    second_result: list = []

    def first_worker() -> None:
        first_result.append(_post(panel, "/api/account/game/login", {"request_id": "conc-1"}))

    def second_worker() -> None:
        assert entered.wait(timeout=10), "首个请求未进入执行"
        second_result.append(_post(panel, "/api/account/game/login", {"request_id": "conc-1"}))

    t1 = threading.Thread(target=first_worker)
    t2 = threading.Thread(target=second_worker)
    t1.start(); t2.start()
    t2.join(timeout=10)
    release.set()
    t1.join(timeout=10)

    assert len(first_result) == 1 and len(second_result) == 1
    assert calls["start"] == 1, f"并发同 id 只能执行一次，实际 {calls}"
    assert first_result[0][0] == 200, first_result
    assert second_result[0][0] == 409, f"in-flight 期间同 id 请求应为 409，实际 {second_result}"
    assert second_result[0][1].get("error") == "request_in_progress", second_result

    log_path = Path(tmp_path) / "write_requests.json"
    assert log_path.is_file(), "幂等记录必须持久化到 write_requests.json"
    log = json.loads(log_path.read_text(encoding="utf-8"))
    assert list(log).count("conc-1") == 1 and "conc-1" in log, f"记录应只有 1 条，实际 {log}"


def _load_mfa_gate():
    path = ROOT / "app" / "engine" / "mfa_gate.py"
    if not path.is_file():
        pytest.fail("未实现：缺少 app/engine/mfa_gate.py")
    spec = importlib.util.spec_from_file_location("mfa_gate_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mfa_gate_blocks_until_both_gates_and_stable_main_screen() -> None:
    module = _load_mfa_gate()
    can_start = getattr(module, "can_start_mfa", None)
    assert callable(can_start), "mfa_gate 必须暴露唯一入口 can_start_mfa(...)"
    assert not hasattr(module, "evaluate") or True  # 不强制删除旧名，但入口必须是 can_start_mfa

    cases = [
        (dict(start_login_ok=False, game_login_ok=True, main_screen_stable=True,
              security=False, screen="main_screen"), "mfa_blocked_start_login"),
        (dict(start_login_ok=True, game_login_ok=False, main_screen_stable=True,
              security=False, screen="main_screen"), "mfa_blocked_game_login"),
        (dict(start_login_ok=True, game_login_ok=True, main_screen_stable=False,
              security=False, screen="main_screen"), "mfa_blocked_main_screen_unstable"),
        (dict(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
              security=True, screen="security_check"), "mfa_blocked_security_check"),
        (dict(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
              security=False, screen="unknown"), "mfa_blocked_screen_unknown"),
        (dict(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
              security=False, screen="main_screen", task="unknown_task"),
         "mfa_task_pending_real_device"),
        (dict(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
              security=False, screen="main_screen", legacy_anchor_mode=True),
         "mfa_legacy_anchor_mixed"),
    ]
    for kwargs, reason in cases:
        ok, got = can_start(**kwargs)
        assert ok is False and got == reason, f"{kwargs} 应阻断为 {reason}，实际 {(ok, got)}"

    ok, reason = can_start(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
                           security=False, screen="main_screen", task="mail")
    assert ok is True and reason == "mfa_mail_entry_offline_only", (ok, reason)
    for mfa_task in ("chest", "sign", "main"):
        ok, reason = can_start(start_login_ok=True, game_login_ok=True,
                               main_screen_stable=True, security=False,
                               screen="main_screen", task=mfa_task)
        assert ok is True and reason == "mfa_tasks_offline_replay", (mfa_task, ok, reason)


def test_security_has_priority_over_gate_reasons() -> None:
    module = _load_mfa_gate()
    can_start = getattr(module, "can_start_mfa", None)
    assert callable(can_start), "mfa_gate 必须暴露 can_start_mfa(...)"
    ok, reason = can_start(start_login_ok=False, game_login_ok=False, main_screen_stable=False,
                           security=True, screen="security_check")
    assert ok is False and reason == "mfa_blocked_security_check", (ok, reason)


def test_legacy_anchor_must_not_mix_with_mfa() -> None:
    module = _load_mfa_gate()
    guard = getattr(module, "legacy_anchor_allowed", None)
    assert callable(guard), "mfa_gate 必须暴露 legacy_anchor_allowed(*, mfa_active: bool)"
    assert guard(mfa_active=True) is False
    assert guard(mfa_active=False) is True

"""0.1.20 写接口 request_id 幂等与 MFA 门禁单测（无浏览器）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from engine.mfa_gate import can_start_mfa, legacy_anchor_allowed


def _load_panel(tmp_path: Path, monkeypatch) -> object:
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "panel_idem_020",
        str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py"),
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_missing_request_id_rejected(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    for bad, expected in ((None, "request_id_required"), ("", "request_id_required"),
                          ("   ", "request_id_required"),
                          (12345, "request_id_invalid"), (["a"], "request_id_invalid"),
                          ({"a": 1}, "request_id_invalid"), (True, "request_id_invalid"),
                          ("x" * 129, "request_id_invalid"), ("x" * 200, "request_id_invalid")):
        status, body = panel.run_idempotent("game_clear", bad, {}, lambda: (200, {"ok": True}))
        assert status == 400 and body["error"] == expected, (bad, status, body)


def test_request_id_type_and_length_are_invalid_but_missing_is_required(tmp_path: Path,
                                                                      monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    for bad in (12345, ["a"], {"a": 1}):
        status, body = panel.run_idempotent("game_login", bad, {}, lambda: (200, {"ok": True}))
        assert (status, body["error"]) == (400, "request_id_invalid"), (bad, status, body)
    for bad in (None, "", "   "):
        status, body = panel.run_idempotent("game_login", bad, {}, lambda: (200, {"ok": True}))
        assert (status, body["error"]) == (400, "request_id_required"), (bad, status, body)
    status, body = panel.run_idempotent("game_login", "x" * 129, {}, lambda: (200, {"ok": True}))
    assert (status, body["error"]) == (400, "request_id_invalid")
    status, body = panel.run_idempotent("game_login", "x" * 128, {}, lambda: (200, {"ok": True}))
    assert status == 200, "128 字符属于合法长度边界"


def test_same_request_replays_result_and_conflict_rejected(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    calls = []
    status, body = panel.run_idempotent("game_clear", "req-1", {},
                                        lambda: calls.append(1) or (200, {"ok": True}))
    assert status == 200 and body == {"ok": True} and calls == [1]

    status, body = panel.run_idempotent("game_clear", "req-1", {},
                                        lambda: calls.append(1) or (200, {"ok": True}))
    assert status == 200 and body == {"ok": True, "idempotent_replay": True}
    assert calls == [1], "重放不得再次执行业务动作"

    status, body = panel.run_idempotent("game_clear", "req-1", {"platform": "android_qq"},
                                        lambda: (200, {"ok": True}))
    assert status == 409 and body["error"] == "request_id_payload_mismatch"


def test_failed_first_request_replays_same_status(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    status, body = panel.run_idempotent("game_login", "req-fail", {},
                                        lambda: (409, {"ok": False, "error": "task_running"}))
    assert status == 409
    status2, body2 = panel.run_idempotent("game_login", "req-fail", {},
                                          lambda: (200, {"ok": True}))
    assert status2 == 409 and body2["error"] == "task_running"
    assert body2["idempotent_replay"] is True


def test_in_flight_second_request_rejected_without_blocking(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    seen = {}

    def execute():
        seen["second"] = panel.run_idempotent("game_clear", "req-inflight", {},
                                              lambda: (200, {"ok": True}))
        return 200, {"ok": True}

    status, body = panel.run_idempotent("game_clear", "req-inflight", {}, execute)
    assert status == 200
    second_status, second_body = seen["second"]
    assert second_status == 409 and second_body["error"] == "request_in_progress"


def test_request_log_persisted_with_0600(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    panel.run_idempotent("game_login", "req-2", {}, lambda: (200, {"ok": True}))
    path = tmp_path / "write_requests.json"
    assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["req-2"]["action"] == "game_login"
    assert data["req-2"]["state"] == "done" and data["req-2"]["status"] == 200


def test_mfa_gate_requires_both_login_gates_and_stable_main() -> None:
    base = dict(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
                security=False, screen="main_screen")
    assert can_start_mfa(**{**base, "start_login_ok": False})[1] == "mfa_blocked_start_login"
    assert can_start_mfa(**{**base, "game_login_ok": False})[1] == "mfa_blocked_game_login"
    assert can_start_mfa(**{**base, "main_screen_stable": False})[1] == \
        "mfa_blocked_main_screen_unstable"
    assert can_start_mfa(**{**base, "legacy_anchor_mode": True})[1] == "mfa_legacy_anchor_mixed"
    assert can_start_mfa(**{**base, "task": "unknown_task"})[1] == \
        "mfa_task_pending_real_device"
    allowed, reason = can_start_mfa(**base, task="mail")
    assert allowed is True and reason == "mfa_mail_entry_offline_only"
    for mfa_task in ("chest", "sign", "main"):
        assert can_start_mfa(**base, task=mfa_task) == (True, "mfa_tasks_offline_replay")
    assert legacy_anchor_allowed(mfa_active=True) is False
    assert legacy_anchor_allowed(mfa_active=False) is True


def test_mfa_gate_security_precedence() -> None:
    blocked = dict(start_login_ok=False, game_login_ok=False, main_screen_stable=False)
    assert can_start_mfa(**blocked, security=True, screen="unknown")[1] == \
        "mfa_blocked_security_check"
    assert can_start_mfa(**blocked, security=False, screen="security_check")[1] == \
        "mfa_blocked_security_check"
    assert can_start_mfa(**blocked, security=False, screen="unknown")[1] == \
        "mfa_blocked_screen_unknown"
    assert can_start_mfa(**blocked, security=False, screen="main_screen")[1] == \
        "mfa_blocked_start_login"

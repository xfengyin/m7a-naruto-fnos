"""0.1.20 写接口 request_id 幂等与 MFA 门禁单测（无浏览器）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from engine.mfa_gate import evaluate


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
    with pytest.raises(ValueError) as exc:
        panel.idempotent_write("game_clear", None, {})
    assert "request_id_required" in str(exc.value)
    with pytest.raises(ValueError):
        panel.idempotent_write("game_clear", "   ", {})
    with pytest.raises(ValueError):
        panel.idempotent_write("game_clear", "x" * 200, {})


def test_same_request_replays_result_and_conflict_rejected(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    duplicate, previous = panel.idempotent_write("game_clear", "req-1", {})
    assert duplicate is False and previous is None
    panel.record_request_result("req-1", {"ok": True})

    duplicate, previous = panel.idempotent_write("game_clear", "req-1", {})
    assert duplicate is True and previous == {"ok": True}

    with pytest.raises(ValueError) as exc:
        panel.idempotent_write("game_clear", "req-1", {"platform": "android_qq"})
    assert "request_id_conflict" in str(exc.value)


def test_request_log_persisted_with_0600(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    panel.idempotent_write("game_login", "req-2", {})
    path = tmp_path / "write_requests.json"
    assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["req-2"]["action"] == "game_login"


def test_duplicate_write_does_not_repeat_action(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(panel, "stop_task", lambda: calls.append("stop") or (True, None))
    monkeypatch.setattr(panel, "clear_game_login_state", lambda: (True, None))
    # 直接验证幂等层语义：第二次相同请求不再执行业务动作
    panel.idempotent_write("game_clear", "req-3", {})
    panel.record_request_result("req-3", {"ok": True})
    duplicate, previous = panel.idempotent_write("game_clear", "req-3", {})
    assert duplicate is True and previous == {"ok": True}
    assert calls == []


def test_mfa_gate_requires_both_login_gates_and_stable_main() -> None:
    assert evaluate(start_ok=False, game_ok=True, main_screen_stable=True)[1] == \
        "mfa_blocked_start_login_gate"
    assert evaluate(start_ok=True, game_ok=False, main_screen_stable=True)[1] == \
        "mfa_blocked_game_login_gate"
    assert evaluate(start_ok=True, game_ok=True, main_screen_stable=False)[1] == \
        "mfa_blocked_main_screen_unstable"
    assert evaluate(start_ok=True, game_ok=True, main_screen_stable=True,
                    legacy_anchor_mode=True)[1] == "mfa_legacy_anchor_mixed"
    assert evaluate(start_ok=True, game_ok=True, main_screen_stable=True,
                    task="chest")[1] == "mfa_task_pending_real_device"
    allowed, reason = evaluate(start_ok=True, game_ok=True, main_screen_stable=True, task="mail")
    assert allowed is True and reason == "mfa_mail_entry_offline_only"

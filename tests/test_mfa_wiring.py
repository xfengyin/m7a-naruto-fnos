"""0.1.24 runner 接线契约：门禁放行后走 MFA 三任务执行层，legacy 可由 env 回退。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


def _latest_record(tmp_path: Path) -> dict:
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    assert files, "surface_run 未写运行记录"
    return json.loads(sorted(files)[-1].read_text(encoding="utf-8"))


def _stub_executor(monkeypatch, runner, *, ensure_login: bool = True,
                   enter_game: bool = True) -> None:
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return ensure_login

        def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:  # type: ignore[override]
            return enter_game

    monkeypatch.setattr(runner, "resolve_executor", lambda **kw: StubExecutor())


def _write_authenticated(tmp_path: Path) -> None:
    (tmp_path / "game_login_state.json").write_text(json.dumps({
        "authenticated": True, "main_screen_confirmed_by": "ocr_stable",
        "checked_at": "2026-12-25T09:00:00+0800",
    }), encoding="utf-8")


def test_runner_uses_mfa_task_layer_after_gate(monkeypatch, tmp_path: Path) -> None:
    import engine.task.runner as runner

    _write_authenticated(tmp_path)
    _stub_executor(monkeypatch, runner)
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.delenv("NARUTO_TASK_ENGINE", raising=False)

    geom = {"source_width": 1280, "source_height": 577, "content_x": 127, "content_y": 0,
            "content_width": 1026, "content_height": 577, "target_width": 1280,
            "target_height": 720, "dpr": 1.0, "fit": "contain"}
    calls = []

    def fake_layer(data_dir, task):
        calls.append(task)
        return {"round": "succeeded", "clicks": 2,
                "frame_geometry": geom,
                "tasks": [{"task": "mail", "status": "done", "reason": None, "clicks": 1},
                          {"task": "chest", "status": "done", "reason": None, "clicks": 1},
                          {"task": "sign", "status": "already_done", "reason": None, "clicks": 0}]}

    monkeypatch.setattr(runner, "_run_mfa_task_layer", fake_layer)

    assert runner.main() == 0
    assert calls == ["main"]
    record = _latest_record(tmp_path)
    assert record["round"] == "succeeded"
    assert record["login_mode"] == "auto"
    assert record["clicks"] == 2
    assert record["frame_geometry"] == geom
    assert [t["status"] for t in record["tasks"]] == ["done", "done", "already_done"]


def test_legacy_env_skips_mfa_task_layer(monkeypatch, tmp_path: Path) -> None:
    import engine.task.runner as runner

    _write_authenticated(tmp_path)
    _stub_executor(monkeypatch, runner)
    monkeypatch.setattr(sys, "argv", ["runner.py", "mail"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setenv("NARUTO_TASK_ENGINE", "legacy")

    def explode(data_dir, task):
        raise AssertionError("legacy 模式不得调用 MFA 执行层")

    monkeypatch.setattr(runner, "_run_mfa_task_layer", explode)

    rc = runner.main()
    assert rc in (0, 1, 3)
    record = _latest_record(tmp_path)
    assert record["login_mode"] == "auto"


def test_mfa_layer_geometry_unavailable_blocks(monkeypatch, tmp_path: Path) -> None:
    import engine.mfa.live as live
    import engine.task.runner as runner

    class _NoProbe:
        def _call(self, method, params):
            return None

        def screenshot(self):
            return None

    monkeypatch.setattr(live, "create_transport", lambda: _NoProbe())
    result = runner._run_mfa_task_layer(tmp_path, "main")
    assert result["round"] == "blocked"
    assert result["clicks"] == 0
    assert result["tasks"][0]["reason"] == "mfa_geometry_unverified"


def test_mfa_layer_import_failure_is_runtime_unavailable(monkeypatch, tmp_path: Path) -> None:
    import engine.task.runner as runner

    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "engine.mfa.live" or name == "engine.mfa.runner":
            raise ImportError("boom")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    result = runner._run_mfa_task_layer(tmp_path, "main")
    monkeypatch.undo()
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_runtime_unavailable"


def test_surface_run_records_frame_geometry(tmp_path: Path) -> None:
    import engine.task.runner as runner

    geom = {"source_width": 1280, "source_height": 577, "content_x": 127, "content_y": 0,
            "content_width": 1026, "content_height": 577, "target_width": 1280,
            "target_height": 720, "dpr": 1.0, "fit": "contain"}
    runner.surface_run(tmp_path, {
        "date": "2026-12-25", "round": runner.ROUND_BLOCKED, "clicks": 0,
        "login_mode": "auto", "frame_geometry": geom, "tasks": [],
    })
    record = _latest_record(tmp_path)
    assert record["frame_geometry"] == geom


def test_mfa_layer_create_transport_failure_is_runtime_unavailable(monkeypatch, tmp_path) -> None:
    import engine.mfa.live as live
    import engine.task.runner as runner

    def boom():
        raise RuntimeError("no browser")

    monkeypatch.setattr(live, "create_transport", boom)
    result = runner._run_mfa_task_layer(tmp_path, "main")
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_runtime_unavailable"


def test_game_auto_success_writes_run_record(monkeypatch, tmp_path: Path) -> None:
    import engine.game_login as gl
    import engine.task.runner as runner

    _stub_executor(monkeypatch, runner)
    monkeypatch.setattr(sys, "argv", ["runner.py", "game"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(gl, "evidence_status", lambda data_dir: (True, "evidence_ready"))
    monkeypatch.setattr(gl, "load_evidence",
                        lambda data_dir: {"version": "game-login-evidence-v1", "sha256": "0" * 64})
    monkeypatch.setattr(runner, "_authorized_platform", lambda: (True, "android_qq"))
    monkeypatch.setattr(runner, "_build_game_login_driver", lambda evidence: object())

    class _Runtime:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def run(self) -> dict:
            return {"ok": True, "stage": "task_ready",
                    "reason": "game_main_screen_stable", "clicks": ["platform:android_qq"]}

    monkeypatch.setattr(gl, "GameLoginRuntime", _Runtime)

    assert runner.main() == 0
    record = _latest_record(tmp_path)
    assert record["round"] == "succeeded"
    assert record["login_mode"] == "auto"
    assert record["tasks"][0]["task"] == "game"
    assert record["clicks"] == 1

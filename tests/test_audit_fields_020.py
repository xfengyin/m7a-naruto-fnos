"""0.1.24 审计字段回归：运行记录 login_mode 必填、会话复用必须真实写入快照。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.start_cloud import StartCloudController
from engine.task.executor import StartCloudExecutor


def _latest_record(tmp_path: Path) -> dict:
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    assert files, "surface_run 未写运行记录"
    return json.loads(sorted(files)[-1].read_text(encoding="utf-8"))


def test_runner_mfa_gate_block_records_login_mode(monkeypatch, tmp_path: Path) -> None:
    """main 被 mfa_gate 拦下也必须带 login_mode=auto（最常见路径不能缺审计字段）。"""
    import sys

    import engine.task.runner as runner
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return True

        def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:  # type: ignore[override]
            return True

    monkeypatch.setattr(runner, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")

    rc = runner.main()

    assert rc == 3
    record = _latest_record(tmp_path)
    assert record["state"] == "blocked"
    assert record["tasks"][0]["phase"] == "mfa_gate"
    assert record["tasks"][0]["reason"] == "mfa_blocked_game_login"
    assert record["login_mode"] == "auto", "mfa_gate 拦截路径缺 login_mode"


def test_runner_login_task_records_login_mode(monkeypatch, tmp_path: Path) -> None:
    import sys

    import engine.task.runner as runner
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return True

    monkeypatch.setattr(runner, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(sys, "argv", ["runner.py", "login"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")

    assert runner.main() == 0
    assert _latest_record(tmp_path)["login_mode"] == "auto"


def test_runner_login_gate_block_records_login_mode(monkeypatch, tmp_path: Path) -> None:
    import sys

    import engine.task.runner as runner
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return False

    monkeypatch.setattr(runner, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(sys, "argv", ["runner.py", "mail"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")

    assert runner.main() == 3
    assert _latest_record(tmp_path)["login_mode"] == "auto"


def _bare_controller(tmp_path: Path) -> StartCloudController:
    ctl = object.__new__(StartCloudController)
    ctl.data_dir = tmp_path
    ctl._login_block = None
    ctl.login_reused = False
    return ctl


def _snapshot(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "start_session_state.json").read_text(encoding="utf-8"))


def test_session_snapshot_records_real_reuse_only(tmp_path: Path) -> None:
    """复用标记必须来自真实探测（note_login_reused），未复用与未登录都不得为真。"""
    ctl = _bare_controller(tmp_path)

    ctl._record_session_state(True)
    assert _snapshot(tmp_path)["status"] == "logged_in"
    assert _snapshot(tmp_path)["reused"] is False, "尚未确认复用时不得写 reused=true"

    ctl.note_login_reused()
    assert _snapshot(tmp_path)["reused"] is True, "进闸即已登录必须写入 reused=true"

    # 本轮未复用的新控制器：即使状态是 logged_in，reused 仍为 False。
    fresh = _bare_controller(tmp_path)
    fresh._record_session_state(True)
    assert _snapshot(tmp_path)["reused"] is False

    # 复用后退出：signed_out 时 reused 不得为真。
    ctl._record_session_state(False)
    assert _snapshot(tmp_path)["status"] == "signed_out"
    assert _snapshot(tmp_path)["reused"] is False


def test_session_snapshot_mode_is_0600(tmp_path: Path) -> None:
    import stat

    ctl = _bare_controller(tmp_path)
    ctl.note_login_reused()
    path = tmp_path / "start_session_state.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


class _ReuseController:
    """假控制器：进闸即已登录，记录 note_login_reused 是否被调用。"""

    def __init__(self) -> None:
        self.login_reused = False
        self.noted = 0
        self.calls = {"login_ok": 0}

    def login_ok(self) -> bool:
        self.calls["login_ok"] += 1
        return True

    def close_login_dialog(self) -> bool:
        return True

    def note_login_reused(self) -> None:
        self.noted += 1
        self.login_reused = True

    def driver_alive(self) -> bool:
        return True


def test_executor_marks_reuse_on_controller_and_resets_per_run(tmp_path: Path) -> None:
    ctl = _ReuseController()
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]

    assert ex.ensure_start_login(scan_timeout=2) is True
    assert ex.login_reused is True, "进闸即已登录应标记本轮复用"
    assert ctl.login_reused is True
    assert ctl.noted == 1, "必须通知控制器刷新会话快照"

    # 第二轮重新进闸：复用标记先清零，确认后再次置真。
    assert ex.ensure_start_login(scan_timeout=2) is True
    assert ctl.noted == 2
    assert ex.login_reused is True

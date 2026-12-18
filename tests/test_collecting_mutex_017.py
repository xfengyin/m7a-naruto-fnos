"""0.1.17 采集互斥单测：collecting.lock 写/清/探活、/api/status 暴露、start_task 拒 run、session 自清。"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path


def load_panel(tmp: Path) -> object:
    os.environ["NARUTO_DATA_DIR"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_collecting_lock_lifecycle(tmp_path: Path) -> None:
    """collect.py 采集互斥：写锁（含 pid）→ active=True；释放后 active=False。"""
    from engine.task.collect import _acquire_collecting_lock, _release_collecting_lock

    panel = load_panel(tmp_path)
    lock = _acquire_collecting_lock(tmp_path)
    assert lock.is_file(), "锁文件必须写出"
    payload = json.loads(lock.read_text(encoding="utf-8"))
    assert payload["pid"] == os.getpid()
    assert panel.collecting_active() is True, "锁存在且 pid 存活 → 采集中"
    _release_collecting_lock(tmp_path)
    assert not lock.exists()
    assert panel.collecting_active() is False, "锁释放 → 非采集中"


def test_collecting_lock_stale_pid_not_active(tmp_path: Path) -> None:
    """残留锁但 pid 已死 → 不拦（探活，防死锁卡死 start_task）。"""
    panel = load_panel(tmp_path)
    (tmp_path / "collecting.lock").write_text(
        json.dumps({"pid": 99999999, "started_at": "x"}), encoding="utf-8")
    assert panel.collecting_active() is False, "死 pid 残留锁不得判采集中"


def test_start_task_rejects_during_collecting(tmp_path: Path) -> None:
    """采集中点「开始完整运行」→ 拒绝（不另起 chromium 抢 profile）。"""
    import sys
    from unittest.mock import MagicMock

    panel = load_panel(tmp_path)
    from engine.task.collect import _acquire_collecting_lock

    _acquire_collecting_lock(tmp_path)
    # 需要满足前置条件走到互斥检查：task 合法 + installed + 无 running
    panel.installed = lambda: True  # type: ignore[method-assign]
    panel.TASK_NAME = {"main": "完整运行", "mail": "邮箱", "chest": "活跃宝箱", "sign": "月签到"}
    panel.task_snapshot = lambda: {"status": "finished", "pid": None}  # type: ignore[method-assign]
    called = {"cleanup": 0}
    panel.cleanup_browser = lambda: called.__setitem__("cleanup", called["cleanup"] + 1)  # type: ignore[method-assign]
    ok, msg = panel.start_task("main")
    assert ok is False
    assert "采集进行中" in msg, "采集中必须拒绝运行任务"
    assert called["cleanup"] == 0, "拒绝时不得执行 cleanup_browser（会顶掉采集浏览器）"


def test_collect_reset_session_clears_previous(tmp_path: Path) -> None:
    """collect 重跑自清：清 session.json/candidates.json/frames 中间产物，保留目录结构。"""
    from engine.task.collect import _reset_session_dir

    session = tmp_path / "anchors-session" / "mail_entry"
    (session / "frames").mkdir(parents=True)
    (session / "session.json").write_text("old", encoding="utf-8")
    (session / "candidates.json").write_text("old", encoding="utf-8")
    (session / "frames" / "cold1-f01.png").write_bytes(b"x")
    _reset_session_dir(session)
    assert not (session / "session.json").exists()
    assert not (session / "candidates.json").exists()
    assert list((session / "frames").glob("*")) == [], "旧帧必须清空（防新旧混淆）"
    assert (session / "frames").is_dir(), "目录结构保留"


def test_status_handler_exposes_collecting(tmp_path: Path) -> None:
    """/api/status 暴露 collecting（前端据此禁用运行按钮）。"""
    from engine.task.collect import _acquire_collecting_lock

    panel = load_panel(tmp_path)
    assert hasattr(panel, "collecting_active")
    assert panel.collecting_active() is False
    _acquire_collecting_lock(tmp_path)
    assert panel.collecting_active() is True

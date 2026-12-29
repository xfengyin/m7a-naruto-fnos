"""契约（测试计划 1.4-5）：start_task 的检查顺序、Popen 参数与 save_task 载荷；stop_task 的进程组终止。

start_task 的 Popen(..., start_new_session=True) 与 stop_task 的 os.killpg 成对：丢了前者，后者打不到
chromedriver/chrome，chrome 残留占 profile。用记录型桩冻结 start_task 内的检查顺序
（task_snapshot → process_alive → collecting_active → cleanup_browser → invalidate_qr → build_env →
ensure_chromedriver → Popen → save_task），顺序变化即红。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

PLAN_ORDER = ["task_snapshot", "process_alive", "collecting_active", "cleanup_browser", "invalidate_qr",
              "build_env", "ensure_chromedriver", "Popen", "save_task"]
FIXED_NOW = "2026-12-28 09:00:00"
FAKE_PID = 424242
RUNNING = {"task": "main", "name": "完整运行", "pid": FAKE_PID, "status": "running",
           "started_at": FIXED_NOW, "finished_at": None, "exit_code": None}


class FakeProc:
    pid = FAKE_PID


@pytest.fixture
def panel(tmp_path):
    module = fk.load_panel(tmp_path)
    (tmp_path / "browser_env.json").write_text(json.dumps({"NARUTO_BROWSER": "/fake/chromium"}), encoding="utf-8")
    return module


def wire(panel, monkeypatch, **overrides):
    """给 start_task 读到的名字装记录型桩；返回 (事件顺序, 名字 → 桩)。"""
    events = []
    defaults = dict(
        installed=lambda: True,
        task_snapshot=lambda: dict(RUNNING),
        process_alive=lambda pid: False,
        collecting_active=lambda: False,
        cleanup_browser=lambda: None,
        invalidate_qr=lambda: True,
        build_env=lambda extra=None: {"PATH": "/usr/bin", **(extra or {})},
        ensure_chromedriver=lambda browser, driver, timeout=180: ("/fake/chromedriver", None),
        py_exe=lambda: Path("/fake/venv/bin/python"),
        now_text=lambda: FIXED_NOW,
        save_task=lambda state: None,
    )
    defaults.update(overrides)
    stubs = fk.install(panel, monkeypatch, events, **defaults)
    popen = fk.Recorder("Popen", result=FakeProc(), events=events)
    monkeypatch.setattr(panel.subprocess, "Popen", popen)
    stubs["Popen"] = popen
    return events, stubs


def test_start_task_check_order(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch)
    assert panel.start_task("main") == (True, None)
    assert [name for name in events if name in PLAN_ORDER] == PLAN_ORDER
    assert events.index("installed") < events.index("task_snapshot")
    assert events.index("py_exe") < events.index("Popen")
    assert events.count("now_text") == 2  # task.log 头 + started_at
    assert events[-1] == "save_task"


def test_start_task_popen_contract(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch)
    assert panel.start_task("main") == (True, None)
    args = stubs["Popen"].last_args[0]
    kwargs = stubs["Popen"].last_kwargs
    assert args == ["/fake/venv/bin/python", "-u", "engine/task/runner.py", "main"]
    assert kwargs["start_new_session"] is True
    assert kwargs["cwd"] == str(panel.APP_DEST)
    assert kwargs["stderr"] is subprocess.STDOUT
    assert Path(kwargs["stdout"].name) == panel.DATA / "task.log"
    assert kwargs["stdout"].closed is False
    env = kwargs["env"]
    assert env["NARUTO_EXECUTOR"] == "1"
    assert env["NARUTO_DATA_DIR"] == str(panel.DATA)
    assert env["NARUTO_APP_DEST"] == str(panel.APP_DEST)
    assert env["NARUTO_BROWSER"] == "/fake/chromium"
    assert env["NARUTO_DRIVER"] == "/fake/chromedriver"
    assert env["TZ"] == os.environ.get("TZ", "Asia/Shanghai")
    assert env["PATH"].startswith(str(panel.VENV / "bin") + os.pathsep)
    assert (panel.DATA / "task.log").read_text(encoding="utf-8") == "\n===== %s 完整运行 =====\n" % FIXED_NOW


def test_start_task_save_task_payload(panel, monkeypatch):
    _, stubs = wire(panel, monkeypatch)
    assert panel.start_task("main") == (True, None)
    assert stubs["save_task"].last_args[0] == {
        "task": "main", "name": "完整运行", "pid": FAKE_PID, "status": "running",
        "started_at": FIXED_NOW, "finished_at": None, "exit_code": None,
    }
    # 阶段 3b / R-同全局共置：`_task_proc` 与 start_task 同住 services/tasks.py；
    # panel.py 里的同名再导出是导入期快照，运行时状态要读所属模块。
    import panel_kit.services.tasks as tasks_service
    assert tasks_service._task_proc is stubs["Popen"].result


def test_start_task_refuses_when_qr_invalidation_fails(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch, invalidate_qr=lambda: False)
    assert panel.start_task("main") == (False, "旧二维码未能作废，未启动任务")
    assert "cleanup_browser" in events
    assert stubs["Popen"].call_count == 0
    assert stubs["save_task"].call_count == 0
    assert not (panel.DATA / "task.log").exists()


def test_start_task_refuses_while_collecting(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch, collecting_active=lambda: True)
    assert panel.start_task("main") == (False, "采集进行中，禁止运行任务（collect 采集中）")
    assert "cleanup_browser" not in events
    assert stubs["Popen"].call_count == 0


def test_start_task_refuses_when_not_installed(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch, installed=lambda: False)
    assert panel.start_task("main") == (False, "资源还没装好")
    assert "task_snapshot" not in events
    assert stubs["Popen"].call_count == 0


def test_start_task_refuses_when_another_task_runs(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch, process_alive=lambda pid: True)
    assert panel.start_task("main") == (False, "已有任务在运行：完整运行")
    assert "cleanup_browser" not in events
    assert stubs["Popen"].call_count == 0


def test_start_task_rejects_unknown_task(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch)
    assert panel.start_task("no-such-task") == (False, "未知任务")
    assert events == []


def test_stop_task_terminates_process_group(panel, monkeypatch):
    events, stubs = wire(panel, monkeypatch)
    killpg = fk.Recorder("killpg", events=events)
    monkeypatch.setattr(panel.os, "killpg", killpg)
    assert panel.stop_task() == (True, None)
    assert killpg.calls[0][0] == (FAKE_PID, signal.SIGTERM)
    assert killpg.call_count == 1  # process_alive 立即为 False：不升级到 SIGKILL
    # process_alive 读两次：轮询里判一次，决定是否 SIGKILL 前再判一次
    assert [name for name in events if name in ("task_snapshot", "killpg", "process_alive", "now_text",
                                                 "save_task", "invalidate_qr")] == \
        ["task_snapshot", "killpg", "process_alive", "process_alive", "now_text", "save_task", "invalidate_qr"]
    assert stubs["process_alive"].call_count == 2
    state = stubs["save_task"].last_args[0]
    assert state["status"] == "stopped"
    assert state["finished_at"] == FIXED_NOW
    assert state["pid"] == FAKE_PID


def test_stop_task_without_running_task(panel, monkeypatch):
    events, _ = wire(panel, monkeypatch, task_snapshot=lambda: {"status": "idle"})
    killpg = fk.Recorder("killpg", events=events)
    monkeypatch.setattr(panel.os, "killpg", killpg)
    assert panel.stop_task() == (False, "当前没有运行中的任务")
    assert killpg.call_count == 0
    assert events.count("invalidate_qr") == 1

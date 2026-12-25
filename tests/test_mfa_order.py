"""MFA 三任务执行层顺序/停手/判定契约（不依赖 maafw，用伪 Tasker 驱动）。"""

from __future__ import annotations

import sys
import types

import pytest

from engine.mfa import runner as mfa_runner
from engine.mfa.controller import RecordingClickSink
from engine.mfa.geometry import FrameGeometry


class _Node:
    def __init__(self, name: str) -> None:
        self.name = name


class _Job:
    def __init__(self, node_names: list[str], *, done: bool = True) -> None:
        self._names = list(node_names)
        self.done = done

    def get(self):
        return types.SimpleNamespace(node_id_list=list(range(len(self._names))))

    def wait(self) -> None:
        return None


class _FakeTasker:
    plan: dict[str, dict] = {}
    names: dict[int, str] = {}
    instances: list["_FakeTasker"] = []

    def __init__(self) -> None:
        self.inited = False
        self.posted: list[str] = []
        self.stop_calls = 0
        self.controller = None
        _FakeTasker.instances.append(self)

    def bind(self, resource, controller) -> bool:
        self.controller = controller
        self.inited = True
        return True

    def post_task(self, entry: str):
        self.posted.append(entry)
        spec = _FakeTasker.plan.get(entry, {})
        for _ in range(int(spec.get("clicks", 0))):
            self.controller.click(10, 10)
        names = list(spec.get("nodes", []))
        _FakeTasker.names = {i: name for i, name in enumerate(names)}
        return _Job(names, done=bool(spec.get("done", True)))

    def post_stop(self):
        self.stop_calls += 1
        return _Job([], done=True)

    def add_context_sink(self, sink) -> int:
        self.sink = sink
        return 1

    def remove_context_sink(self, sink_id: int) -> None:
        self.sink = None

    def get_node_detail(self, node_id: int):
        return _Node(_FakeTasker.names.get(node_id, str(node_id)))


@pytest.fixture
def fake_tasker(monkeypatch):
    """仅在本测试内注入伪 maa.tasker，绝不污染其他用例（replay 需真实 maafw）。"""
    tasker_mod = types.ModuleType("maa.tasker")
    tasker_mod.Tasker = _FakeTasker
    monkeypatch.setitem(sys.modules, "maa.tasker", tasker_mod)
    if "maa" not in sys.modules:
        monkeypatch.setitem(sys.modules, "maa", types.ModuleType("maa"))
    monkeypatch.setattr(mfa_runner, "build_resource", lambda log_dir: (object(), {}))
    _FakeTasker.plan = {}
    _FakeTasker.instances = []
    return _FakeTasker


def _geometry() -> FrameGeometry:
    return FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))


def _run(task: str, tmp_path, **kwargs) -> dict:
    return mfa_runner.run_tasks(
        task,
        geometry=_geometry(),
        frame_source=object(),
        click_sink=RecordingClickSink(1280, 720),
        log_dir=tmp_path / "private" / "mfa-log",
        **kwargs,
    )


def test_main_runs_mail_chest_sign_in_fixed_order(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {
        "mail": {"nodes": ["mail_done"], "clicks": 0},
        "liveness_award": {"nodes": ["get_liveness_award_box_1", "check_main_screen_and_stop"],
                           "clicks": 1},
        "activity": {"nodes": ["mouthly_signature", "check_main_screen_and_stop"],
                     "clicks": 2},
    }
    result = _run("main", tmp_path)

    assert result["round"] == "succeeded"
    tasks = result["tasks"]
    assert [t["task"] for t in tasks] == ["mail", "chest", "sign"]
    assert [t["status"] for t in tasks] == ["already_done", "done", "done"]
    assert [t["clicks"] for t in tasks] == [0, 1, 2]
    assert result["clicks"] == 3
    assert fake_tasker.instances[-1].posted == ["mail", "liveness_award", "activity"]


def test_first_failure_stops_remaining_tasks(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {
        "mail": {"nodes": ["mail_done"]},
        "liveness_award": {"nodes": ["back_main_screen_failed"]},
        "activity": {"nodes": ["check_main_screen_and_stop"]},
    }
    result = _run("main", tmp_path)

    assert result["round"] == "failed"
    assert [t["task"] for t in result["tasks"]] == ["mail", "chest"]
    assert result["tasks"][1]["status"] == "failed"
    assert result["tasks"][1]["reason"] == "mfa_task_pipeline_failed"
    assert fake_tasker.instances[-1].posted == ["mail", "liveness_award"]


def test_no_terminal_node_is_not_success(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"mail": {"nodes": [], "clicks": 0}}
    result = _run("mail", tmp_path)
    assert result["round"] == "failed"
    assert result["tasks"][0]["status"] == "failed"
    assert result["tasks"][0]["reason"] == "mfa_task_pipeline_failed"


def test_single_task_runs_only_its_own_entry(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"liveness_award": {"nodes": ["mail_done"]}}
    result = _run("chest", tmp_path)
    assert result["round"] == "succeeded"
    assert result["tasks"][0]["task"] == "chest"
    assert result["tasks"][0]["status"] == "already_done"
    assert fake_tasker.instances[-1].posted == ["liveness_award"]


def test_timeout_blocks_with_fixed_reason(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"mail": {"nodes": [], "done": False}}
    result = _run("mail", tmp_path, per_task_ms=20)
    assert result["round"] == "blocked"
    assert result["tasks"][0]["status"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_task_timeout"


def test_security_probe_stops_before_starting_tasks(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"mail": {"nodes": ["mail_done"]}}
    result = _run("main", tmp_path, security_probe=lambda: True)
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_task_security_check"
    assert result["tasks"][0]["clicks"] == 0
    assert fake_tasker.instances[-1].posted == []


def test_security_probe_mid_task_stops(fake_tasker, tmp_path) -> None:
    calls = {"n": 0}

    def probe() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    fake_tasker.plan = {"mail": {"nodes": ["mail_done"], "done": False}}
    result = _run("mail", tmp_path, per_task_ms=500, security_probe=probe)
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_task_security_check"


def test_unknown_task_and_missing_geometry_block(fake_tasker, tmp_path) -> None:
    result = _run("unknown_task", tmp_path)
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_task_pipeline_failed"

    result = mfa_runner.run_tasks(
        "mail", geometry=None, frame_source=object(),
        click_sink=RecordingClickSink(1280, 720), log_dir=tmp_path / "private" / "mfa-log",
    )
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_geometry_unverified"


def test_non_terminal_nodes_with_clicks_is_failed(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"mail": {"nodes": ["get_mail_award"], "clicks": 3}}
    result = _run("mail", tmp_path)
    assert result["round"] == "failed"
    assert result["tasks"][0]["status"] == "failed"
    assert result["tasks"][0]["clicks"] == 3


def test_failure_marker_beats_success_terminal(fake_tasker, tmp_path) -> None:
    """retry_failed 与成功终局同时出现：失败优先，不得报假成功。"""
    fake_tasker.plan = {"mail": {"nodes": ["retry_failed", "check_main_screen_and_stop"],
                                 "clicks": 1}}
    result = _run("mail", tmp_path)
    assert result["round"] == "failed"
    assert result["tasks"][0]["status"] == "failed"
    assert result["tasks"][0]["reason"] == "mfa_task_pipeline_failed"


def test_already_done_is_not_click_count_based(fake_tasker, tmp_path) -> None:
    """导航点击（activity_entry）不等于领取：无领取动作节点时仍记 already_done。"""
    fake_tasker.plan = {"activity": {"nodes": ["activity_entry", "check_main_screen_and_stop"],
                                     "clicks": 2}}
    result = _run("sign", tmp_path)
    assert result["round"] == "succeeded"
    assert result["tasks"][0]["status"] == "already_done"
    assert result["tasks"][0]["clicks"] == 2


def test_done_requires_claim_node(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"mail": {"nodes": ["get_mail_award", "mail_done"], "clicks": 0}}
    result = _run("mail", tmp_path)
    assert result["tasks"][0]["status"] == "done"


def test_security_probe_exception_fails_closed(fake_tasker, tmp_path) -> None:
    def boom() -> bool:
        raise RuntimeError("ocr down")

    fake_tasker.plan = {"mail": {"nodes": ["mail_done"]}}
    result = _run("main", tmp_path, security_probe=boom)
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_task_security_probe_failed"
    assert fake_tasker.instances[-1].posted == []


def test_security_probe_exception_mid_task_fails_closed(fake_tasker, tmp_path) -> None:
    calls = {"n": 0}

    def probe() -> bool:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("ocr down")
        return False

    fake_tasker.plan = {"mail": {"nodes": ["mail_done"], "done": False}}
    result = _run("mail", tmp_path, per_task_ms=500, security_probe=probe)
    assert result["round"] == "blocked"
    assert result["tasks"][0]["reason"] == "mfa_task_security_probe_failed"


def test_result_has_phase_and_timestamps(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"mail": {"nodes": ["mail_done"]}}
    result = _run("mail", tmp_path)
    assert result.get("started_at") and result.get("finished_at")
    assert result["tasks"][0]["phase"] == "mfa_task"

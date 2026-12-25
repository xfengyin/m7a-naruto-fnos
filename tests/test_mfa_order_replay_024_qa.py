"""0.1.24 MFA 三任务执行层负控：顺序、停手、可达性、done/already_done 判定。

判据（MFA-2 设计 §6 / 架构师评审 6e645fd）：
- run_tasks("main") 固定 mail → chest → sign；
- 首个 blocked/failed 立即停手，后续任务不再执行；
- security_probe 命中 → 停手 mfa_task_security_check 且 clicks=0；
- 三个任务都必须能从 entry 走到成功终止节点（静态可达性，纯离线）；
- `_classify` 失败标记优先：同时含 retry_failed 与 check_main_screen_and_stop 必须判失败；
- done/already_done 判定不能只看 clicks==0（chest 必点 liveness_award_undone、sign 必点
  activity_entry）——用真实回放能造出 already_done。
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from engine.mfa import runner as mfa_runner
from engine.mfa.geometry import FrameGeometry

RESOURCE_DIR = Path(__file__).resolve().parents[1] / "app" / "engine" / "mfa" / "resource" / "base"
SUCCESS_TERMINALS = frozenset({"mail_done", "check_main_screen_and_stop"})
FAILURE_MARKERS = frozenset({"retry_failed", "back_main_screen_failed"})


def _load_pipelines() -> dict:
    merged = {}
    for path in sorted((RESOURCE_DIR / "pipeline").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for node, spec in data.items():
            merged[node] = spec if isinstance(spec, dict) else {}
    return merged


def _nexts(spec: dict) -> list[str]:
    nxt = spec.get("next")
    if nxt is None:
        return []
    if isinstance(nxt, str):
        nxt = [nxt]
    out = []
    for item in nxt:
        name = str(item)
        if name.startswith("[JumpBack]"):
            name = name[len("[JumpBack]"):]
        if name and name in _load_pipelines():
            out.append(name)
    return out


# 这两个自定义动作在 actions.py 里固定返回 success=False：运行期不会沿 next 继续。
# 静态可达性必须把它们当死胡同，否则会把「必然失败的路径」误判为可走通。
ALWAYS_FAIL_CUSTOM_ACTIONS = frozenset({"RetryFailed", "StopTaskList"})


def _reachable(entry: str) -> set[str]:
    graph = _load_pipelines()
    seen = {entry}
    stack = [entry]
    while stack:
        node = stack.pop()
        spec = graph.get(node, {})
        if spec.get("custom_action") in ALWAYS_FAIL_CUSTOM_ACTIONS:
            continue
        for nxt in _nexts(spec):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


# ---------------------------------------------------- 静态可达性


@pytest.mark.parametrize("task", ["mail", "chest", "sign"])
def test_task_can_reach_success_terminal(task: str) -> None:
    entry = mfa_runner.TASK_ENTRIES[task]
    reached = _reachable(entry)
    hits = reached & SUCCESS_TERMINALS
    assert hits, (
        f"任务 {task}（entry={entry}）到不了成功终止节点：可达 {len(reached)} 个节点，"
        f"含 {sorted(reached & FAILURE_MARKERS)}；节点 {sorted(reached)[:10]}"
    )


# ---------------------------------------------------- 失败标记优先


def test_classify_failure_marker_beats_success_terminal() -> None:
    """同时出现 retry_failed 与 check_main_screen_and_stop 必须判失败（不得假成功）。"""
    nodes = ["retry_failed", "check_main_screen_and_stop"]
    status, reason = mfa_runner._classify(nodes, 1)
    assert status == "failed", f"含失败标记仍判成功: status={status} reason={reason}"
    assert reason == "mfa_task_pipeline_failed"


# ---------------------------------------------------- 顺序 / 停手（伪 Tasker）


class _Node:
    def __init__(self, name: str) -> None:
        self.name = name


class _Job:
    def __init__(self, names: list[str], done: bool = True) -> None:
        self._names = list(names)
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
        return _Job(names)

    def post_stop(self):
        self.stop_calls += 1
        return _Job([], True)

    def add_context_sink(self, sink) -> int:
        self.sink = sink
        return 1

    def remove_context_sink(self, sink_id: int) -> None:
        self.sink = None

    def get_node_detail(self, node_id: int):
        return _Node(_FakeTasker.names.get(node_id, str(node_id)))


@pytest.fixture
def fake_tasker(monkeypatch):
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


def _run(task: str, tmp_path: Path, **kwargs) -> dict:
    from engine.mfa.controller import RecordingClickSink

    return mfa_runner.run_tasks(
        task,
        geometry=_geometry(),
        frame_source=object(),
        click_sink=RecordingClickSink(1280, 720),
        log_dir=tmp_path / "private" / "mfa-log",
        **kwargs,
    )


def test_main_runs_three_tasks_in_fixed_order(fake_tasker, tmp_path: Path) -> None:
    fake_tasker.plan = {
        "mail": {"nodes": ["mail_done"], "clicks": 0},
        "liveness_award": {"nodes": ["check_main_screen_and_stop"], "clicks": 1},
        "activity": {"nodes": ["check_main_screen_and_stop"], "clicks": 2},
    }
    result = _run("main", tmp_path)
    assert result["round"] == "succeeded"
    assert [t["task"] for t in result["tasks"]] == ["mail", "chest", "sign"]
    assert fake_tasker.instances[-1].posted == ["mail", "liveness_award", "activity"]
    # 点击数从 controller 累计，不是函数自报
    assert result["clicks"] == sum(t["clicks"] for t in result["tasks"]) == 3


def test_first_blocked_stops_remaining_tasks(fake_tasker, tmp_path: Path) -> None:
    fake_tasker.plan = {
        "mail": {"nodes": ["mail_done"], "clicks": 0},
        "liveness_award": {"nodes": ["retry_failed"], "clicks": 1},
        "activity": {"nodes": ["check_main_screen_and_stop"], "clicks": 2},
    }
    result = _run("main", tmp_path)
    assert result["round"] == "failed"
    assert [t["task"] for t in result["tasks"]] == ["mail", "chest"]
    assert fake_tasker.instances[-1].posted == ["mail", "liveness_award"]


def test_security_probe_stops_task_with_zero_clicks(fake_tasker, tmp_path: Path) -> None:
    fake_tasker.plan = {"mail": {"nodes": ["mail_done"], "clicks": 0}}
    result = _run("main", tmp_path, security_probe=lambda: True)
    assert result["round"] == "blocked"
    assert result["clicks"] == 0
    task = result["tasks"][0]
    assert task["status"] == "blocked"
    assert task["reason"] == "mfa_task_security_check"
    assert task["clicks"] == 0


def test_geometry_missing_blocks_before_any_task(tmp_path: Path) -> None:
    from engine.mfa.controller import RecordingClickSink

    result = mfa_runner.run_tasks(
        "main", geometry=None, frame_source=object(),
        click_sink=RecordingClickSink(1280, 720),
        log_dir=tmp_path / "private" / "mfa-log",
    )
    assert result["round"] == "blocked"
    assert result["clicks"] == 0
    assert result["tasks"][0]["reason"] == "mfa_geometry_unverified"


# ---------------------------------------------------- 真实 maafw 回放（CI mfa job）


def test_real_replay_mail_terminal_is_already_done(tmp_path: Path) -> None:
    """真实 maafw：mail 终止帧回放 → already_done、clicks=0。"""
    maaw = pytest.importorskip("maa")  # noqa: F841
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")

    from engine.mfa.controller import RecordingClickSink
    from engine.mfa.sources import StaticFrameSource

    with Image.open(RESOURCE_DIR / "image" / "Mail" / "mail_done.png") as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
    template = rgb[:, :, ::-1].copy()
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    h, w = template.shape[:2]
    frame[100:100 + h, 100:100 + w] = template
    sink = RecordingClickSink(1280, 720)
    result = mfa_runner.run_tasks(
        "mail", geometry=_geometry(), frame_source=StaticFrameSource(frame),
        click_sink=sink, log_dir=tmp_path / "private" / "mfa-log", per_task_ms=30000,
    )
    assert result["round"] == "succeeded", result
    task = result["tasks"][0]
    assert task["status"] == "already_done"
    assert task["clicks"] == 0 and result["clicks"] == 0
    assert sink.points == []

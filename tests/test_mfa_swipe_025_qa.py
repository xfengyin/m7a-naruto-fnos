"""0.1.25 QA 负控：sign 必经 Swipe 通道（CdpSwipeSink / swipe_sink 注入 / 真实回放）。

架构师 0.1.24 阻断项：sign 必需经过 `swipes_for_monthly_sign`（Activity.json），
而真机路径曾写死 `swipe_sink=DisabledSwipeSink()` → 永远 `swipe_blocked`。
本文件独立验证：
- CdpSwipeSink 的 raw px → /dpr → CSS 映射、video_rect 校验、拒绝非法输入；
- run_tasks 支持 swipe_sink 注入；sink 被禁用时给明确 `mfa_swipe_sink_unavailable`
  且不拖成 timeout；
- 真实 maafw 合成帧：check_no_energy → swipes_for_monthly_sign → mouthly_sign_tab
  → check_mouthly_signature_title → check_main_screen_and_stop，且记录到 1 次 swipe。
旧实现（741978b）上本文件必红：无 CdpSwipeSink、run_tasks 无 swipe_sink 参数、
sink 禁用时没有 mfa_swipe_sink_unavailable。
"""

from __future__ import annotations

import inspect
import sys
import time
import types
from pathlib import Path

import pytest

from engine.mfa import runner as mfa_runner
from engine.mfa.geometry import FrameGeometry


class _Transport:
    def __init__(self, *, rect=(0, 0, 1280, 720), ok: bool = True) -> None:
        self._rect = rect
        self.ok = ok
        self.calls: list[tuple[int, int, int, int, int]] = []

    def video_rect(self):
        return self._rect

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        self.calls.append((x1, y1, x2, y2, duration))
        return self.ok


def test_cdp_swipe_sink_maps_dpr_and_records() -> None:
    from engine.mfa.live import CdpSwipeSink

    t = _Transport()
    sink = CdpSwipeSink(t, dpr=2.0)
    assert sink.swipe(400, 600, 400, 200, 300) is True
    assert t.calls == [(200, 300, 200, 100, 300)], t.calls
    assert sink.points == [(400, 600, 400, 200, 300)]


def test_cdp_swipe_sink_rejects_out_of_rect() -> None:
    from engine.mfa.live import CdpSwipeSink

    t = _Transport()
    sink = CdpSwipeSink(t, dpr=1.0)
    assert sink.swipe(50, 500, 50, 1000, 300) is False, "终点越界必须拒绝"
    assert sink.swipe(-5, 100, 50, 200, 300) is False
    assert t.calls == [] and sink.points == []


def test_cdp_swipe_sink_rejects_missing_rect_and_failed_transport() -> None:
    from engine.mfa.live import CdpSwipeSink

    missing = _Transport(rect=None)
    assert CdpSwipeSink(missing, dpr=1.0).swipe(10, 10, 10, 100, 50) is False
    assert missing.calls == []

    failed = _Transport(ok=False)
    sink = CdpSwipeSink(failed, dpr=1.0)
    assert sink.swipe(10, 10, 10, 100, 50) is False
    assert sink.points == [], "传输失败不得记录成功点"


def test_cdp_swipe_sink_rejects_negative_duration_and_missing_method() -> None:
    from engine.mfa.live import CdpSwipeSink

    t = _Transport()
    assert CdpSwipeSink(t, dpr=1.0).swipe(10, 10, 10, 100, -1) is False

    class _NoSwipe:
        def video_rect(self):
            return (0, 0, 1280, 720)

    assert CdpSwipeSink(_NoSwipe(), dpr=1.0).swipe(10, 10, 10, 100, 50) is False


def test_run_tasks_exposes_swipe_sink_parameter() -> None:
    sig = inspect.signature(mfa_runner.run_tasks)
    assert "swipe_sink" in sig.parameters, "run_tasks 必须能注入 swipe_sink（0.1.25 接口）"


# ---------------------------------------------------- 伪 Tasker：swipe 注入/停手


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
        self.controller = None
        self.sink = None
        self.stop_calls = 0
        _FakeTasker.instances.append(self)

    def bind(self, resource, controller) -> bool:
        self.controller = controller
        self.inited = True
        return True

    def add_context_sink(self, sink) -> int:
        self.sink = sink
        return 1

    def remove_context_sink(self, sink_id: int) -> None:
        self.sink = None

    def post_task(self, entry: str):
        self.posted.append(entry)
        spec = _FakeTasker.plan.get(entry, {})
        if spec.get("swipe"):
            self.controller.swipe(50, 500, 50, 200, 100)
        names = list(spec.get("nodes", []))
        _FakeTasker.names = {i: name for i, name in enumerate(names)}
        return _Job(names, done=bool(spec.get("done", True)))

    def post_stop(self):
        self.stop_calls += 1
        return _Job([], True)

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


def _geo() -> FrameGeometry:
    return FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))


def test_run_tasks_swipe_without_sink_blocks_with_explicit_reason(fake_tasker, tmp_path: Path) -> None:
    from engine.mfa.controller import RecordingClickSink

    fake_tasker.plan = {"activity": {
        "nodes": ["swipes_for_monthly_sign", "check_main_screen_and_stop"], "swipe": True}}
    result = mfa_runner.run_tasks(
        "sign", geometry=_geo(), frame_source=object(),
        click_sink=RecordingClickSink(1280, 720),
        log_dir=tmp_path / "private" / "mfa-log", per_task_ms=2000,
    )
    assert result["round"] == "blocked", result
    task = result["tasks"][0]
    assert task["status"] == "blocked"
    assert task["reason"] == "mfa_swipe_sink_unavailable", task


def test_run_tasks_swipe_with_recording_sink_succeeds(fake_tasker, tmp_path: Path) -> None:
    from engine.mfa.controller import RecordingClickSink, RecordingSwipeSink

    fake_tasker.plan = {"activity": {
        "nodes": ["swipes_for_monthly_sign", "check_main_screen_and_stop"], "swipe": True}}
    swipe_sink = RecordingSwipeSink(1280, 720)
    result = mfa_runner.run_tasks(
        "sign", geometry=_geo(), frame_source=object(),
        click_sink=RecordingClickSink(1280, 720), swipe_sink=swipe_sink,
        log_dir=tmp_path / "private" / "mfa-log", per_task_ms=2000,
    )
    assert result["round"] == "succeeded", result
    assert wipe_points(swipe_sink) == [(50, 500, 50, 200, 100)]


def wipe_points(sink) -> list[tuple[int, int, int, int, int]]:
    return list(sink.points)


def test_run_tasks_swipe_blocked_is_not_timeout(fake_tasker, tmp_path: Path) -> None:
    from engine.mfa.controller import RecordingClickSink

    fake_tasker.plan = {"activity": {"nodes": [], "done": False, "swipe": True}}
    result = mfa_runner.run_tasks(
        "sign", geometry=_geo(), frame_source=object(),
        click_sink=RecordingClickSink(1280, 720),
        log_dir=tmp_path / "private" / "mfa-log", per_task_ms=3000,
    )
    assert result["tasks"][0]["reason"] == "mfa_swipe_sink_unavailable", result


# ------------------------------------------------ 真实 maafw 合成帧回放


def test_real_replay_check_no_energy_swipe_chain_to_terminal(tmp_path: Path) -> None:
    """真实 maafw：check_no_energy → swipes_for_monthly_sign → mouthly_sign_tab → 终止。"""
    pytest.importorskip("maa")
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    from maa.tasker import Tasker

    from engine.mfa.controller import (
        RecordingClickSink, RecordingSwipeSink, StartCloudCustomController,
    )
    from engine.mfa.runner import RESOURCE_DIR, _make_node_sink, build_resource
    from engine.mfa.sources import StaticFrameSource

    def blit(frame, rel: str, x: int, y: int) -> None:
        with Image.open(RESOURCE_DIR / "image" / rel) as im:
            tpl = np.asarray(im.convert("RGB"), dtype=np.uint8)[:, :, ::-1].copy()
        h = min(tpl.shape[0], frame.shape[0] - y)
        w = min(tpl.shape[1], frame.shape[1] - x)
        frame[y:y + h, x:x + w] = tpl[:h, :w]

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    blit(frame, "Startup/main_green_masked.png", 0, 0)
    blit(frame, "Activity/sign.png", 100, 400)
    blit(frame, "Activity/title.png", 500, 400)

    log_dir = tmp_path / "private" / "mfa-log"
    resource, _actions = build_resource(log_dir)
    # mouthly_sign_tab 原始是中文 OCR（每月签到），容器无 CJK 字体 → 仅把该节点的识别改为
    # 模板匹配 Activity/sign.png，其余节点（含 Swipe 的 swipes_for_monthly_sign）用真实闭包。
    assert resource.override_pipeline({
        "mouthly_sign_tab": {
            "recognition": "TemplateMatch",
            "template": "Activity/sign.png",
            "roi": [0, 0, 1280, 720],
            "threshold": 0.9,
            "action": "Click",
            "next": ["check_mouthly_signature_title"],
        },
    })
    click_sink = RecordingClickSink(1280, 720)
    swipe_sink = RecordingSwipeSink(1280, 720)
    ctl = StartCloudCustomController(
        geometry=_geo(), frame_source=StaticFrameSource(frame),
        click_sink=click_sink, swipe_sink=swipe_sink,
    )
    assert ctl.set_screenshot_use_raw_size(True)
    ctl.post_connection().wait()
    tasker = Tasker()
    assert tasker.bind(resource, ctl) and tasker.inited
    sink = _make_node_sink()
    sid = tasker.add_context_sink(sink)
    try:
        job = tasker.post_task("check_no_energy")
        deadline = time.monotonic() + 25.0
        while not job.done and time.monotonic() < deadline:
            time.sleep(0.05)
        assert job.done, "swipe 合成帧链未在超时内结束"
        names = list(sink.names)
    finally:
        if sid is not None:
            tasker.remove_context_sink(sid)

    assert "swipes_for_monthly_sign" in names, names
    assert "mouthly_sign_tab" in names, names
    assert "check_mouthly_signature_title" in names, names
    assert "check_main_screen_and_stop" in names, names
    assert "retry_failed" not in names, names
    assert len(swipe_sink.points) >= 1, "必须真实触发并记录一次 Swipe"
    sx1, sy1, sx2, sy2, duration = swipe_sink.points[0]
    assert sy2 < sy1, f"swipe 应自上向下: {swipe_sink.points}"
    assert swipe_sink.points[0][4] > 0

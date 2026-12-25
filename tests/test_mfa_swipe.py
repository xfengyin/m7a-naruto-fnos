"""0.1.25 滑动通道（Swipe）负控：CDP swipe sink、runner 注入与真实回放。

覆盖：
- CdpSwipeSink：raw px → /dpr → CSS、video_rect 校验、越界/缺矩形/失败返回 False；
- CdpTransport.swipe：mousePressed → 分步 mouseMoved → mouseReleased；越界不派发；
- LiveStartCloudController 默认接 CdpSwipeSink；
- run_tasks：swipe_sink 注入生效；未注入（DisabledSwipeSink）时 pipeline 需要滑动 → 明确
  阻断 `mfa_swipe_sink_unavailable`（不静默失败/不等到超时/不落 retry_failed）；
- 真实 maafw 合成帧回放：check_no_energy → swipes_for_monthly_sign → mouthly_sign_tab →
  check_mouthly_signature_title → check_main_screen_and_stop（RecordingSwipeSink 记录滑动）。
"""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path

import pytest

from engine.mfa import runner as mfa_runner
from engine.mfa.controller import RecordingClickSink, RecordingSwipeSink
from engine.mfa.geometry import FrameGeometry


class _FakeTransport:
    def __init__(self, rect=(0, 0, 1280, 577), ok: bool = True) -> None:
        self.rect = list(rect) if rect is not None else None
        self.ok = ok
        self.swipes: list[tuple[int, int, int, int, int]] = []

    def video_rect(self):
        return self.rect

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        self.swipes.append((x1, y1, x2, y2, duration))
        return self.ok


# ---- CdpSwipeSink ----


def test_cdp_swipe_sink_maps_dpr_and_appends_point() -> None:
    from engine.mfa.live import CdpSwipeSink

    t = _FakeTransport()
    sink = CdpSwipeSink(t, dpr=2.0)
    assert sink.swipe(200, 100, 400, 300, 150) is True
    assert t.swipes == [(100, 50, 200, 150, 150)]
    assert sink.points == [(200, 100, 400, 300, 150)]


def test_cdp_swipe_sink_rejects_out_of_rect_and_missing_rect() -> None:
    from engine.mfa.live import CdpSwipeSink

    t = _FakeTransport(rect=(0, 0, 1280, 577))
    sink = CdpSwipeSink(t, dpr=1.0)
    assert sink.swipe(100, 100, 3000, 100, 100) is False
    assert sink.swipe(100, 100, 100, 3000, 100) is False
    assert t.swipes == [] and sink.points == []

    t2 = _FakeTransport(rect=None)
    assert CdpSwipeSink(t2, dpr=1.0).swipe(100, 100, 200, 200, 100) is False
    assert t2.swipes == []


def test_cdp_swipe_sink_transport_failure_and_negative_duration() -> None:
    from engine.mfa.live import CdpSwipeSink

    failing = _FakeTransport(ok=False)
    sink = CdpSwipeSink(failing, dpr=1.0)
    assert sink.swipe(100, 100, 200, 200, 100) is False
    assert sink.points == []

    t = _FakeTransport()
    assert CdpSwipeSink(t, dpr=1.0).swipe(100, 100, 200, 200, -1) is False
    assert t.swipes == []

    class _NoSwipe:
        def video_rect(self):
            return [0, 0, 1280, 577]

    assert CdpSwipeSink(_NoSwipe(), dpr=1.0).swipe(100, 100, 200, 200, 100) is False


# ---- CdpTransport.swipe ----


def test_cdp_transport_swipe_dispatches_pressed_moves_released(monkeypatch) -> None:
    from engine.game_login_cdp import CdpTransport

    t = CdpTransport()
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(t, "video_rect", lambda: [0, 0, 1280, 577])
    monkeypatch.setattr(t, "_call",
                        lambda method, params: calls.append((method, params)) or {"ok": True})
    assert t.swipe(100, 100, 200, 300, 150) is True
    assert all(method == "Input.dispatchMouseEvent" for method, _ in calls)
    types_ = [params["type"] for _, params in calls]
    assert types_[0] == "mousePressed"
    assert types_[-1] == "mouseReleased"
    assert "mouseMoved" in types_ and len(types_) >= 4
    assert calls[0][1]["x"] == 100 and calls[0][1]["y"] == 100
    last_move = calls[-2][1]
    assert last_move["x"] == 200 and last_move["y"] == 300
    assert calls[-1][1]["x"] == 200 and calls[-1][1]["y"] == 300


def test_cdp_transport_swipe_out_of_bounds_or_failure_dispatches_nothing(monkeypatch) -> None:
    from engine.game_login_cdp import CdpTransport

    t = CdpTransport()
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(t, "video_rect", lambda: [0, 0, 1280, 577])
    monkeypatch.setattr(t, "_call",
                        lambda method, params: calls.append((method, params)) or {"ok": True})
    assert t.swipe(2000, 100, 200, 300, 100) is False
    assert calls == []
    monkeypatch.setattr(t, "video_rect", lambda: None)
    assert t.swipe(100, 100, 200, 300, 100) is False
    assert calls == []
    monkeypatch.setattr(t, "video_rect", lambda: [0, 0, 1280, 577])
    monkeypatch.setattr(t, "_call", lambda method, params: None)
    assert t.swipe(100, 100, 200, 300, 100) is False


# ---- LiveStartCloudController 默认接 CdpSwipeSink ----


def test_live_controller_defaults_to_cdp_swipe_sink() -> None:
    from engine.mfa import live

    t = _FakeTransport()
    geo = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    ctl = live.LiveStartCloudController(geometry=geo, transport=t, dpr=1.0)
    assert isinstance(ctl.swipe_sink, live.CdpSwipeSink)
    assert ctl.swipe(100, 100, 200, 300, 120) is True
    assert t.swipes == [(100, 100, 200, 300, 120)]
    assert ctl.swipe_count == 1


# ---- run_tasks：swipe_sink 注入 + 明确 blocked 原因 ----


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
        self.controller = None
        self.sink = None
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
        return _Job([], done=True)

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


def test_run_tasks_swipe_without_sink_blocks_with_explicit_reason(fake_tasker, tmp_path) -> None:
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


def test_run_tasks_swipe_with_recording_sink_succeeds(fake_tasker, tmp_path) -> None:
    fake_tasker.plan = {"activity": {
        "nodes": ["swipes_for_monthly_sign", "check_main_screen_and_stop"], "swipe": True}}
    swipe_sink = RecordingSwipeSink(1280, 720)
    result = mfa_runner.run_tasks(
        "sign", geometry=_geo(), frame_source=object(),
        click_sink=RecordingClickSink(1280, 720), swipe_sink=swipe_sink,
        log_dir=tmp_path / "private" / "mfa-log", per_task_ms=2000,
    )
    assert result["round"] == "succeeded", result
    assert result["tasks"][0]["status"] == "already_done"
    assert swipe_sink.points == [(50, 500, 50, 200, 100)]


def test_run_tasks_swipe_does_not_report_timeout_when_blocked(fake_tasker, tmp_path) -> None:
    """sink 禁用时必须在事件上停手，而不是拖到 mfa_task_timeout。"""
    fake_tasker.plan = {"activity": {"nodes": [], "done": False, "swipe": True}}
    result = mfa_runner.run_tasks(
        "sign", geometry=_geo(), frame_source=object(),
        click_sink=RecordingClickSink(1280, 720),
        log_dir=tmp_path / "private" / "mfa-log", per_task_ms=2000,
    )
    assert result["tasks"][0]["reason"] == "mfa_swipe_sink_unavailable"


# ---- 真实 maafw 合成帧回放（CI mfa job；无 maafw 时跳过） ----


def test_real_swipe_chain_check_no_energy_to_terminal(tmp_path: Path) -> None:
    """真实 maafw：check_no_energy → swipes_for_monthly_sign → mouthly_sign_tab → 终止。"""
    pytest.importorskip("maa")
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    from maa.tasker import Tasker

    from engine.mfa.controller import StartCloudCustomController
    from engine.mfa.runner import _make_node_sink, build_resource
    from engine.mfa.sources import StaticFrameSource

    resource_root = Path(__file__).resolve().parents[1] / "app" / "engine" / "mfa" / "resource" / "base"

    def blit(frame, rel: str, x: int, y: int) -> None:
        with Image.open(resource_root / "image" / rel) as im:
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
    # mouthly_sign_tab 的 OCR(每月签到) 用模板替代：合成帧不依赖 CJK 字体；只改识别与 next，
    # 保留点击语义，整条链的其余节点（含 Swipe）都用真实闭包 pipeline。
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
    # begin [80,600,50,50] / end [80,300,50,50] 的中心：方向自上向下、同一 x
    assert 80 <= sx1 <= 130 and 80 <= sx2 <= 130, swipe_sink.points
    assert sy1 > sy2, swipe_sink.points
    assert duration == 200, swipe_sink.points
    assert ctl.swipe_count >= 1

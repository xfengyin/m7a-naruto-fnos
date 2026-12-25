from __future__ import annotations

import pytest

maaw = pytest.importorskip("maa")
np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

from engine.mfa_spike.controller import RecordingClickSink, StartCloudCustomController
from engine.mfa_spike.geometry import FrameGeometry
from engine.mfa_spike.runner import RESOURCE_DIR, run_mail_replay
from engine.mfa_spike.sources import StaticFrameSource


def _template_bgr(rel: str):
    with Image.open(RESOURCE_DIR / "image" / rel) as image:
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    return rgb[:, :, ::-1].copy()


def test_controller_normalizes_and_maps_click(tmp_path) -> None:
    geometry = FrameGeometry.from_video_element(
        (1280, 633), (0, 0, 1280, 633), (1920, 1080))
    raw = np.zeros((633, 1280, 3), dtype=np.uint8)
    raw[:, 78:1203] = (10, 20, 30)
    sink = RecordingClickSink(1280, 633)
    ctl = StartCloudCustomController(
        geometry=geometry, frame_source=StaticFrameSource(raw), click_sink=sink)
    assert ctl.connect() is True
    normalized = ctl.screencap()
    assert normalized.shape == (720, 1280, 3)
    assert tuple(int(v) for v in normalized[360, 640]) == (10, 20, 30)
    assert ctl.click(640, 360) is True
    assert sink.points == [(641, 317)]
    assert ctl.start_app("x") is False and ctl.stop_app("x") is False
    assert ctl.touch_down(0, 1, 1, 1) is False
    assert "start_app_blocked" in ctl.events


def test_mail_template_only_replay_stops_without_clicks(tmp_path) -> None:
    geometry = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    template = _template_bgr("Mail/mail_done.png")
    h, w = template.shape[:2]
    frame[100:100 + h, 100:100 + w] = template
    result = run_mail_replay(
        geometry=geometry, frame_source=StaticFrameSource(frame),
        log_dir=tmp_path / "private" / "mfa-log",
        enable_recorded_clicks=True, timeout_ms=30000,
    )
    assert result["timed_out"] is False, result
    assert "mail_done" in result["nodes"], result
    assert result["clicks"] == 0 and result["recorded_clicks"] == []
    assert result["actions"] == {"StopTaskList": 0, "RetryFailed": 0}

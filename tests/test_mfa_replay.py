from __future__ import annotations

import pytest

maaw = pytest.importorskip("maa")
np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

from engine.mfa.controller import RecordingClickSink, StartCloudCustomController
from engine.mfa.geometry import FrameGeometry
from engine.mfa.runner import RESOURCE_DIR, run_tasks
from engine.mfa.sources import StaticFrameSource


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


def test_mail_terminal_frame_counts_as_already_done(tmp_path) -> None:
    geometry = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    template = _template_bgr("Mail/mail_done.png")
    h, w = template.shape[:2]
    frame[100:100 + h, 100:100 + w] = template
    sink = RecordingClickSink(1280, 720)
    result = run_tasks(
        "mail", geometry=geometry, frame_source=StaticFrameSource(frame),
        click_sink=sink, log_dir=tmp_path / "private" / "mfa-log",
        per_task_ms=30000,
    )
    assert result["round"] == "succeeded", result
    task = result["tasks"][0]
    assert task["task"] == "mail" and task["status"] == "already_done"
    assert task["clicks"] == 0 and result["clicks"] == 0
    assert sink.points == []

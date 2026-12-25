from __future__ import annotations

import pytest

maaw = pytest.importorskip("maa")
np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

import time

from maa.tasker import Tasker

from engine.mfa.controller import RecordingClickSink, StartCloudCustomController
from engine.mfa.geometry import FrameGeometry
from engine.mfa.runner import (
    RESOURCE_DIR,
    _classify,
    _make_node_sink,
    build_resource,
    run_tasks,
)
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


def _run_entry(tasker, entry: str, timeout: float = 25.0) -> list[str]:
    sink = _make_node_sink()
    sid = tasker.add_context_sink(sink)
    try:
        job = tasker.post_task(entry)
        deadline = time.monotonic() + timeout
        while not job.done and time.monotonic() < deadline:
            time.sleep(0.05)
        assert job.done, "MFA entry 未在超时内结束: %s" % entry
        return list(sink.names)
    finally:
        if sid is not None:
            tasker.remove_context_sink(sid)


def test_sign_tail_synthetic_frame_reaches_success_terminal(tmp_path) -> None:
    """sign 结束节点必须能不经 retry_failed 走到成功终止节点（闭包口径回归）。"""
    geometry = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    main_img = _template_bgr("Startup/main_green_masked.png")
    mh, mw = main_img.shape[:2]
    frame[0:mh, 0:mw] = main_img
    title = _template_bgr("Activity/title.png")
    th, tw = title.shape[:2]
    frame[400:400 + th, 500:500 + tw] = title

    resource, _actions = build_resource(tmp_path / "private" / "mfa-log-sign")
    ctl = StartCloudCustomController(
        geometry=geometry, frame_source=StaticFrameSource(frame),
        click_sink=RecordingClickSink(1280, 720))
    ctl.set_screenshot_use_raw_size(True)
    ctl.post_connection().wait()
    tasker = Tasker()
    assert tasker.bind(resource, ctl) and tasker.inited

    names = _run_entry(tasker, "check_mouthly_signature_title")

    assert "check_mouthly_signature_title" in names, names
    assert "back_main_screen_and_stop" in names, names
    assert "check_main_screen_and_stop" in names, names
    assert "retry_failed" not in names and "back_main_screen_failed" not in names, names
    status, reason = _classify(names)
    assert status in ("done", "already_done") and reason is None, (status, reason)


def test_ocr_model_loads_and_recognizes_text(tmp_path) -> None:
    """OCR 模型冒烟：模型路径/文件缺失或 OCR 不可用时本用例必红。"""
    from pathlib import Path

    from PIL import ImageDraw, ImageFont

    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if not Path(font_path).is_file():
        pytest.skip("缺少 DejaVu 字体，无法渲染 OCR 测试文字")
    geometry = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    resource, _actions = build_resource(tmp_path / "private" / "mfa-log-ocr")
    assert resource.override_pipeline({
        "ocr_smoke": {"recognition": "OCR", "expected": "MAIL 12345",
                      "roi": [0, 0, 800, 300]}})
    image = Image.new("RGB", (1280, 720), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.text((40, 40), "MAIL 12345", fill=(255, 255, 255),
              font=ImageFont.truetype(font_path, 64))
    frame = np.asarray(image, dtype=np.uint8)[:, :, ::-1].copy()
    ctl = StartCloudCustomController(
        geometry=geometry, frame_source=StaticFrameSource(frame),
        click_sink=RecordingClickSink(1280, 720))
    ctl.set_screenshot_use_raw_size(True)
    ctl.post_connection().wait()
    tasker = Tasker()
    assert tasker.bind(resource, ctl) and tasker.inited
    names = _run_entry(tasker, "ocr_smoke")
    assert "ocr_smoke" in names, "OCR 模型未加载或未识别出文字: %s" % names

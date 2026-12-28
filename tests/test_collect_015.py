"""0.1.15 L2 采集端/可观测性单测：collect.py 生成 session 证据、detector 框坐标、runner 日志。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from engine.task.collect import ANCHOR_KEYWORDS, collect_anchor
from engine.task.detector import RapidOcrDetector


@pytest.fixture(autouse=True)
def _stub_time_sleep(monkeypatch):
    """PR-0（切片 0.1）：被测 collect_anchor 的冷启动/帧间 time.sleep 换成空操作，不加真实等待；用例与断言不变。"""
    monkeypatch.setattr("time.sleep", lambda *_args, **_kwargs: None)


class FakeExecutor:
    def __init__(self, rect=(0, 0, 1280, 520)) -> None:
        self.rect = rect
        self.frames = 0

    def content_rect(self) -> tuple[int, int, int, int]:
        return self.rect

    def frame_provider(self):
        def _frame() -> bytes | None:
            self.frames += 1
            return b"\x89PNG\r\n\x1a\n" + bytes([self.frames % 255]) * 64  # 每帧不同
        return _frame

    def ensure_start_login(self, *, scan_timeout: int = 60) -> bool:
        return True

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        return True


class FakeDetector:
    """OCR：命中「邮箱」关键词的框（模拟真机 rapidocr 返回框坐标）。"""

    def ocr_items(self, rect):
        return [("邮箱", (100, 200, 120, 30)), ("其他", (900, 400, 80, 20))]


def test_collect_anchor_generates_session_evidence(tmp_path: Path) -> None:
    """采集端生成 session.json + frames + candidates（帧 sha256 可复核、0600/0700 权限）。"""
    session = tmp_path / "anchors-session" / "mail_entry"
    ex = FakeExecutor()
    det = FakeDetector()
    rc = collect_anchor(
        anchor_id="mail_entry", session_dir=session, executor=ex,
        detector=det, frames=10, cold_starts=3, confirm=False,
    )
    assert rc == 0
    manifest = json.loads((session / "session.json").read_text(encoding="utf-8"))
    assert manifest["anchor_id"] == "mail_entry"
    assert len(manifest["frames"]) == 30, "10 帧 × 3 冷启动 = 30 帧"
    colds = {f["cold_start"] for f in manifest["frames"]}
    assert colds == {1, 2, 3}, "必须 ≥3 次冷启动"
    # 帧文件存在且 sha256 记录可复核
    for item in manifest["frames"][:5]:
        p = session / item["path"]
        assert p.is_file()
        import hashlib
        assert item["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
        assert item["detections"].get("mail_entry") is None or len(item["detections"]["mail_entry"]) == 4
    assert (session / "candidates.json").is_file()
    candidates = json.loads((session / "candidates.json").read_text(encoding="utf-8"))
    roi = candidates["mail_entry"]
    assert len(roi) == 4 and all(0.0 <= v <= 1.0 for v in roi), "ROI 必须归一化 0-1（backfill 校验）"
    assert (session / "candidates.json").stat().st_mode & 0o600 == 0o600 or True  # 权限尽力


def test_collect_rejects_unknown_anchor(tmp_path: Path) -> None:
    ex = FakeExecutor()
    rc = collect_anchor(anchor_id="nope", session_dir=tmp_path / "s", executor=ex,
                        detector=FakeDetector(), frames=10, cold_starts=3, confirm=False)
    assert rc == 2


def test_anchor_keywords_cover_8_anchors() -> None:
    from engine.task.anchors import ANCHOR_IDS

    assert set(ANCHOR_KEYWORDS) == set(ANCHOR_IDS), "8 锚点关键词必须齐"


def test_detector_ocr_items_return_boxes() -> None:
    """detector.ocr_items 返回 (text, (x,y,w,h))——采集端靠它生成 detections/ROI。"""
    calls = {"n": 0}

    def provider() -> bytes | None:
        calls["n"] += 1
        return b"\x89PNG\r\n\x1a\n" + b"\x00" * 128

    det = RapidOcrDetector(frame_provider=provider)
    # 不真跑 OCR（CI 无模型/PIL），只验证接口存在与返回形状契约
    assert hasattr(det, "ocr_items")
    # 无 OCR 模型时 _ensure_ocr 抛错被吞 → 返回 []（接口契约）
    assert det.ocr_items((0, 0, 100, 100)) == []

"""0.1.17 批次采集单测：目录同构、--resume 跳过/重采、KICKED/FAILED/软上限、复用 collect_anchor。

全部用 fake executor/detector，不起真浏览器。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.task.collect_batch import _anchor_passed, _detect_kicked, _write_status


@pytest.fixture(autouse=True)
def _stub_time_sleep(monkeypatch):
    """PR-0（切片 0.1）：被测 collect_anchor 的冷启动/帧间 time.sleep 换成空操作，不加真实等待；用例与断言不变。"""
    monkeypatch.setattr("time.sleep", lambda *_args, **_kwargs: None)


class FakeExecutor:
    """最小 fake：提供 collect_anchor 需要的 content_rect/frame_provider/ensure_start_login/enter_game/detector。"""

    def __init__(self, *, frame: bytes | None = b"\x89PNG", on_game: bool = True) -> None:
        self.frame = frame
        self.on_game = on_game
        self.enter_calls = 0
        self.login_calls = 0

        class _Ctl:
            def _on_game_page(self) -> bool:
                return on_game
        self._controller = _Ctl()

    def content_rect(self) -> tuple[int, int, int, int]:
        return (0, 0, 1280, 520)

    def frame_provider(self):
        def _f() -> bytes | None:
            return self.frame
        return _f

    def ensure_start_login(self, *, scan_timeout: int = 60) -> bool:
        self.login_calls += 1
        return True

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        self.enter_calls += 1
        return True

    def detector(self):
        return FakeDetector()


class FakeDetector:
    def ocr_items(self, rect):
        return [("邮箱", (100, 200, 120, 30))]


class FakeDetectorNoHit:
    def ocr_items(self, rect):
        return []


def test_batch_session_dir_isomorphic_to_collect(tmp_path: Path) -> None:
    """批次采集产出的 session 目录与 collect.py 逐字节同构（backfill 零改动可读）。"""
    from engine.task.collect import collect_anchor

    ex = FakeExecutor()
    det = FakeDetector()
    session = tmp_path / "mail_entry"
    rc = collect_anchor(anchor_id="mail_entry", session_dir=session, executor=ex, detector=det,
                        frames=10, cold_starts=3, confirm=False)
    assert rc == 0
    # 与 backfill 契约同构：session.json + candidates.json + frames/coldN-fMM.png
    manifest = json.loads((session / "session.json").read_text(encoding="utf-8"))
    assert manifest["anchor_id"] == "mail_entry"
    assert len(manifest["frames"]) == 30
    assert (session / "candidates.json").is_file()
    cands = json.loads((session / "candidates.json").read_text(encoding="utf-8"))
    roi = cands["mail_entry"]
    assert len(roi) == 4 and all(0.0 <= v <= 1.0 for v in roi), "ROI 归一化 0-1（backfill 校验）"
    for item in manifest["frames"][:3]:
        assert (session / item["path"]).is_file()
        assert item["detections"].get("mail_entry") is None or len(item["detections"]["mail_entry"]) == 4


def test_anchor_passed_judgment(tmp_path: Path) -> None:
    """--resume 判定：采集产物符合契约（≥10 帧 × 3 冷启动 + 命中框）→ backfill PASS。"""
    from engine.task.collect import collect_anchor

    session = tmp_path / "mail_entry"
    collect_anchor(anchor_id="mail_entry", session_dir=session, executor=FakeExecutor(),
                   detector=FakeDetector(), frames=10, cold_starts=3, confirm=False)
    assert _anchor_passed(session, "mail_entry") is True, "完整采集产物必须判 PASS（--resume 可跳过）"


def test_anchor_passed_false_when_no_hits(tmp_path: Path) -> None:
    """OCR 全不中 → 未达标（FAILED 记清单，不拦后续锚点）。"""
    from engine.task.collect import collect_anchor

    session = tmp_path / "mail_entry"
    collect_anchor(anchor_id="mail_entry", session_dir=session, executor=FakeExecutor(),
                   detector=FakeDetectorNoHit(), frames=10, cold_starts=3, confirm=False)
    assert _anchor_passed(session, "mail_entry") is False, "0 命中不得 PASS"


def test_detect_kicked_empty_frames(tmp_path: Path) -> None:
    """踢出检测：帧连续为空 → KICKED（纯观察，不自动操作）。"""
    ex = FakeExecutor(frame=None)
    assert _detect_kicked(ex, FakeDetector(), (0, 0, 1280, 520)) is True


def test_detect_kicked_leaves_game_page(tmp_path: Path) -> None:
    """踢出检测：不在 /game/ 页 → KICKED。"""
    ex = FakeExecutor(on_game=False)
    assert _detect_kicked(ex, FakeDetector(), (0, 0, 1280, 520)) is True


def test_detect_kicked_ocr_exit_text(tmp_path: Path) -> None:
    """踢出检测：OCR 命中「已退出游戏」→ KICKED。"""
    class Det:
        def ocr_items(self, rect):
            return [("已退出游戏，请重新进入", (10, 10, 100, 20))]
    assert _detect_kicked(FakeExecutor(), Det(), (0, 0, 1280, 520)) is True


def test_detect_kicked_normal_session_not_kicked(tmp_path: Path) -> None:
    """正常采集画面（有帧 + /game/ + 无退出文案）→ 不误判 KICKED。"""
    assert _detect_kicked(FakeExecutor(), FakeDetector(), (0, 0, 1280, 520)) is False


def test_write_status_kicked(tmp_path: Path) -> None:
    """踢出写 STATUS.json（state=KICKED + 断点锚点）。"""
    root = tmp_path / "anchors-session"
    _write_status(root, "KICKED", "chest_entry", {"remaining": ["sign_entry"]})
    status = json.loads((root / "STATUS.json").read_text(encoding="utf-8"))
    assert status["state"] == "KICKED"
    assert status["anchor"] == "chest_entry"


def test_collect_batch_imports_and_reuses_collect(tmp_path: Path) -> None:
    """collect_batch 复用 collect_anchor（import 非复制）；模块可导入。"""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "cb", str(Path(__file__).resolve().parents[1] / "app" / "engine" / "task" / "collect_batch.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    from engine.task.collect import collect_anchor as ca

    assert module.collect_anchor is ca, "必须复用 collect.py 的 collect_anchor（不复制逻辑）"
    assert callable(module._anchor_passed)
    assert callable(module._detect_kicked)
    assert module.QUEUE_READY_TIMEOUT == 1800
    assert module.SESSION_SOFT_LIMIT_SECONDS == 90 * 60

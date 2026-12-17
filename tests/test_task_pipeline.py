"""流水线单测（narutomobile 流程思想落地）：步骤序、有序 next、已领取、超时、锚点红线。"""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.task.anchors import AnchorRegistry
from engine.task.detector import NullDetector
from engine.task.pipeline import ACT_CLICK, REC_OCR, REC_WAIT, Pipeline, Step, StepTimeout


class FakeExecutor:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []

    def ready(self) -> bool:
        return True

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def content_rect(self) -> tuple[int, int, int, int]:
        return (0, 0, 1280, 520)


class KeywordDetector:
    def __init__(self, keywords: list[str] | None = None) -> None:
        self.keywords = keywords or []

    def ocr_texts(self, rect: tuple[int, int, int, int]) -> list[str]:
        return list(self.keywords)

    def match_template(self, template: str, rect: tuple[int, int, int, int]) -> tuple[int, int] | None:
        return None


def verify_all(reg: AnchorRegistry) -> None:
    for aid in ("mail_entry", "mail_claim", "chest_entry", "chest_claim",
                "sign_entry", "sign_claim", "ramen_entry", "ramen_claim"):
        reg.set_prep(aid, (0.1, 0.1, 0.1, 0.1))
        reg.mark_verified(aid, evidence="e.json", stage="stage5")


def make_pipeline(reg: AnchorRegistry, executor: FakeExecutor, detector: Any, tmp_path: Path) -> Pipeline:
    return Pipeline(
        task="mail",
        steps={
            "mail_entry": Step(id="mail_entry", recognition=REC_WAIT, action=ACT_CLICK, anchor="mail_entry", next=["mail_claim"]),
            "mail_claim": Step(id="mail_claim", recognition=REC_OCR, roi=(0.1, 0.6, 0.8, 0.3),
                               ocr_keywords=("领取",), already_done_keywords=("已领取",),
                               action=ACT_CLICK, anchor="mail_claim", next=[]),
        },
        start="mail_entry",
        registry=reg,
        executor=executor,
        detector=detector,
        audit_path=tmp_path / "anchor-audit.log",
    )


def test_pipeline_entry_claim_confirm_order(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    verify_all(reg)
    executor = FakeExecutor()
    pipe = make_pipeline(reg, executor, KeywordDetector(["领取"]), tmp_path)
    status, _reason = pipe.run(content_rect=(0, 0, 1280, 520))
    assert status == "done"
    assert executor.clicks == [(192, 78), (192, 78)], "入口+领取各点击一次（ROI 中心）"
    assert pipe.clicks == 2


def test_pipeline_already_done_no_claim_click(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    verify_all(reg)
    executor = FakeExecutor()
    pipe = make_pipeline(reg, executor, KeywordDetector(["已领取"]), tmp_path)
    status, _reason = pipe.run(content_rect=(0, 0, 1280, 520))
    assert status == "already_done"
    assert executor.clicks == [(192, 78)], "入口点击一次；已领取不再点领取"
    assert pipe.clicks == 1


def test_pipeline_unverified_anchor_zero_clicks(tmp_path: Path) -> None:
    reg = AnchorRegistry()  # 全部未验证
    executor = FakeExecutor()
    pipe = make_pipeline(reg, executor, KeywordDetector(["领取"]), tmp_path)
    status, reason = pipe.run(content_rect=(0, 0, 1280, 520))
    assert status == "blocked"
    assert "anchor_unverified" in (reason or "")
    assert executor.clicks == [], "未验证锚点零点击"
    audit = (tmp_path / "anchor-audit.log").read_text(encoding="utf-8")
    assert "anchor_unverified" in audit


def test_pipeline_ocr_timeout_fails(tmp_path: Path) -> None:
    reg = AnchorRegistry()
    verify_all(reg)
    executor = FakeExecutor()
    pipe = make_pipeline(reg, executor, NullDetector(), tmp_path)  # OCR 恒不命中
    status, reason = pipe.run(content_rect=(0, 0, 1280, 520))
    assert status == "failed"
    assert "识别超时" in (reason or "")

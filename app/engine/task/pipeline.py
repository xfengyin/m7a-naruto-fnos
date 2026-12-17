"""三任务步骤流水线（L1 批2 重构：照 narutomobile 流程思想，只借思想不抄代码）。

narutomobile（MaaFw）流程思想归纳：
  任务 = 有向步骤图（pipeline）；每步 = 等待画面状态 → 识别（OCR/模板 + ROI + 阈值）
  → 动作（点击目标/停止/跳转）→ 判定结果 → 按有序 next 备选推进；入口→领取→确认终态
  （done/already_done）用识别结果判定，不靠 DOM；识别失败沿 next 走备选或重试，不盲目连点。

本模块把该思想落到 START 云游戏 CDP 帧上：
  Step(recognition, roi, action, next, ...) → StepRunner 依序执行；
  点击一律走 click_anchor（锚点 verified 零点击红线 + 0600 审计）；
  OCR/模板识别经 Detector 注入（真机 rapidocr-onnxruntime，CI 用假实现）。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from engine.task.anchors import AnchorRegistry, UnverifiedAnchor, click_anchor

REC_OCR = "OCR"            # ROI 内 OCR 文本判定
REC_TEMPLATE = "TEMPLATE"  # 模板匹配（真机资产；骨架预留）
REC_WAIT = "WAIT"          # 等待画面状态（帧就绪/延时）

ACT_CLICK = "click"        # 点击锚点（经 click_anchor，红线）
ACT_STOP = "stop"          # 任务完成终态（done）
ACT_ALREADY_DONE = "already_done"  # 已领取终态


class Detector(Protocol):
    """帧内识别器：OCR/模板在 content_rect 换算后的 ROI 内判定。"""

    def ocr_texts(self, rect: tuple[int, int, int, int]) -> list[str]: ...

    def match_template(self, template: str, rect: tuple[int, int, int, int]) -> tuple[int, int] | None: ...


@dataclass
class StepResult:
    step_id: str
    status: str = "pending"  # pending/running/done/blocked/timeout
    reason: str | None = None
    clicked: bool = False
    started_at: str | None = None
    finished_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "status": self.status,
            "reason": self.reason,
            "clicked": self.clicked,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass
class Step:
    """流水线步骤：识别 → 动作 → 有序 next 备选。"""

    id: str
    recognition: str = REC_WAIT
    roi: tuple[float, float, float, float] | None = None  # 归一化 0-1（相对 content_rect）
    ocr_keywords: tuple[str, ...] = ()
    already_done_keywords: tuple[str, ...] = ()  # 命中即已领取（不点击）
    template: str | None = None
    threshold: float = 0.8
    action: str = ACT_CLICK
    anchor: str | None = None      # action=click 时点击的锚点 id
    next: list[str] = field(default_factory=list)  # 有序备选：先判定本步，再按 next 推进
    timeout_seconds: int = 20
    already_done: bool = False     # 命中即记 already_done 终态


class StepTimeout(RuntimeError):
    pass


class Pipeline:
    """任务步骤流水线：按有序 next 推进；点击经 click_anchor（未验证锚点 0 点击）。"""

    def __init__(
        self,
        *,
        task: str,
        steps: dict[str, Step],
        start: str,
        registry: AnchorRegistry,
        executor: Any,
        detector: Detector,
        audit_path: Any,
        now: Callable[[], Any] = lambda: __import__("datetime").datetime.now().astimezone(),
    ) -> None:
        self.task = task
        self.steps = steps
        self.start = start
        self.registry = registry
        self.executor = executor
        self.detector = detector
        self.audit_path = audit_path
        self.now = now
        self.clicks = 0
        self.results: list[StepResult] = []

    def run(self, *, content_rect: tuple[int, int, int, int]) -> tuple[str, str | None]:
        """执行流水线；返回 (终态, reason)。终态：done / already_done / blocked / failed。"""
        current = self.start
        visited: set[str] = set()
        while current:
            if current in visited:
                return "failed", f"pipeline_loop: {current}"
            visited.add(current)
            step = self.steps.get(current)
            if step is None:
                return "failed", f"missing_step: {current}"
            status, reason = self._run_step(step, content_rect)
            if status == "done":
                return "done", None
            if status == "already_done":
                return "already_done", None
            if status == "blocked":
                return "blocked", reason
            if status == "failed":
                return "failed", reason
            # pending（本步未命中/点击后待推进）→ 走有序 next 备选
            if not step.next:
                clicked = bool(self.results and self.results[-1].clicked)
                return ("done", None) if clicked else ("failed", f"no_next: {current}")
            current = step.next[0]
        return "failed", "empty_pipeline"

    def _run_step(self, step: Step, content_rect: tuple[int, int, int, int]) -> tuple[str, str | None]:
        record = StepResult(step_id=step.id, status="running", started_at=self.now().isoformat(timespec="seconds"))
        self.results.append(record)
        try:
            # already_done 关键词先判（已领取不得误点）
            if step.already_done_keywords and self._keywords_hit(step.already_done_keywords, step, content_rect):
                record.status = "already_done"
                record.finished_at = self.now().isoformat(timespec="seconds")
                return "already_done", None
            matched = self._recognize(step, content_rect)
            outcome = self._act(step, matched, content_rect)
            record.clicked = outcome.get("clicked", False)
            record.status = outcome["status"]
            record.reason = outcome.get("reason")
            record.finished_at = self.now().isoformat(timespec="seconds")
            return outcome["status"], outcome.get("reason")
        except UnverifiedAnchor as exc:
            record.status = "blocked"
            record.reason = f"anchor_unverified: {exc}"
            record.finished_at = self.now().isoformat(timespec="seconds")
            return "blocked", record.reason
        except StepTimeout as exc:
            record.status = "timeout"
            record.reason = str(exc)
            record.finished_at = self.now().isoformat(timespec="seconds")
            return "failed", record.reason

    def _act(self, step: Step, matched: bool, content_rect: tuple[int, int, int, int]) -> dict[str, Any]:
        """识别后动作：WAIT 识别步直接执行动作；OCR/模板需 matched 才动作；点击后沿 next 推进。"""
        if step.action == ACT_STOP or step.action == ACT_ALREADY_DONE or step.already_done:
            return {"status": "done"}
        if step.action == ACT_CLICK:
            if step.recognition != REC_WAIT and not matched:
                return {"status": "pending"}
            if step.anchor is None:
                raise RuntimeError(f"{step.id} click 步缺 anchor")
            click_anchor(
                self.registry, step.anchor, self.executor,
                content_rect=content_rect, audit_path=self.audit_path,
            )
            self.clicks += 1
            return {"status": "pending", "clicked": True}  # 点击后沿 next 推进
        if step.recognition != REC_WAIT and not matched:
            return {"status": "pending"}
        raise RuntimeError(f"{step.id} 未知动作 {step.action}")

    def _keywords_hit(self, keywords: tuple[str, ...], step: Step, content_rect: tuple[int, int, int, int]) -> bool:
        ox, oy, ow, oh = content_rect
        rect = content_rect
        if step.roi is not None:
            u, v, w, h = step.roi
            rect = (int(ox + u * ow), int(oy + v * oh), int(w * ow), int(h * oh))
        return any(kw in "".join(self.detector.ocr_texts(rect)) for kw in keywords)

    def _recognize(self, step: Step, content_rect: tuple[int, int, int, int]) -> bool:
        ox, oy, ow, oh = content_rect
        rect = content_rect
        if step.roi is not None:
            u, v, w, h = step.roi
            rect = (int(ox + u * ow), int(oy + v * oh), int(w * ow), int(h * oh))
        deadline = time.monotonic() + step.timeout_seconds
        while time.monotonic() < deadline:
            if step.recognition == REC_OCR:
                texts = self.detector.ocr_texts(rect)
                if any(kw in "".join(texts) for kw in step.ocr_keywords):
                    return True
            elif step.recognition == REC_TEMPLATE:
                if step.template and self.detector.match_template(step.template, rect) is not None:
                    return True
            else:
                return True
            time.sleep(0.5)
        raise StepTimeout(f"{step.id} 识别超时（{step.recognition}）")

"""三任务流水线定义（邮箱→活跃宝箱→月签到/一乐拉面）。

照 narutomobile 流程思想：入口（entry）→ 领取（claim）→ 确认终态（done/already_done），
每步 = 识别（WAIT/OCR/模板+ROI）→ 动作（点击锚点/停止/已领取）→ 有序 next。

OCR 关键词为真机校准占位（rapidocr 识别火影 UI 文本后定稿）；点击一律经 click_anchor
（未验证锚点 0 点击 + 审计红线）。8 锚点契约沿用。
"""

from __future__ import annotations

from engine.task.pipeline import (
    ACT_ALREADY_DONE,
    ACT_CLICK,
    ACT_STOP,
    REC_OCR,
    REC_WAIT,
    Pipeline,
    Step,
)

# 领取判定关键词（占位，真机 OCR 校准后定稿）：出现即命中可领取/已领取。
CLAIM_KEYWORDS = ("领取", "一键领取", "领取全部")
DONE_KEYWORDS = ("已领取", "领取成功", "已签到", "已完成")


def build_pipeline(
    task: str,
    *,
    registry: Any,
    executor: Any,
    detector: Any,
    audit_path: Any,
) -> Pipeline:
    if task == "mail":
        steps = _task_steps(
            task="mail",
            entry="mail_entry",
            claim="mail_claim",
            claim_roi=(0.10, 0.60, 0.80, 0.30),
        )
    elif task == "chest":
        steps = _task_steps(
            task="chest",
            entry="chest_entry",
            claim="chest_claim",
            claim_roi=(0.10, 0.60, 0.80, 0.30),
        )
    elif task == "sign":
        # 月签到/一乐拉面：两个入口+两个领取（沿用 8 锚点契约）
        steps = {
            "sign_entry": Step(id="sign_entry", recognition=REC_WAIT, action=ACT_CLICK, anchor="sign_entry",
                               next=["sign_claim"]),
            "sign_claim": Step(id="sign_claim", recognition=REC_OCR, roi=(0.10, 0.60, 0.80, 0.30),
                               ocr_keywords=CLAIM_KEYWORDS, already_done_keywords=DONE_KEYWORDS,
                               action=ACT_CLICK, anchor="sign_claim", next=["ramen_entry"]),
            "ramen_entry": Step(id="ramen_entry", recognition=REC_WAIT, action=ACT_CLICK, anchor="ramen_entry",
                                next=["ramen_claim"]),
            "ramen_claim": Step(id="ramen_claim", recognition=REC_OCR, roi=(0.10, 0.60, 0.80, 0.30),
                                ocr_keywords=CLAIM_KEYWORDS, already_done_keywords=DONE_KEYWORDS,
                                action=ACT_CLICK, anchor="ramen_claim", next=[]),
        }
        return Pipeline(task=task, steps=steps, start="sign_entry", registry=registry,
                        executor=executor, detector=detector, audit_path=audit_path)
    else:
        raise ValueError(f"未知任务：{task}")
    return Pipeline(task=task, steps=steps, start=f"{task}_entry", registry=registry,
                    executor=executor, detector=detector, audit_path=audit_path)


def _task_steps(*, task: str, entry: str, claim: str, claim_roi: tuple[float, float, float, float]) -> dict[str, Step]:
    # 入口（点击进任务页）→ 领取（先判已领取不点，否则命中可领取再点）
    return {
        f"{task}_entry": Step(id=f"{task}_entry", recognition=REC_WAIT, action=ACT_CLICK, anchor=entry,
                              next=[f"{task}_claim"]),
        f"{task}_claim": Step(id=f"{task}_claim", recognition=REC_OCR, roi=claim_roi,
                              ocr_keywords=CLAIM_KEYWORDS, already_done_keywords=DONE_KEYWORDS,
                              action=ACT_CLICK, anchor=claim, next=[]),
    }

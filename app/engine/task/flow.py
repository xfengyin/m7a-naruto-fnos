"""三任务固定顺序执行骨架（L1 批 2）：邮箱→活跃宝箱→月签到/一乐拉面。

约束（沿用旧方案定稿）：
- 固定顺序，纯领取；不做战斗/PVP/商店/交易/充值/兑换码/多账号/自动登录；
- 单任务 ≤10 分钟、整轮 ≤30 分钟；超时立即结束本轮（失败，不跳步不重试）；
- 错过计划不补跑：由面板 scheduler 的 fire-once 语义保证（本模块不自行补跑）；
- 锚点零点击红线：任何未 verified 锚点经 click_anchor 必拒（0 点击 + 审计），
  任一层 blocked 立即结束本轮；
- `already_done` 判定由注入的探测函数给出（真机 OCR 阶段落地；骨架默认不跳过）。
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from engine.task.anchors import TASK_ANCHORS, UnverifiedAnchor, click_anchor
from engine.task.pipeline import Pipeline

TASK_ORDER = ("mail", "chest", "sign")
TASK_TITLES = {"mail": "邮箱", "chest": "活跃宝箱", "sign": "月签到/一乐拉面"}

PER_TASK_SECONDS = 600
ROUND_SECONDS = 1800

STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_ALREADY_DONE = "already_done"
STATE_FAILED = "failed"
STATE_BLOCKED = "blocked"

ROUND_SUCCEEDED = "succeeded"
ROUND_FAILED = "failed"
ROUND_BLOCKED = "blocked"


def _dedupe_reason(exc: Exception, prefix: str) -> str:
    """reason 去重：pipeline 已带 `anchor_unverified:` 前缀时不再重复包（0.1.15 日志整洁）。"""
    text = str(exc)
    if text.startswith(prefix + ":"):
        return text
    return f"{prefix}: {text}"


class TaskTimeout(RuntimeError):
    pass


class _AlreadyDoneFlow(RuntimeError):
    """流水线判定该任务已领取（不点击，直接记 already_done）。"""


class RoundTimeout(RuntimeError):
    pass


class ClickExecutor:
    """引擎执行器契约：帧就绪检查 + 画面坐标点击（真机实现接 StartCloudController/CDP）。"""

    def ready(self) -> bool:
        """游戏画面是否就绪（video/canvas 可识别）。"""
        raise NotImplementedError

    def click(self, x: int, y: int) -> None:
        raise NotImplementedError

    def content_rect(self) -> tuple[int, int, int, int]:
        raise NotImplementedError


AlreadyDoneProbe = Callable[[str], bool]


@dataclass
class TaskRecord:
    task: str
    status: str = STATE_PENDING
    reason: str | None = None
    started_at: str | None = None
    finished_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "status": self.status,
            "reason": self.reason,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class RoundFlow:
    """一轮三任务；`registry` 未验证锚点时预期结果就是 blocked + 0 点击。"""

    def __init__(
        self,
        *,
        executor: ClickExecutor,
        registry: Any,
        audit_path: Path,
        state_path: Path,
        already_done: AlreadyDoneProbe | None = None,
        per_task_seconds: int = PER_TASK_SECONDS,
        round_seconds: int = ROUND_SECONDS,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        task_pipelines: Callable[[str], Pipeline] | None = None,
    ) -> None:
        self.executor = executor
        self.task_pipelines = task_pipelines
        self.registry = registry
        self.audit_path = audit_path
        self.state_path = state_path
        self.already_done = already_done or (lambda task: False)
        self.per_task_seconds = per_task_seconds
        self.round_seconds = round_seconds
        self.now = now
        self.clicks = 0

    def run_round(self, today: str, tasks: tuple[str, ...] | None = None) -> dict[str, Any]:
        started_at = self.now().isoformat(timespec="seconds")
        started = time.monotonic()
        records: dict[str, TaskRecord] = {}
        round_state = ROUND_SUCCEEDED
        selected = tasks if tasks is not None else TASK_ORDER
        for task in selected:
            if time.monotonic() - started > self.round_seconds:
                records[task] = self._record(task, STATE_PENDING, "round_timeout")
                round_state = ROUND_FAILED
                break
            record = TaskRecord(task=task, status=STATE_RUNNING, started_at=self.now().isoformat(timespec="seconds"))
            records[task] = record
            if self.already_done(task):
                record.status = STATE_ALREADY_DONE
                record.finished_at = self.now().isoformat(timespec="seconds")
                continue
            try:
                if self.task_pipelines is not None and task in TASK_ORDER:
                    self._run_task(task, started)
                    record.status = STATE_DONE
                    record.finished_at = self.now().isoformat(timespec="seconds")
                    continue
            except _AlreadyDoneFlow:
                record.status = STATE_ALREADY_DONE
                record.finished_at = self.now().isoformat(timespec="seconds")
                continue
            except UnverifiedAnchor as exc:
                record.status = STATE_BLOCKED
                record.reason = _dedupe_reason(exc, "anchor_unverified")
                round_state = ROUND_BLOCKED
                break
            except TaskTimeout as exc:
                record.status = STATE_FAILED
                record.reason = f"task_timeout: {exc}"
                round_state = ROUND_FAILED
                break
            try:
                self._run_task(task, started)
                record.status = STATE_DONE
            except UnverifiedAnchor as exc:
                record.status = STATE_BLOCKED
                record.reason = _dedupe_reason(exc, "anchor_unverified")
                round_state = ROUND_BLOCKED
                break
            except TaskTimeout as exc:
                record.status = STATE_FAILED
                record.reason = f"task_timeout: {exc}"
                round_state = ROUND_FAILED
                break
            except Exception as exc:  # noqa: BLE001 - 失败即停，如实记原因
                record.status = STATE_FAILED
                record.reason = f"{type(exc).__name__}: {exc}"
                round_state = ROUND_FAILED
                break
            record.finished_at = self.now().isoformat(timespec="seconds")

        result = {
            "date": today,
            "round": round_state,
            "started_at": started_at,
            "finished_at": self.now().isoformat(timespec="seconds"),
            "clicks": self.clicks,
            "tasks": [records[t].as_dict() for t in TASK_ORDER if t in records],
        }
        self._persist(today, result)
        return result

    def _run_task(self, task: str, round_started: float) -> None:
        task_started = time.monotonic()
        if not self.executor.ready():
            raise UnverifiedAnchor("游戏画面未就绪，禁止点击")
        content_rect = self.executor.content_rect()
        if self.task_pipelines is not None:
            # 流水线模式（生产 runner）：入口→领取→确认，步骤判定沿有序 next 推进
            pipeline = self.task_pipelines(task)
            status, reason = pipeline.run(content_rect=content_rect)
            self.clicks += pipeline.clicks
            if status == "blocked":
                raise UnverifiedAnchor(reason or f"{task} 流水线被阻塞")
            if status == "failed":
                raise TaskTimeout(f"{task} 流水线失败：{reason or '识别未命中'}")
            if status == "already_done":
                raise _AlreadyDoneFlow()
            return
        for anchor_id in TASK_ANCHORS[task]:
            if time.monotonic() - round_started > self.round_seconds:
                raise RoundTimeout("整轮超时")
            if time.monotonic() - task_started > self.per_task_seconds:
                raise TaskTimeout(f"{task} 超过 {self.per_task_seconds} 秒")
            click_anchor(
                self.registry,
                anchor_id,
                self.executor,
                content_rect=content_rect,
                audit_path=self.audit_path,
            )
            self.clicks += 1

    @staticmethod
    def _record(task: str, status: str, reason: str | None) -> TaskRecord:
        return TaskRecord(task=task, status=status, reason=reason)

    def _persist(self, today: str, result: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.state_path)

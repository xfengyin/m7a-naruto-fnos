"""排队等待状态机（阶段 1 从 start_cloud.py::_wait_ready 循环体抽取；纯模块）。

约束（技术方案 §2.5 / 抽取清单 #5）：
- 无时钟、无 driver、无文件、无日志：now / remaining_s / 采样器由调用方注入，本模块只产出判定与事件。
- 调用方每次 `_wait_ready` 新建一个 QueueTracker（采样状态归零是基线行为）。
- `while` 与超时出口留在 `_wait_ready` 内；本模块只承载循环体内的采样 / 停滞 / 进度三态事件。
- 采样节流（STALL_INTERVAL_S）是 tracker 内部状态；进度节拍固定 30s（基线字面量）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

STALL_INTERVAL_S = 30        # 单一来源（原 StartCloudController.STALL_INTERVAL）
STALL_SAMPLES = 10           # 单一来源（原 StartCloudController.STALL_SAMPLES）
PROGRESS_INTERVAL_S = 30     # 进度日志节拍（基线 _wait_ready 的字面量 30，不随 interval_s 变）


class Decision(str, Enum):
    WAIT = "wait"
    READY = "ready"
    STALLED = "stalled"
    TIMEOUT = "timeout"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class LogStalled:
    """停滞日志事件：kind ∈ {'unchanged', 'lost'}；position 仅 unchanged 有值。"""
    kind: str
    count: int
    position: int | None = None


@dataclass(frozen=True)
class LogProgress:
    """进度日志事件：position 为 int / None；has_queue=False 表示无 queue（不出日志仍发 Notify）。"""
    position: int | None
    waited: int
    has_queue: bool = True


@dataclass(frozen=True)
class Notify:
    """进度回调事件（对应 _wait_ready 的 self._notify_progress()）。"""


Event = LogStalled | LogProgress | Notify


@dataclass
class TickResult:
    decision: Decision
    queue_waited_s: int
    queue_position: int | None
    queue: dict[str, Any] | None
    sampled: bool
    stalled: bool
    events: list[Event] = field(default_factory=list)


class QueueTracker:
    """位次采样节流 + 停滞判定 + 进度节拍；纯状态机，不碰时钟/日志。"""

    def __init__(self, started: float, interval_s: float = STALL_INTERVAL_S,
                 samples: int = STALL_SAMPLES) -> None:
        self._started = started
        self._interval_s = interval_s
        self._samples = samples
        self._last_report = 0.0
        self._last_position: int | None = None
        self._seen_valid_position = False
        self._stall_count = 0
        self._lost_count = 0
        self._last_sample: float | None = None
        self._queue: dict[str, Any] | None = None

    def tick(self, now: float, remaining_s: float,
             sample: Callable[[], dict[str, Any] | None] | None = None) -> TickResult:
        waited = int(now - self._started)
        events: list[Event] = []
        sampled = False
        stalled = False
        sampled_queue: dict[str, Any] | None = None
        sampled_pos: int | None = None
        if sample is not None and (self._last_sample is None or now - self._last_sample >= self._interval_s):
            self._last_sample = now
            sampled = True
            q = sample()
            if q is not None:
                self._queue = q
                sampled_queue = q
                pos = q.get('position')
                sampled_pos = pos
                if pos is not None:
                    self._seen_valid_position = True
                    self._lost_count = 0
                    if pos == self._last_position:
                        self._stall_count += 1
                    else:
                        self._stall_count = 0
                    self._last_position = pos
                    if (self._seen_valid_position and pos > 1
                            and self._stall_count >= self._samples):
                        stalled = True
                        events.append(LogStalled(kind='unchanged', count=self._stall_count, position=pos))
                else:
                    if self._seen_valid_position:
                        self._lost_count += 1
                        if self._lost_count >= self._samples:
                            stalled = True
                            events.append(LogStalled(kind='lost', count=self._lost_count))
                    else:
                        self._lost_count = 0
        if stalled:
            events.append(Notify())
            return TickResult(Decision.STALLED, waited, sampled_pos, sampled_queue, sampled, True, events)
        if now - self._last_report >= PROGRESS_INTERVAL_S:
            pos = (self._queue or {}).get("position")
            events.append(LogProgress(pos, waited, bool(self._queue)))
            self._last_report = now
            events.append(Notify())
        if remaining_s <= 0:
            events.append(Notify())
            return TickResult(Decision.TIMEOUT, waited, sampled_pos, sampled_queue, sampled, False, events)
        return TickResult(Decision.WAIT, waited, sampled_pos, sampled_queue, sampled, False, events)

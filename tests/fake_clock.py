"""假时钟（阶段 0 · 切片 0.4 公共夹具；测试计划 §3.2、技术方案 §4.1）。

只打桩、不改 app/：
- time.time / time.monotonic / time.sleep / time.strftime / time.localtime 钉在基准时刻上，
  sleep 只推进虚拟时间（不真睡）；
- 已加载的 app/ 模块里 ``date`` / ``datetime`` / ``_date`` 等别名换成冻结子类——
  ``date.today()`` / ``datetime.now()`` 在 C 层读系统时间，单靠打桩 time.* 拦不住。
  模块晚加载（例如 runner.main() 之前）可再调 ``clock.freeze_dates()`` 重扫。
复原交给 monkeypatch；本模块不含任何业务断言。
"""
from __future__ import annotations

import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parents[1] / "app"
TZ = timezone(timedelta(hours=8))
# datetime.strftime 内部会带着 struct_time 回调 time.strftime；这类调用转给真实实现（字段已含冻结时刻）。
_REAL_STRFTIME = time.strftime
# 基准时刻：run id（date.today()+strftime）可钉为 20261228-090000。
EPOCH = datetime(2026, 12, 28, 9, 0, 0, tzinfo=TZ)
DATE_ALIASES = ("date", "datetime", "_date", "_datetime", "dt", "_dt")


class Clock:
    """虚拟时钟：now() 既是 time.time() 也是 time.monotonic()，只有 sleep() 推进它。"""

    def __init__(self, monkeypatch: Any, epoch: datetime) -> None:
        self._mp = monkeypatch
        self.t = float(epoch.timestamp())
        self.tz = epoch.tzinfo
        self.sleeps: list[float] = []
        clock = self

        class FrozenDate(date):
            @classmethod
            def today(cls) -> "FrozenDate":
                now = datetime.fromtimestamp(clock.t, clock.tz)
                return cls(now.year, now.month, now.day)

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> "FrozenDatetime":
                return cls.fromtimestamp(clock.t, tz if tz is not None else clock.tz)

            @classmethod
            def today(cls) -> "FrozenDatetime":
                return cls.fromtimestamp(clock.t, clock.tz)

            @classmethod
            def utcnow(cls) -> "FrozenDatetime":
                return cls.fromtimestamp(clock.t, timezone.utc).replace(tzinfo=None)

        self.frozen_date = FrozenDate
        self.frozen_datetime = FrozenDatetime
        monkeypatch.setattr(time, "time", self.time)
        monkeypatch.setattr(time, "monotonic", self.monotonic)
        monkeypatch.setattr(time, "sleep", self.sleep)
        monkeypatch.setattr(time, "strftime", self.strftime)
        monkeypatch.setattr(time, "localtime", self.localtime)
        self.freeze_dates()

    # ---- time.* 替身 ----
    def time(self) -> float:
        return self.t

    def now(self) -> float:
        """当前虚拟时刻（= time.time() = time.monotonic()），供剧本按时间分支。"""
        return self.t

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds

    def _moment(self, t: Any) -> datetime:
        return datetime.fromtimestamp(self.t if t is None else t, self.tz)

    def strftime(self, fmt: str, t: Any = None) -> str:
        if isinstance(t, time.struct_time):
            return _REAL_STRFTIME(fmt, t)
        return self._moment(t).strftime(fmt)

    def localtime(self, t: Any = None) -> "time.struct_time":
        return self._moment(t).timetuple()

    # ---- date / datetime 冻结 ----
    def freeze_dates(self) -> int:
        """把已加载 app/ 模块里的 date/datetime 别名换成冻结子类，返回替换个数。"""
        swapped = 0
        for mod in list(sys.modules.values()):
            file = getattr(mod, "__file__", None)
            if not isinstance(file, str):
                continue
            try:
                if not Path(file).resolve().is_relative_to(APP_DIR):
                    continue
            except OSError:
                continue
            for alias in DATE_ALIASES:
                current = getattr(mod, alias, None)
                if current is date:
                    self._mp.setattr(mod, alias, self.frozen_date)
                    swapped += 1
                elif current is datetime:
                    self._mp.setattr(mod, alias, self.frozen_datetime)
                    swapped += 1
        return swapped


def install(monkeypatch: Any, *, epoch: datetime = EPOCH) -> Clock:
    """安装假时钟；基准时刻默认 2026-12-28 09:00:00 +08:00。"""
    return Clock(monkeypatch, epoch)

"""0.1.29：排队采样节流 + 回页三级兜底 + 计数分离。

真机缺陷（0.1.28 轮，2026-12-25 21:09–21:10）：
- ① 采样间隔错：21:09:55 切到游戏窗口，21:10:09（仅 14 秒）就打印
  「排队位次停滞：第 9 位，连续 10 次采样未变」并触发重排——设计是「每 30s 采样、
  连续 10 次 ≈ 5 分钟」，但 0.1.28 把计数累加放在每秒主循环里（last_report 只管日志）。
- ② 重排失败即判死：日志「重排失败：无法回到 START 详情页」→ 立刻
  reason=queue_requeue_failed 收场整轮。根因：`_back_to_detail_page` 以
  `_on_game_page()` 为导航前提（排队页不是 /game/ 页 → 恒不成立 → 根本不导航），
  且 URL 严格相等 → 30 秒后必然失败。

架构师裁定（0.1.29）：
- 采样必须真正按 STALL_INTERVAL=30 节流；判定时长由单一来源导出（=300s）；
  首次采样立即取一次；「位次消失」与「位次不变」同一套节流。
- 回页三级：级1 无条件导航 + pathname 含 gamedetail/700724；级2 new_window('tab')
  并把新句柄记为本轮详情句柄；级3 不回页、就地找按钮且命中自检通过才重排。
- 三级全败不立刻判死，按剩余预算等到上限仍无画面才以 queue_requeue_failed 收场。
- 计数分离：「点启动游戏总次数 ≤2」= queue_requeues + 就地重排；
  queue_requeue_failures（回页失败）独立计数上限 2，**不消耗点启动配额**。
- 关弹层：仅当 _dialog_open() 为真时才幂等 close_login_dialog()。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController
from engine.task import runner as runner_mod


# ---------------------------------------------------------------- 采样节流

def test_stall_constants_single_source() -> None:
    """A3：判定时长由单一来源导出，不得两处各写一份。"""
    assert StartCloudController.STALL_INTERVAL == 30
    assert StartCloudController.STALL_SAMPLES == 10
    assert StartCloudController.STALL_SECONDS == (
        StartCloudController.STALL_INTERVAL * StartCloudController.STALL_SAMPLES)
    assert StartCloudController.STALL_SECONDS == 300


class _QueueCtl(StartCloudController):
    """可控排队状态的控制器替身（用假时钟驱动）。"""

    def __init__(self, tmp_path: Path, positions, *, clock):
        super().__init__(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                         log=lambda m: None, browser="/usr/bin/chromium")
        self._positions = list(positions)
        self._clock = clock
        self.samples = 0

    def _safe_page(self, failure, *, oauth=False):
        return True

    def _canvas_ready(self):
        return False

    def _queue_state(self):
        self.samples += 1
        pos = self._positions.pop(0) if self._positions else None
        return {'position': pos}


def _fake_clock(monkeypatch, start=1000.0):
    """假时钟：time.monotonic 与 time.sleep 同步推进。"""
    state = {'t': start}

    def monotonic():
        return state['t']

    def sleep(seconds):
        state['t'] += seconds

    monkeypatch.setattr('time.monotonic', monotonic)
    monkeypatch.setattr('time.sleep', sleep)
    return state


def test_no_stall_within_14_seconds(tmp_path: Path, monkeypatch) -> None:
    """① 真机回归：14 秒内绝不能判停滞。"""
    clock = _fake_clock(monkeypatch)
    ctl = _QueueCtl(tmp_path, [9] * 100, clock=clock)
    state, queue = ctl._wait_ready(14)
    assert state == 'timeout', f"14 秒内不得判停滞，实际 {state}"
    assert ctl.queue_stalled is False


def test_stall_only_after_300_seconds(tmp_path: Path, monkeypatch) -> None:
    """满 STALL_SECONDS=300s 才判停滞。"""
    clock = _fake_clock(monkeypatch)
    ctl = _QueueCtl(tmp_path, [9] * 100, clock=clock)
    state, queue = ctl._wait_ready(ctl.STALL_SECONDS + 1)
    assert state == 'stalled', f"300s 后应判停滞，实际 {state}"
    assert ctl.queue_stalled is True


def test_first_sample_is_immediate(tmp_path: Path, monkeypatch) -> None:
    """首次采样立即取一次（不白等一轮）。"""
    clock = _fake_clock(monkeypatch)
    ctl = _QueueCtl(tmp_path, [5] * 100, clock=clock)
    ctl._wait_ready(1)
    assert ctl.samples >= 1, "首次循环就必须采样"
    assert ctl.queue_position == 5


def test_sampling_is_throttled(tmp_path: Path, monkeypatch) -> None:
    """采样受 30s 节流：60 秒内最多 2 次有效采样。"""
    clock = _fake_clock(monkeypatch)
    ctl = _QueueCtl(tmp_path, [4] * 100, clock=clock)
    ctl._wait_ready(60)
    assert ctl.samples <= 3, f"60 秒内有效采样应 ≤3 次，实际 {ctl.samples}"


def test_lost_position_uses_same_throttle(tmp_path: Path, monkeypatch) -> None:
    """②「位次消失」与「位次不变」同一套节流：14 秒内不得判停滞。"""
    clock = _fake_clock(monkeypatch)
    ctl = _QueueCtl(tmp_path, [3] + [None] * 100, clock=clock)
    state, queue = ctl._wait_ready(14)
    assert state == 'timeout'
    assert ctl.queue_stalled is False


def test_lost_position_stalls_after_full_window(tmp_path: Path, monkeypatch) -> None:
    """曾取到过位次、随后持续取不到，满 300s 才判停滞。"""
    clock = _fake_clock(monkeypatch)
    ctl = _QueueCtl(tmp_path, [3] + [None] * 100, clock=clock)
    state, queue = ctl._wait_ready(ctl.STALL_SECONDS + 40)
    assert state == 'stalled', f"满窗口后应判停滞，实际 {state}"
    assert ctl.queue_stalled is True


# ---------------------------------------------------------------- 回页三级

class _FakeDriver:
    """回页三级兜底用的 driver 替身（按窗口句柄分别记 URL）。"""

    class _Switch:
        def __init__(self, outer):
            self.outer = outer

        def window(self, h):
            self.outer.switched.append(('window', h))
            if h not in self.outer.valid_handles:
                raise ValueError('bad handle')
            self.outer.current_window_handle = h

        def new_window(self, kind):
            self.outer.new_window_called = kind
            self.outer.new_handle = 'h-new'
            self.outer.valid_handles.append(self.outer.new_handle)
            self.outer.current_window_handle = self.outer.new_handle
            return self.outer.new_handle

    def __init__(self, *, get_ok=True, ready='complete',
                 url='https://start.qq.com/webgame/gamedetail/700724?x=1',
                 first_window_url=None, new_tab_ok=True):
        self.get_ok = get_ok
        self.ready = ready
        self.url = url
        # first_window_url：级1 导航后该窗口的 URL（模拟被重定向到非详情页）
        self.first_window_url = first_window_url
        self.new_tab_ok = new_tab_ok
        self.switched = []
        self.get_calls = []
        self.new_window_called = None
        self.new_handle = 'h-new'
        self.valid_handles = ['h-detail']
        self.current_window_handle = 'h-detail'
        self.switch_to = self._Switch(self)
        self._urls = {'h-detail': url}

    def get(self, url):
        self.get_calls.append(url)
        if not self.get_ok:
            raise ValueError('nav failed')
        target = self.first_window_url if (
            self.current_window_handle == 'h-detail' and self.first_window_url) else url
        self._urls[self.current_window_handle] = target

    def execute_script(self, js, *args):
        if js == 'return document.readyState;':
            return self.ready
        return None

    @property
    def current_url(self):
        return self._urls.get(self.current_window_handle, self.url)


def _ctl_with_driver(tmp_path, driver):
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda m: None, browser="/usr/bin/chromium")
    ctl.driver = driver
    return ctl


def test_back_to_detail_level1_navigates_and_matches_pathname(tmp_path: Path) -> None:
    """级1：无条件导航 + pathname 含 gamedetail/700724（允许 query）。"""
    driver = _FakeDriver()
    ctl = _ctl_with_driver(tmp_path, driver)
    ok, reason = ctl._back_to_detail_page('h-detail')
    assert ok is True, reason
    assert driver.get_calls, "必须无条件导航（不依赖 _on_game_page）"


def test_back_to_detail_level1_failure_falls_to_level2(tmp_path: Path) -> None:
    """级1 失败（导航到非详情页）→ 级2 新开标签页打开详情页并成功。"""
    driver = _FakeDriver(first_window_url='https://start.qq.com/home')
    ctl = _ctl_with_driver(tmp_path, driver)
    ok, reason = ctl._back_to_detail_page('h-detail')
    assert ok is True, reason
    assert driver.new_window_called == 'tab', "必须尝试 new_window('tab')"


def test_back_to_detail_level2_records_new_handle(tmp_path: Path) -> None:
    """级2 成功时新句柄记为本轮详情句柄。"""
    driver = _FakeDriver(first_window_url='https://start.qq.com/home')
    ctl = _ctl_with_driver(tmp_path, driver)
    ok, reason = ctl._back_to_detail_page('h-detail')
    assert ok is True, reason
    assert ctl._detail_handle == 'h-new'


def test_back_to_detail_returns_fixed_reason_not_swallowed(tmp_path: Path) -> None:
    """回页异常必须记固定原因枚举，不静默吞。"""
    driver = _FakeDriver(get_ok=False)
    ctl = _ctl_with_driver(tmp_path, driver)
    ok, reason = ctl._back_to_detail_page('h-detail')
    assert ok is False
    assert isinstance(reason, str) and reason.startswith('requeue_back_'), reason


# ---------------------------------------------------------------- 计数分离

def test_requeue_counters_are_separate() -> None:
    """计数口径：点启动 ≤2；回页失败独立 ≤2（不消耗点启动配额）。"""
    ctl = StartCloudController(data_dir=Path('/tmp'), qr_file=Path('/tmp/x.png'),
                               log=lambda m: None, browser="/usr/bin/chromium")
    assert ctl.requeue_limit == 2
    assert ctl.requeue_failure_limit == 2
    assert ctl.queue_requeues == 0
    assert ctl.queue_requeue_failures == 0


def test_surface_run_records_requeue_failures(tmp_path: Path) -> None:
    """E：queue_requeue_failures 落盘且为整数。"""
    runner_mod.surface_run(tmp_path, {
        "round": "running", "clicks": 0, "login_mode": "manual",
        "phase": "queue", "stage": "game_window", "substage": "queue_waiting",
        "queue_position": 9, "queue_waited_s": 300, "queue_requeues": 1,
        "queue_stalled": True, "queue_requeue_failures": 2,
    }, run_id="20260101-000010")
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert rec["queue_requeue_failures"] == 2
    assert isinstance(rec["queue_requeue_failures"], int)
    # 不得含码内容/URL/token
    text = files[0].read_text(encoding="utf-8")
    for banned in ("ptqrshow", "?t=", "tk=", "qrcode", "token"):
        assert banned not in text


def test_next_action_has_requeue_failed() -> None:
    from app.panel import panel as panel_mod  # type: ignore

    assert "queue_requeue_failed" in panel_mod.NEXT_ACTION


# ---------------------------------------------------------------- 关弹层

def test_close_own_login_dialog_only_when_open(tmp_path: Path) -> None:
    """仅当 _dialog_open() 为真时才关弹层（不猜着关东西）。"""
    ctl = _ctl_with_driver(tmp_path, _FakeDriver())
    calls = []
    ctl._dialog_open = lambda: False
    ctl.close_login_dialog = lambda: calls.append(1) or True
    ctl._close_own_login_dialog()
    assert calls == [], "无弹层时不得点关闭控件"

    ctl._dialog_open = lambda: True
    ctl._close_own_login_dialog()
    assert calls == [1], "有弹层时应幂等关闭一次"

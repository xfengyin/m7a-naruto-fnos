"""0.1.30：START 会话失效独立 fail-closed + 方案 A 保队列优先 + 重排触发器改为「确认队列已失效」。

真机缺陷（run 20261226-161700）：
- 16:26:31 位次停滞满 300s 触发重排第 1/2 次 → 16:26:32
  start_session_state.json 写 signed_out → 整轮
  BLOCKED: 进游戏失败 phase=ready reason=login_unconfirmed。
- 根因：`_back_to_detail_page()` 成功后 `_launch_once()` 调 `login_ok()` 判
  signed_out，但 `enter_game` 主循环对 `_launch_once()` 返回 False 一律
  `return False`，没走剩余预算分支；且 signed_out 被折叠进通用的
  login_unconfirmed，面板无法区分「需要重新扫码」和「页面加载中」。

架构师签署的统一口径（2026-12-26）：
- 重排触发器从「位次停滞」改为「确认队列已失效」；queue_stalled 降级为诊断字段。
- 方案 A（保队列优先）：仅当 `_on_game_page()` + `_queue_state()` 非空 +
  `_canvas_ready()` 为假三项同时成立，才判队列仍活 → 不回页、不重排、不点启动、
  queue_requeues 不增、clicks=0，记 substage=queue_session_expired 继续等。
- 方案 B：无正面证据队列仍活且详情页 login_ok() 判 signed_out → 返回独立原因
  start_session_expired（不复用 login_unconfirmed），加进 start_failure 白名单
  与 NEXT_ACTION（task="login"），由 runner 交还第一道门请用户重新扫码，零自动点击。
- 30s 排队节拍只做 _safe_page + _queue_state，**不调 login_ok()、不写
  start_session_state.json**（否则在 /game/ 窗口调 LOGIN_OK_JS 恒返回
  login_unconfirmed 并每 30s 写 status=checking 污染快照）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController
from engine.task import runner as runner_mod
from engine.task.executor import start_failure


class _Ctl(StartCloudController):
    """可控控制器替身。"""

    def __init__(self, tmp_path: Path, *, clock):
        super().__init__(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                         log=lambda m: None, browser="/usr/bin/chromium")
        self._clock = clock

    def _safe_page(self, failure, *, oauth=False):
        return True

    def _canvas_ready(self):
        return False

    def _log(self, msg):
        pass


def _fake_clock(monkeypatch, start=1000.0):
    state = {'t': start}
    monkeypatch.setattr('time.monotonic', lambda: state['t'])
    monkeypatch.setattr('time.sleep', lambda s: state.__setitem__('t', state['t'] + s))
    return state


def test_30s_tick_does_not_touch_session_snapshot(tmp_path: Path, monkeypatch) -> None:
    """排队 30s 节拍不得调 login_ok()、不得写 start_session_state.json。"""
    clock = _fake_clock(monkeypatch)
    ctl = _Ctl(tmp_path, clock=clock)
    session = tmp_path / 'start_session_state.json'
    session.write_text('{"status": "logged_in", "reused": false}', encoding='utf-8')
    before = session.read_text(encoding='utf-8')
    ctl.login_ok = lambda: (_ for _ in ()).throw(AssertionError('排队节拍不得调 login_ok()'))
    ctl._queue_state = lambda: {'position': 7}
    ctl._wait_ready(100)
    assert session.read_text(encoding='utf-8') == before, "不得污染 start_session_state.json"


def test_signed_out_maps_to_independent_reason(tmp_path: Path) -> None:
    """login_ok() 判 False（signed_out）→ 独立原因 start_session_expired，不复用 login_unconfirmed。"""
    ctl = _Ctl(tmp_path, clock={'t': 0.0})
    ctl.login_ok = lambda: False
    ctl.login_state = 'signed_out'
    ctl.last_enter = {'phase': 'ready', 'reason': 'pending', 'ok': False, 'queue': None}
    assert ctl._login_ready_for_action() is False
    assert ctl.last_enter['reason'] == 'start_session_expired'


def test_start_session_expired_in_whitelist_and_next_action() -> None:
    """独立原因须进 start_failure 白名单与 NEXT_ACTION（task=login）。"""
    from app.panel import panel as panel_mod  # type: ignore

    assert 'start_session_expired' in panel_mod.NEXT_ACTION
    assert panel_mod.NEXT_ACTION['start_session_expired']['task'] == 'login'
    assert 'queue_session_expired' in panel_mod.NEXT_ACTION

    class _Ex:
        login_failure = 'start_session_expired'

    assert start_failure(_Ex(), login=True) == ('pre_click', 'start_session_expired')


def test_queue_still_alive_three_conditions(tmp_path: Path) -> None:
    """方案 A 三条件：/game/ 窗口 + 排队文案 + 无画面，三者同时成立才判队列仍活。"""
    ctl = _Ctl(tmp_path, clock={'t': 0.0})
    ctl._on_game_page = lambda: True
    ctl._queue_state = lambda: {'position': 17}
    ctl._canvas_ready = lambda: False
    assert ctl._queue_still_alive() is True

    ctl._canvas_ready = lambda: True
    assert ctl._queue_still_alive() is False
    ctl._canvas_ready = lambda: False
    ctl._queue_state = lambda: None
    assert ctl._queue_still_alive() is False
    ctl._queue_state = lambda: {'position': 17}
    ctl._on_game_page = lambda: False
    assert ctl._queue_still_alive() is False


def test_stall_keeps_queue_without_requeue_or_click(tmp_path: Path, monkeypatch) -> None:
    """A 三条件成立时不判死/不回页/零点击、queue_requeues 不增、substage=queue_session_expired。"""
    _fake_clock(monkeypatch)
    ctl = _Ctl(tmp_path, clock={'t': 0.0})
    ctl.driver = object()
    ctl.last_enter = {'phase': 'pre_click', 'reason': 'pending', 'ok': False, 'queue': None}
    ctl._safe_handles = lambda: {'h1'}
    ctl._login_ready_for_action = lambda: True
    ctl._on_game_page = lambda: False
    ctl._ensure_detail_page = lambda: True
    ctl._poll_enter_button = lambda t: [10, 20, 30, 20]
    ctl._launch_point = lambda rect: (20, 20)
    dispatched = []
    ctl._dispatch_click = lambda x, y: dispatched.append((x, y))
    ctl._switch_to_game_window = lambda h: True
    ctl._dump_window_failure = lambda h: False
    back_calls = []
    ctl._back_to_detail_page = lambda h: (back_calls.append(1) or (True, None))
    ctl._enter_polls = 1
    ctl.requeue_limit = 2
    # 用真实 _wait_ready + 假时钟驱动停滞（STALL_SECONDS=300s 内判停滞）
    ctl._safe_page = lambda *a, **k: True
    ctl._canvas_ready = lambda: False
    ctl._queue_state = lambda: {'position': 17}
    ctl._notify_progress = lambda: None
    # 在首次点启动（进入游戏窗口的正常动作）之后标记，停滞不得再新增点击
    ctl._dispatch_click = lambda x, y: dispatched.append((x, y))
    assert ctl.enter_game(timeout=1, ready_timeout=3600) is False
    assert ctl.queue_stalled is True, "停滞应记为诊断字段"
    assert ctl.queue_session_expired is True, "记保队列状态"
    assert ctl.queue_requeues == 0, "停滞不得消耗点启动配额"
    assert ctl.queue_waited_s >= ctl.STALL_SECONDS
    assert len(dispatched) <= 1, "停滞之后不得再点启动（至多首次进入游戏那一次）"
    assert len(back_calls) <= 1, "仅上限后进入会话预检时才回页一次"


def test_session_expired_when_queue_dead_returns_independent_reason(tmp_path: Path) -> None:
    """队列已失效 + signed_out → start_session_expired，不消耗点启动配额、不计入回页失败。"""
    ctl = _Ctl(tmp_path, clock={'t': 0.0})
    ctl._back_to_detail_page = lambda h: (True, None)
    ctl._login_ready_for_action = lambda: (
        ctl.last_enter.update(reason='start_session_expired') or False)
    ctl.login_state = 'signed_out'
    ctl.last_enter = {'phase': 'pre_click', 'reason': 'pending', 'ok': False, 'queue': None}
    assert ctl._check_session_before_requeue('h-detail') == 'session_expired'
    assert ctl.last_enter['reason'] == 'start_session_expired'
    assert ctl.queue_requeues == 0
    assert ctl.queue_requeue_failures == 0


def test_surface_run_records_queue_session_expired(tmp_path: Path) -> None:
    """queue_session_expired 落盘；保留排队现场字段；不含码内容/URL/token。"""
    runner_mod.surface_run(tmp_path, {
        "round": "blocked", "clicks": 0, "login_mode": "manual",
        "phase": "queue", "stage": "game_window", "substage": "queue_failed",
        "queue_position": 17, "queue_waited_s": 493, "queue_requeues": 0,
        "queue_stalled": True, "queue_requeue_failures": 0,
        "queue_session_expired": True,
        "tasks": [{"task": "game", "status": "blocked",
                   "phase": "ready", "reason": "start_session_expired"}],
    }, run_id="20261226-161700")
    runs = tmp_path / 'logs' / 'runs'
    files = [p for p in runs.glob('*.json') if p.name != 'active.json']
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding='utf-8'))
    assert rec['queue_session_expired'] is True
    assert rec['queue_position'] == 17 and rec['queue_waited_s'] == 493
    assert rec['queue_requeues'] == 0 and rec['clicks'] == 0
    assert rec['login_mode'] == 'manual'
    text = files[0].read_text(encoding='utf-8')
    for banned in ('ptqrshow', '?t=', 'tk=', 'token'):
        assert banned not in text

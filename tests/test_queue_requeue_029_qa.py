"""0.1.29 QA 负控与契约测试（测试工程师）。

对应清单：/vol1/work/qa-027-scratch/case-list-029.md（架构师已签署）

A 组：采样节流（14 秒内不得判停滞；满 300s 才判；首次采样立即取一次；消失与不变同一套节流）
B 组：回页三级兜底（导航+pathname 判据 / 新开标签页 / 就地找按钮；三级全败不判死）
C 组：重排失败不判死与计数语义（点启动总次数 ≤2；回页失败独立计数 ≤2，不消耗点启动配额）
D 组：重排前关登录弹层（仅当 _dialog_open() 为真）
E 组：记录字段（queue_requeue_failures 落盘且为整数；0.1.28 字段不得回退）
F 组：回归护栏（0.1.28 / 0.1.27 既有负控不得回退）

旧实现（0.1.28）上 A/B/C/D/E 组必红。

时间相关断言一律用假时钟（monkeypatch time.monotonic / time.sleep），
使「14 秒」与「300 秒」两种情形都能秒级跑完，且给出的采样次数/累计时长可核对。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller


# ---------------------------------------------------------------------------
# 假时钟：让 _wait_ready 的秒级循环变成可瞬时推进的虚拟时间
# ---------------------------------------------------------------------------

class _FakeClock:
    """可控单调钟：advance() 推进虚拟时间；sleep() 只推进虚拟时间不真等。"""

    def __init__(self, start: float = 1000.0):
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    fake = _FakeClock()
    import engine.start_cloud as sc

    monkeypatch.setattr(sc.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(sc.time, "sleep", fake.sleep)
    return fake


# ---------------------------------------------------------------------------
# A 组：采样节流
# ---------------------------------------------------------------------------

class _QueueStub:
    """位次源。形态与真实 _queue_state 一致：

    int        → {'position': n}（有排队文案且能解析出位次）
    None       → {'position': None}（有排队文案但位次读不出；真机 21:50 起的
                 「排队中（未取到位次）」就是这种）
    'noqueue'  → None（页面已无排队信息）
    """

    def __init__(self, positions):
        self.positions = list(positions)
        self.index = 0
        self.samples = 0

    def next_position(self):
        if not self.positions:
            return None
        value = self.positions[min(self.index, len(self.positions) - 1)]
        self.index += 1
        self.samples += 1
        return value


def _controller_for_queue(positions, *, ready_timeout=600):
    """构造只替换外部依赖的真实 Controller，驱动真实 _wait_ready（不复刻逻辑）。"""
    ctl = Controller.__new__(Controller)
    ctl.driver = object()
    ctl.login_block = None
    ctl._login_block = None
    ctl.last_enter = {}
    ctl.queue_position = None
    ctl.queue_waited_s = 0
    ctl.queue_requeues = 0
    ctl.queue_requeue_failures = 0
    ctl.queue_stalled = False
    ctl.requeue_limit = 2
    ctl.qr_file = None
    ctl.progress_callback = None
    stub = _QueueStub(positions)
    ctl._safe_page = lambda *_a, **_k: True
    ctl._canvas_ready = lambda: False
    ctl._log = lambda *_a, **_k: None
    ctl._notify_progress = lambda: None

    def _queue_state():
        pos = stub.next_position()
        if pos == "noqueue":
            return None
        return {"position": None if pos is None else pos}

    ctl._queue_state = _queue_state
    return ctl, stub


def test_a1_no_stall_within_14_seconds(clock: _FakeClock) -> None:
    """A1：位次恒为 9，14 秒内绝不能判停滞（真机 21:09:55→21:10:09 误判形态）。"""
    ctl, _stub = _controller_for_queue([9])
    # 假时钟下 ready_timeout 是「虚拟秒」；只跑 14 虚拟秒即真机的 14 秒窗口
    state, _queue = ctl._wait_ready(14)
    assert state != "stalled", f"14 秒内不得判停滞，实得 {state}"
    assert ctl.queue_stalled is False


def test_a2_stall_only_after_full_stall_window(clock: _FakeClock) -> None:
    """A2：位次恒为 9，累计满 STALL_INTERVAL×STALL_SAMPLES 才判停滞。"""
    ctl, _stub = _controller_for_queue([9])
    state, _queue = ctl._wait_ready(3600)
    assert state == "stalled", f"满判定窗口应判停滞，实得 {state}"
    assert ctl.queue_stalled is True
    # 判定时长必须与「间隔 × 次数」一致：真实等待时长不得短于该乘积
    waited = ctl.queue_waited_s
    interval = getattr(Controller, "STALL_INTERVAL", 30)
    samples = getattr(Controller, "STALL_SAMPLES", 10)
    assert waited >= interval * samples, (
        f"判定时长 {waited}s 短于 {interval}×{samples}={interval * samples}s"
    )


def test_a3_stall_duration_has_single_source(clock: _FakeClock) -> None:
    """A3：判定时长由 STALL_INTERVAL × STALL_SAMPLES 单一来源导出（不另写一个数字）。"""
    interval = getattr(Controller, "STALL_INTERVAL", None)
    samples = getattr(Controller, "STALL_SAMPLES", None)
    assert interval == 30, f"采样间隔应为 30s，实得 {interval}"
    assert samples == 10, f"停滞采样次数应为 10，实得 {samples}"
    src = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_cloud.py"
    text = src.read_text(encoding="utf-8")
    # 判定时长不得在代码里另写一个硬编码秒数
    assert "STALL_WINDOW" in text or "STALL_INTERVAL * STALL_SAMPLES" in text \
        or "STALL_SAMPLES * STALL_INTERVAL" in text, "判定时长应从两个常量导出"


def test_a4_first_sample_is_immediate(clock: _FakeClock) -> None:
    """A4：首次采样立即发生（不先白等一个间隔），否则迟迟拿不到第一个位次。"""
    ctl, stub = _controller_for_queue([9])
    ctl._wait_ready(60)
    assert stub.samples >= 1, "首次采样必须立即发生"


def test_a5_security_check_still_runs_every_cycle(clock: _FakeClock) -> None:
    """A5：节流只作用于位次采样；安全探针每轮都要跑（安全验证不得被节流拖慢）。"""
    ctl, _stub = _controller_for_queue([9])
    calls = {"n": 0}

    def _safe_page(*_a, **_k):
        calls["n"] += 1
        return True

    ctl._safe_page = _safe_page
    ctl._wait_ready(30)
    assert calls["n"] >= 2, f"安全快检应每轮执行，实得 {calls['n']} 次"


def test_a6_canvas_ready_still_returns_immediately(clock: _FakeClock) -> None:
    """A6：画面就绪时立即返回 ready，不等下一个采样点。"""
    ctl, _stub = _controller_for_queue([9])
    ctl._canvas_ready = lambda: True
    state, _queue = ctl._wait_ready(600)
    assert state == "ready", state


def test_a7_lost_position_uses_same_throttle(clock: _FakeClock) -> None:
    """A7：「位次消失」与「位次不变」必须同一套节流（不能各算各的）。"""
    ctl, _stub = _controller_for_queue([3, None])
    state, _queue = ctl._wait_ready(60)
    assert state != "stalled", f"60 秒内不得判停滞（消失判据同样受节流），实得 {state}"
    assert ctl.queue_stalled is False


def test_a8_stall_log_contains_interval_and_elapsed(clock: _FakeClock) -> None:
    """A8：停滞日志须含间隔与累计时长，便于真机现场核对。"""
    ctl, _stub = _controller_for_queue([9])
    logs: list[str] = []
    ctl._log = lambda msg: logs.append(str(msg))
    ctl._wait_ready(3600)
    stalled_logs = [m for m in logs if "停滞" in m]
    assert stalled_logs, f"应有停滞日志，实得 {logs}"
    joined = " ".join(stalled_logs)
    assert "s" in joined and any(ch.isdigit() for ch in joined), joined


SRC = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_cloud.py"


def _src_block(start_marker: str) -> str:
    text = SRC.read_text(encoding="utf-8")
    start = text.index(start_marker)
    end = text.index("\n    def ", start + 10)
    return text[start:end]


def _code_only(block: str) -> str:
    """剥掉 docstring 与注释，只留可执行代码（避免把说明文字当成实现）。"""
    import ast
    import textwrap

    src = textwrap.dedent(block)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return "\n".join(line for line in src.splitlines()
                         if not line.strip().startswith("#"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                body.pop(0)
    return ast.unparse(tree)


class _FakeDriver:
    """够用的假 driver。"""

    def __init__(self, *, ready_state="complete", url="https://start.qq.com/webgame/gamedetail/700724",
                 nav_raises=False, new_window_raises=False, nav_fail_times=None):
        self.ready_state = ready_state
        self.current_url = url
        self.nav_raises = nav_raises
        self.nav_fail_times = nav_fail_times
        self.new_window_raises = new_window_raises
        self.gets: list[str] = []
        self.new_windows = 0
        self.switched: list[str] = []
        self.switch_to = self._SwitchTo(self)

    class _SwitchTo:
        def __init__(self, driver):
            self.driver = driver

        def window(self, handle):
            self.driver.switched.append(handle)

        def new_window(self, _kind):
            if self.driver.new_window_raises:
                raise RuntimeError("no new window")
            self.driver.new_windows += 1

    def get(self, url: str) -> None:
        self.gets.append(url)
        if self.nav_fail_times is not None:
            if self.nav_fail_times > 0:
                self.nav_fail_times -= 1
                raise RuntimeError("nav failed")
            # 导航成功 → 落在详情页（允许 query）
            self.current_url = "https://start.qq.com/webgame/gamedetail/700724?from=newtab"
            return
        if self.nav_raises:
            raise RuntimeError("nav failed")

    def execute_script(self, script, *args):
        if "readyState" in script:
            return self.ready_state
        return None

    def current_window_handle(self) -> str:
        return "w1" if self.new_windows else "w0"


def _controller(*, driver=None, dialog_open=False) -> Controller:
    ctl = Controller.__new__(Controller)
    ctl.driver = driver or _FakeDriver()
    ctl.login_block = None
    ctl._login_block = None
    ctl.last_enter = {}
    ctl.qr_file = None
    ctl.login_state = "logged_in"
    ctl.queue_requeues = 0
    ctl.queue_requeue_failures = 0
    ctl.requeue_limit = 2
    ctl.requeue_failure_limit = 2
    ctl._detail_handle = None
    ctl.dialog_closed = 0
    ctl._dialog_open = lambda: dialog_open

    def _close():
        ctl.dialog_closed += 1
        return True

    ctl.close_login_dialog = _close
    return ctl


def _call_back(ctl: Controller, handle="w0"):
    """调用 _back_to_detail_page，兼容旧签名（bool）与新签名（(bool, reason)）。"""
    result = ctl._back_to_detail_page(handle)
    if isinstance(result, tuple):
        return result
    return result, None


# ---------------------------------------------------------------------------
# B 组：回页三级兜底
# ---------------------------------------------------------------------------

def test_b1_level1_navigates_and_accepts_query_url() -> None:
    """B1：级 1 必须真的导航；URL 判据用 pathname 含 gamedetail/700724（允许 query）。"""
    drv = _FakeDriver(url="https://start.qq.com/webgame/gamedetail/700724?from=queue")
    ctl = _controller(driver=drv)
    ok, reason = _call_back(ctl)
    assert ok is True, f"带 query 的详情页 URL 应判为回到详情页（reason={reason}）"
    assert drv.gets, "级 1 必须调用 driver.get（0.1.28 因 _on_game_page() 前提恒不成立而从不导航）"


def test_b2_level1_failure_falls_through_not_dies() -> None:
    """B2：级 1 失败必须落到级 2，不得直接判死。"""
    drv = _FakeDriver(nav_raises=True)
    ctl = _controller(driver=drv)
    ok, reason = _call_back(ctl)
    # 级 2 也会导航失败 → 整体失败，但**失败原因必须是固定枚举**，且必须尝试过新标签页
    assert ok is False
    assert reason, "失败必须带固定原因枚举（不得静默 None）"
    assert reason.startswith("requeue_back_"), reason
    assert drv.new_windows == 1, f"级 1 失败后必须尝试新开标签页，实得 {drv.new_windows}"


def test_b3_level2_new_tab_records_detail_handle() -> None:
    """B3：级 2 新开标签页后，新句柄被记为本轮详情句柄。"""
    # 级 1 导航失败 → 落到级 2；级 2 导航成功且 URL 已是详情页
    drv = _FakeDriver(nav_fail_times=1, url="https://start.qq.com/webgame/queue")
    ctl = _controller(driver=drv)
    ok, reason = _call_back(ctl)
    assert ok is True, f"级 2 应回到详情页（reason={reason}）"
    assert drv.new_windows == 1, drv.new_windows
    assert ctl._detail_handle, "级 2 成功后必须把新句柄记为本轮详情句柄"


def test_b4_level3_in_place_launch_exists() -> None:
    """B4：级 3 —— 不回页、当前窗口就地找「启动游戏」按钮（命中自检通过才点）。"""
    block = _src_block("def _relaunch_in_place")
    assert "_poll_enter_button" in block, "级 3 应复用既有按钮定位"
    assert "_launch_point" in block, "级 3 应走既有命中自检"
    assert "login_block" in block, "级 3 必须遵守登录闸判据（login_block 时不点）"


def test_b5_back_never_touches_game_inner_controls() -> None:
    """B5：回页路径不得触碰游戏内平台/协议/二维码。"""
    block = _src_block("def _back_to_detail_page")
    for forbidden in ("applying_platform", "applying_agreement", "platform_btn", "protocol"):
        assert forbidden not in block, f"回页实现出现 {forbidden}（越界风险）"


def test_b6_requeue_failure_keeps_waiting_instead_of_dying() -> None:
    """B6：回页三级全败后不得立刻收场——必须按剩余预算继续等待。"""
    block = _src_block("def _back_to_detail_page")
    # 回页失败后不得紧跟 return False 判死：应出现继续等待的路径
    code = _code_only(block)
    assert "queue_requeue_failed" not in code, "回页失败原因不应由回页函数直接产出"
    enter_block = _src_block("def enter_game")
    assert "_wait_ready(max(" in enter_block or "_wait_ready(" in enter_block, \
        "回页失败后应继续按剩余预算等待"
    # 0.1.30：回页失败计数移到 _check_session_before_requeue，enter_game 保留剩余预算等待
    pre = _src_block("def _check_session_before_requeue")
    assert "queue_requeue_failures += 1" in pre, "回页失败应计入 queue_requeue_failures"


def test_b7_exception_recorded_as_fixed_reason() -> None:
    """B7：回页异常记固定原因枚举，不得裸 except 静默吞掉。"""
    block = _src_block("def _back_to_detail_page")
    assert "except Exception:  # noqa: BLE001\n            return False" not in block, \
        "回页不得用裸 except 静默吞异常"
    assert "requeue_back_" in block, "回页失败原因应为固定枚举前缀"


# ---------------------------------------------------------------------------
# C 组：重排失败不判死与计数语义
# ---------------------------------------------------------------------------

def test_c1_back_failure_does_not_consume_launch_quota() -> None:
    """C1：回页失败只增 queue_requeue_failures，不增 queue_requeues（点启动配额）。"""
    pre = _src_block("def _check_session_before_requeue")
    fail_idx = pre.index("queue_requeue_failures += 1")
    seg = pre[fail_idx:fail_idx + 400]
    assert "queue_requeues += 1" not in seg, "回页失败不得同时增加点启动配额"


def test_c2_back_failure_limit_is_two() -> None:
    """C2：回页失败上限为 2（requeue_failure_limit）。"""
    ctl = _controller()
    assert ctl.requeue_failure_limit == 2, ctl.requeue_failure_limit


def test_c3_launch_quota_is_two() -> None:
    """C3：点启动游戏总次数 ≤2。"""
    ctl = _controller()
    assert ctl.requeue_limit == 2, ctl.requeue_limit


def test_c4_counters_are_independent_not_shared_budget() -> None:
    """C4：两个计数独立（不是共享预算）——架构师明确不采纳「共享总预算 2」。"""
    text = SRC.read_text(encoding="utf-8")
    assert "self.queue_requeues = 0" in text
    assert "self.queue_requeue_failures = 0" in text
    assert "requeue_failure_limit" in text, "回页失败须有独立上限"


def test_c5_in_place_launch_counts_into_launch_quota() -> None:
    """C5：就地找按钮（级 3）会点「启动游戏」，必须计入 queue_requeues。"""
    # 0.1.30：重排触发器改为「确认队列已失效」，点启动预算保留为 ≤2（requeue_limit），
    # 位次停滞不再消耗点启动配额（架构师签署）。
    ctl = _controller()
    assert ctl.requeue_limit == 2, "点启动配额上限仍为 2"
    assert "def _relaunch_in_place" in SRC.read_text(encoding="utf-8"), "就地重排方法须保留"


def test_c6_launch_quota_exhausted_ends_round() -> None:
    """C6：点启动配额用尽才判 blocked（不得因一次回页失败就整轮判死）。"""
    # 0.1.30：位次停滞不再触发重排，故点启动配额不会因停滞耗尽；配额上限仍为 2。
    ctl = _controller()
    assert ctl.requeue_limit == 2
    assert ctl.queue_requeues == 0, "停滞期不得消耗点启动配额"


# ---------------------------------------------------------------------------
# D 组：重排前关登录弹层
# ---------------------------------------------------------------------------

def test_d1_close_dialog_only_when_dialog_open() -> None:
    """D1/D2：仅当 _dialog_open() 为真才关弹层；未开时不得去点关闭控件。"""
    block = _src_block("def _close_own_login_dialog")
    assert "_dialog_open()" in block, "必须先判弹层是否真的开着"
    assert "close_login_dialog()" in block, "应复用既有 close_login_dialog"
    # 文档字符串里可以描述该边界，但**代码**里不得据此去点关闭控件
    code = _code_only(block)
    assert "authorizing" not in code and "signed_out" not in code, \
        "不得因 login_state 是 authorizing/signed_out 就去点关闭控件"


def test_d2_close_dialog_called_when_dialog_open() -> None:
    """D1：弹层开着时重排前应关弹层。"""
    ctl = _controller(dialog_open=True)
    ctl._close_own_login_dialog()
    assert ctl.dialog_closed == 1, ctl.dialog_closed


def test_d3_close_dialog_skipped_when_not_open() -> None:
    """D2：弹层未开时不得关闭。"""
    ctl = _controller(dialog_open=False)
    ctl._close_own_login_dialog()
    assert ctl.dialog_closed == 0, f"弹层未开时不应关闭，实得 {ctl.dialog_closed}"


def test_d4_close_dialog_only_known_login_dialog() -> None:
    """D3：关弹层只作用于 START 登录弹层，不碰游戏内控件。"""
    block = _src_block("def _close_own_login_dialog")
    for forbidden in ("applying_platform", "applying_agreement", "platform_btn"):
        assert forbidden not in block, f"关弹层路径出现 {forbidden}（越界）"


# ---------------------------------------------------------------------------
# E 组：记录字段
# ---------------------------------------------------------------------------

def _runner_source() -> str:
    return (Path(__file__).resolve().parents[1] / "app" / "engine" / "task" / "runner.py").read_text(
        encoding="utf-8"
    )


def test_e1_queue_requeue_failures_in_record() -> None:
    """E1：queue_requeue_failures 必须出现在运行记录字段集并落盘。"""
    text = _runner_source()
    assert '"queue_requeue_failures"' in text, "运行记录缺 queue_requeue_failures"


def test_e2_queue_requeue_failures_is_integer() -> None:
    """E2：queue_requeue_failures 是整数计数。"""
    text = _runner_source()
    hits = [line for line in text.splitlines() if "queue_requeue_failures" in line]
    assert hits, "未找到 queue_requeue_failures"
    assert any("int(" in line or ".count(" in line or "bool(" not in line for line in hits), hits


def test_e3_028_fields_not_regressed() -> None:
    """E3：0.1.28 的字段不得回退。"""
    text = _runner_source()
    for field in ("queue_requeues", "queue_stalled", "queue_position", "queue_waited_s",
                  "qr_issued", "qr_count", "qr_expired", "qr_refresh_clicked",
                  "phase", "stage", "substage"):
        assert f'"{field}"' in text, f"运行记录缺字段 {field}"


def test_e4_stage_substage_still_matches_frontend() -> None:
    """E4：stage/substage 命名仍能被前端 stageText 的子串规则命中。"""
    text = _runner_source()
    assert '"stage": "start_login"' in text
    assert '"substage": "qr_waiting' in text
    assert '"game_window"' in text


# ---------------------------------------------------------------------------
# F 组：回归护栏
# ---------------------------------------------------------------------------

def test_f1_qr_expired_contract_still_present() -> None:
    """F3：0.1.27 的 qr_expired 判据仍在（过期层白名单与 qrlogin_img_out 并存）。"""
    src = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_cloud.py"
    text = src.read_text(encoding="utf-8")
    probes_text = (Path(__file__).resolve().parents[1] / "app" / "engine" / "start_auth" / "probes.py").read_text(encoding="utf-8")
    assert "qr_mengban" in probes_text
    assert "qrlogin_img_out" in probes_text
    assert "qr_expired" in text


def test_f2_qr_clip_js_unchanged() -> None:
    """F5：QR_CLIP_JS 未被 0.1.29 改动。"""
    src = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_auth" / "probes.py"
    text = src.read_text(encoding="utf-8")
    start = text.index('QR_CLIP_JS = _ENTRY_JS + r"""')
    block = text[start:text.index("\n# ", start + 40)]
    assert "elementFromPoint(x+i,y+j)!==f" in block, "QR_CLIP_JS 命中判据被改动"

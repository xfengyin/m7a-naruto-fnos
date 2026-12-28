"""阶段 0 · 切片 0.4：引擎特征测试——控制器级 enter_game() 分流（公开入口）。

覆盖测试计划 §2.3 的 0.4 行与技术方案 §4.1：C18–C27、S10。
入口一律是 StartCloudController.enter_game()（ctl.driver 挂假 driver），断言只看
last_enter 字典、日志行、会话快照文件、真实点击次数与导航/切窗副作用。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import fake_clock
import fake_driver
from app.panel import panel
from engine.start_cloud import START_URL, StartCloudController

STALL_LINE = ("[enter] 排队位次停滞：第 17 位，连续 10 次采样未变（间隔 30s，累计 300s）；"
              "按 0.1.30 口径保队列继续等，不回页重排")
HOME = "https://start.qq.com/webgame/home"          # 不含 gamedetail/700724 的落地页


class Rig:
    """控制器 + 假 driver：点击「启动游戏」后弹出 /game/ 窗口（窗口状态由 game_page 描述）。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.clock = fake_clock.install(monkeypatch)
        self.t0 = self.clock.now()
        self.lines: list[str] = []
        self.driver = fake_driver.FakeDriver(clock=self.clock)
        self.game_page = fake_driver.Page(queued=True, position=17)
        self.driver.on_click = lambda d: d.open_game_window(self.game_page)
        self.ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "qrcode_login.png",
                                        browser="/usr/bin/chromium", log=self.lines.append)
        self.ctl.driver = self.driver

    def enter(self, *, timeout: int = 60, ready_timeout: int = 3600) -> bool:
        return self.ctl.enter_game(timeout=timeout, ready_timeout=ready_timeout)

    def rolling_queue(self, *, fixed_until: float = 0, dead_at: float | None = None) -> list[tuple[float, int]]:
        """排队文案剧本：fixed_until 前位次恒 17，之后循环滚动（相邻采样不等），dead_at 后文案消失。"""
        seen: list[tuple[float, int]] = []

        def script(d: fake_driver.FakeDriver, _args: tuple) -> dict[str, Any] | None:
            elapsed = d.clock.now() - self.t0
            if dead_at is not None and elapsed >= dead_at:
                return None
            pos = 17 if elapsed < fixed_until else 17 - (len(seen) % 15)
            seen.append((elapsed, pos))
            return {"queued": True, "position": pos}

        self.driver.on("QUEUE_TEXT_JS", script)
        return seen

    def session_state(self) -> dict[str, Any]:
        return json.loads((Path(self.ctl.data_dir) / "start_session_state.json").read_text(encoding="utf-8"))

    def signed_out_after(self, when: float) -> None:
        def answer(d: fake_driver.FakeDriver, args: tuple) -> Any:
            if d.clock.now() >= when:
                return False
            return fake_driver.default_answer("LOGIN_OK_JS", d, args)

        self.driver.on("LOGIN_OK_JS", answer)


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Rig:
    return Rig(monkeypatch, tmp_path)


# ---------------------------------------------------------------- C18 / C19：启动前失败立即收场

def test_c18_enter_game_without_driver_fails_fast(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """C18 浏览器未启动：reason=no_driver，一行日志，零等待零探针。"""
    clock = fake_clock.install(monkeypatch)
    lines: list[str] = []
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "q.png", browser="/usr/bin/chromium",
                               log=lines.append)
    assert ctl.enter_game(timeout=60, ready_timeout=300) is False
    assert ctl.last_enter == {"phase": "pre_click", "reason": "no_driver", "ok": False, "queue": None}
    assert lines == ["[enter] 浏览器未启动，无法进游戏"]
    assert clock.sleeps == []


def test_c19_window_probe_failed_when_no_handles(rig: Rig) -> None:
    """C19 句柄探测拿不到任何窗口：reason=window_probe_failed，不发任何探针、不等待。"""
    rig.driver.windows.clear()
    assert rig.enter() is False
    assert rig.ctl.last_enter == {"phase": "pre_click", "reason": "window_probe_failed", "ok": False, "queue": None}
    assert (rig.driver.js_calls, rig.driver.clicks(), rig.clock.sleeps) == ([], 0, [])


# ---------------------------------------------------------------- C20：会话级失败立即收场

@pytest.mark.parametrize("name, setup, reason", [
    ("security_check", lambda d: setattr(d.page(), "challenge", True), "security_check"),
    ("login_probe_failed", lambda d: d.on("LOGIN_OK_JS", "garbage"), "login_probe_failed"),
    ("oauth_security_probe_failed",
     lambda d: (setattr(d.page(), "account", "blocked_by_overlay"), d.on("QR_FRAME_JS", "ambiguous")),
     "oauth_security_probe_failed"),
])
def test_c20_session_level_failure_ends_immediately(rig: Rig, name: str, setup: Any, reason: str) -> None:
    """C20 启动前会话级失败（安全验证 / 探针异常 / 授权框无法判定）：不点击、不采样、不等待。"""
    setup(rig.driver)
    assert rig.enter() is False
    assert rig.ctl.last_enter == {"phase": "pre_click", "reason": reason, "ok": False, "queue": None}
    assert rig.ctl.login_block == reason
    assert rig.driver.clicks() == 0
    assert rig.driver.count("QUEUE_TEXT_JS") == 0
    assert rig.clock.sleeps == []
    assert rig.driver.cdp_calls == []


# ---------------------------------------------------------------- C21：停滞后二次等待就绪

def test_c21_stall_then_second_wait_reaches_ready(rig: Rig) -> None:
    """C21 位次停滞只诊断：按剩余预算继续等，画面就绪仍算成功（不回页、不重点启动）。"""
    rig.rolling_queue(fixed_until=310)
    ready_at = rig.t0 + 330
    rig.driver.on("CANVAS_READY_JS", lambda d, a: d.clock.now() >= ready_at)
    assert rig.enter(ready_timeout=400) is True
    assert rig.ctl.last_enter == {"phase": "ready", "reason": "canvas_ready", "ok": True,
                                  "queue": {"position": 17}}
    assert STALL_LINE in rig.lines
    ready = [line for line in rig.lines if "游戏画面就绪" in line]
    assert ready == ["[enter] 游戏画面就绪（video/canvas，等待 30s）"]   # 第二段等待从 0 起算
    assert (rig.ctl.queue_stalled, rig.ctl.queue_session_expired) == (True, True)
    assert rig.ctl.queue_requeues == 0
    assert rig.driver.get_calls == []
    assert rig.driver.clicks() == 1


# ---------------------------------------------------------------- C22：上限超时 → 只读预检 → 会话已退出

def test_c22_timeout_then_readonly_precheck_reports_session_expired(rig: Rig) -> None:
    """C22 非停滞上限超时：回详情页做一次只读预检，START 会话已退出 → start_session_expired。"""
    rig.rolling_queue()                                      # 位次一直滚动：不停滞
    rig.signed_out_after(rig.t0 + 300)                       # 超时前会话已退出
    assert rig.enter(ready_timeout=600) is False
    assert rig.ctl.last_enter["reason"] == "start_session_expired"
    assert "[enter] 队列已失效且 START 会话已退出，交还第一道门重新登录" in rig.lines
    assert not [line for line in rig.lines if line.startswith("[enter] 超时：")]
    assert (rig.ctl.queue_session_expired, rig.ctl.queue_stalled) == (True, False)
    assert (rig.ctl.queue_requeues, rig.ctl.queue_requeue_failures) == (0, 0)
    assert rig.driver.get_calls == [START_URL]               # 预检只导航一次
    assert rig.driver.clicks() == 1
    assert rig.session_state()["status"] == "signed_out"


# ---------------------------------------------------------------- C23：无排队信息 → ready_timeout

def test_c23_timeout_without_queue_text_is_ready_timeout(rig: Rig) -> None:
    """C23 上限超时且从未出现排队文案：reason=ready_timeout（异常），日志带等待秒数。"""
    rig.game_page.queued = False
    assert rig.enter(ready_timeout=300) is False
    assert rig.ctl.last_enter == {"phase": "ready", "reason": "ready_timeout", "ok": False, "queue": None}
    assert "[enter] 超时：无 video/canvas 且无排队文案（等待 299s）" in rig.lines
    assert (rig.ctl.queue_stalled, rig.ctl.queue_session_expired) == (False, False)
    assert rig.driver.get_calls == [START_URL]
    assert rig.driver.clicks() == 1


# ---------------------------------------------------------------- C25：已在游戏页

def test_c25_enter_game_while_on_game_page_is_blocked_before_launch(rig: Rig) -> None:
    """C25 调用 enter_game 时当前窗口已是 /game/：基线事实是启动前闸口先复核登录态，
    account() 只在 gamedetail/700724 详情页给出确定结论 → login_unconfirmed 立即收场；
    不点击、不切窗、不等待，也不会打出「已在游戏页，直接等画面就绪」（见回报偏差项）。"""
    win = rig.driver.open_game_window(fake_driver.Page(canvas=True))
    rig.driver.current = win.handle
    assert rig.enter() is False
    assert rig.ctl.last_enter == {"phase": "pre_click", "reason": "login_unconfirmed", "ok": False, "queue": None}
    assert rig.ctl.login_state == "login_unconfirmed"
    assert "已在游戏页" not in "\n".join(rig.lines)
    assert (rig.driver.clicks(), rig.driver.cdp_calls, rig.driver.switch_calls, rig.clock.sleeps) == (0, [], [], [])
    assert rig.driver.calls("LOGIN_OK_JS") == [((), win.handle)]


# ---------------------------------------------------------------- C26：探测异常按「不活」处理；预检 clear

def test_c26_queue_probe_error_counts_as_dead_and_clear_precheck_requeues(rig: Rig) -> None:
    """C26 预算耗尽那一刻的队列存活探测抛异常 → 按「队列已失效」进入只读预检；预检 clear →
    queue_timeout，不回页重排、不计回页失败（探测异常本身记为 login_block=ready_probe_failed）。"""
    rig.rolling_queue(fixed_until=310)

    def probe(d: fake_driver.FakeDriver, args: tuple) -> Any:
        if d.clock.now() - rig.t0 >= 400:                  # 只在收场探测时抛错，采样期间正常
            raise RuntimeError("fake_driver: 排队文案探测失败")
        return fake_driver.default_answer("QUEUE_TEXT_JS", d, args)

    rig.driver.on("QUEUE_TEXT_JS", probe)
    assert rig.enter(ready_timeout=400) is False
    assert rig.ctl.last_enter["reason"] == "queue_timeout"
    assert rig.ctl.login_block == "ready_probe_failed"
    assert STALL_LINE in rig.lines
    assert not [line for line in rig.lines if line.startswith("[enter] 超时：")]
    assert (rig.ctl.queue_stalled, rig.ctl.queue_session_expired) == (True, True)
    assert (rig.ctl.queue_requeues, rig.ctl.queue_requeue_failures) == (0, 0)
    assert rig.driver.get_calls == [START_URL]
    assert rig.driver.new_windows == []
    assert rig.driver.clicks() == 1


# ---------------------------------------------------------------- C27：回页失败的七种原因（经 enter_game）

def _ready_state_raises(prefixes: tuple[str, ...]):
    """READY_STATE_JS 在句柄前缀匹配的窗口上抛错（级 2 新标签页句柄为 h-new-N，N 随窗口数递增）。"""
    def answer(d: fake_driver.FakeDriver, args: tuple) -> Any:
        if d.current.startswith(prefixes):
            raise RuntimeError("fake_driver: readyState 探测失败")
        return fake_driver.default_answer("READY_STATE_JS", d, args)

    return answer


C27_CASES = {
    "requeue_back_switch_failed": lambda d: (setattr(d, "fail_switch", lambda h: h == "h-detail"),
                                             d.landing.__setitem__(START_URL, HOME)),
    "requeue_back_nav_failed": lambda d: (setattr(d, "fail_get", lambda url: len(d.get_calls) == 1),
                                          d.landing.__setitem__(START_URL, HOME)),
    "requeue_back_probe_failed": lambda d: (d.on("READY_STATE_JS", _ready_state_raises(("h-detail",))),
                                            setattr(d.new_window_page, "ready", "loading")),
    "requeue_back_not_detail": lambda d: d.landing.__setitem__(START_URL, HOME),
    "requeue_back_newtab_failed": lambda d: setattr(d, "fail_get", True),
    "requeue_back_newtab_probe_failed": lambda d: (setattr(d, "fail_switch", lambda h: h == "h-detail"),
                                                   d.on("READY_STATE_JS", _ready_state_raises(("h-new-",)))),
    "requeue_back_newtab_not_detail": lambda d: (setattr(d.page("h-detail"), "ready", "loading"),
                                                 setattr(d.new_window_page, "ready", "loading")),
}


@pytest.mark.parametrize("reason", sorted(C27_CASES))
def test_c27_back_to_detail_failure_reasons(rig: Rig, reason: str) -> None:
    """C27 队列失效后回页失败：七种 requeue_back_* 枚举各自经 enter_game 透出，独立计数 1/2。"""
    C27_CASES[reason](rig.driver)
    rig.rolling_queue(fixed_until=310, dead_at=350)
    assert rig.enter(ready_timeout=400) is False
    assert rig.ctl.last_enter["requeue_back_reason"] == reason
    assert ("[enter] 回页失败（%s），回页失败计数 1/2（不消耗点启动配额）" % reason) in rig.lines
    assert rig.ctl.last_enter["reason"] == "queue_timeout"
    assert (rig.ctl.queue_requeue_failures, rig.ctl.queue_requeues) == (1, 0)
    assert (rig.ctl.queue_stalled, rig.ctl.queue_session_expired) == (True, True)   # 停滞即置保队列标记
    assert rig.driver.new_windows == ["tab"]             # 级 2 总会尝试新开标签页
    assert rig.driver.clicks() == 1                      # 回页失败不消耗点启动配额
    assert rig.session_state()["status"] == "logged_in"  # 失败发生在导航，登录态未被改写


def test_c27_level2_new_tab_becomes_detail_handle(rig: Rig) -> None:
    """C27 级 1 切窗失败、级 2 新标签页回到详情页：预检在新标签页上做，不计回页失败。"""
    rig.driver.fail_switch = lambda handle: handle == "h-detail"
    rig.rolling_queue(fixed_until=310, dead_at=350)
    assert rig.enter(ready_timeout=400) is False
    assert "requeue_back_reason" not in rig.ctl.last_enter
    assert rig.ctl.last_enter["reason"] == "queue_timeout"
    assert rig.ctl.queue_requeue_failures == 0
    assert not [line for line in rig.lines if "回页失败" in line]
    assert rig.driver.new_windows == ["tab"]
    assert rig.driver.calls("LOGIN_OK_JS")[-1][1].startswith("h-new-")   # 预检落在级 2 的新标签页
    assert rig.driver.get_calls == [START_URL]           # 级 1 切窗失败后不再在旧窗口导航


# ---------------------------------------------------------------- S10：启动前会话已退出

def test_s10_signed_out_before_launch_reports_login_unconfirmed(rig: Rig) -> None:
    """S10 启动前 START 会话已退出：不点击、快照写 signed_out；收场原因是 login_unconfirmed
    （基线事实：启动前闸口把 start_session_expired 覆盖成 login_unconfirmed，见回报偏差项）。"""
    rig.driver.page("h-detail").account = False
    assert rig.enter() is False
    assert rig.ctl.last_enter == {"phase": "pre_click", "reason": "login_unconfirmed", "ok": False, "queue": None}
    assert rig.ctl.login_state == "signed_out"
    assert rig.ctl.queue_session_expired is False
    assert rig.driver.clicks() == 0
    assert rig.driver.count("QUEUE_TEXT_JS") == 0
    state = rig.session_state()
    assert (state["status"], state["reused"], state["reason"]) == ("signed_out", False, None)
    assert state["checked_at"] == "2026-12-28T09:00:00+0800"
    # 面板侧：login_unconfirmed 不在 NEXT_ACTION 固定枚举里（无可执行下一步），start_session_expired 才交还登录任务。
    assert panel.next_action("login_unconfirmed") is None
    assert panel.next_action("start_session_expired")["task"] == "login"


# ---------------------------------------------------------------- C35：30s 采样节拍与停滞判据的边界

def _progress(rig: Rig) -> list[tuple[int, int | None, bool]]:
    seen: list[tuple[int, int | None, bool]] = []
    rig.ctl.progress_callback = lambda: seen.append(
        (rig.ctl.queue_waited_s, rig.ctl.queue_position, rig.ctl.queue_stalled))
    return seen


def test_c35_samples_every_30s_and_300s_budget_does_not_stall(rig: Rig) -> None:
    """C35 ready_timeout=300：首次采样立即发生、之后每 30s 一次（共 10 次）；差一次采样不到停滞判据，
    按上限超时收场（queue_timeout，等待 299s），进度回调按 30s 节拍加收场一次。"""
    progress = _progress(rig)
    rig.rolling_queue(fixed_until=10_000)                 # 位次全程恒 17
    assert rig.enter(ready_timeout=300) is False
    samples = [t - rig.t0 for t in rig.driver.sample_times("QUEUE_TEXT_JS")]
    assert samples == [0.25 + 30 * k for k in range(10)]
    assert (rig.ctl.queue_stalled, rig.ctl.queue_session_expired) == (False, False)
    assert "排队位次停滞" not in "\n".join(rig.lines)
    assert rig.ctl.last_enter["reason"] == "queue_timeout"
    assert "[enter] 超时：排队未轮到（最后位次=17，等待 299s）" in rig.lines
    assert rig.ctl.queue_waited_s == 299
    assert progress == [(30 * k, 17, False) for k in range(10)] + [(299, 17, False)]


def test_c35_one_more_sample_crosses_stall_threshold(rig: Rig) -> None:
    """C35 ready_timeout=301：第 11 次采样落在第 300s → 连续 10 次位次不变 → 判停滞（诊断日志），
    保队列按剩余预算继续等；第二段等待的 queue_waited_s 从 0 重新起算。"""
    progress = _progress(rig)
    rig.rolling_queue(fixed_until=10_000)
    assert rig.enter(ready_timeout=301) is False
    samples = [t - rig.t0 for t in rig.driver.sample_times("QUEUE_TEXT_JS")]
    assert samples[:11] == [0.25 + 30 * k for k in range(11)]
    assert (rig.ctl.queue_stalled, rig.ctl.queue_session_expired) == (True, True)
    assert STALL_LINE in rig.lines
    assert rig.ctl.last_enter["reason"] == "queue_timeout"
    assert not [line for line in rig.lines if line.startswith("[enter] 超时：")]
    assert rig.driver.get_calls == []                      # 队列仍活：不回页
    assert rig.ctl.queue_waited_s == 0                     # 第二段等待从 0 起算
    assert progress[-3:] == [(300, 17, True), (0, 17, True), (0, 17, True)]

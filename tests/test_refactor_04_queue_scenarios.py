"""阶段 0 · 切片 0.4：引擎特征测试——排队剧本走 runner.main() 公开入口。

覆盖测试计划 §2.3/§2.4/§2.7 的 0.4 行与技术方案 §4.1：K1–K3、S6–S9。
入口是 engine.task.runner.main()（真实 StartCloudExecutor，只把 StartCloudController.launch
换成挂假 driver）；断言只看外部可观察行为：stdout 行、logs/runs/<id>.json 键值、
start_session_state.json 副作用、返回码与真实点击次数，不绑定行号和私有函数名。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

import fake_clock
import fake_driver
from app.panel import panel
from engine.start_cloud import START_URL, StartCloudController
from engine.task import runner as runner_mod

RUN_ID = "20261228-090000"          # 基准时刻 2026-12-28 09:00:00 +08:00 下的 run id
STALL_LINE = ("[enter] 排队位次停滞：第 17 位，连续 10 次采样未变（间隔 30s，累计 300s）；"
              "按 0.1.30 口径保队列继续等，不回页重排")


class QueueScript:
    """排队文案剧本（按虚拟时刻）：fixed_until 之前位次恒定（触发停滞），之后位次循环滚动
    （相邻采样永不相等 → 不再停滞），dead_at 之后文案消失（队列失效）。"""

    def __init__(self, driver: fake_driver.FakeDriver, *, fixed_until: float, dead_at: float | None = None,
                 position: int = 17) -> None:
        self.t0 = driver.clock.now()
        self.fixed_until = fixed_until
        self.dead_at = dead_at
        self.position = position
        self.positions: list[tuple[float, int]] = []
        driver.on("QUEUE_TEXT_JS", self)

    def __call__(self, d: fake_driver.FakeDriver, _args: tuple) -> dict[str, Any] | None:
        elapsed = d.clock.now() - self.t0
        if self.dead_at is not None and elapsed >= self.dead_at:
            return None
        if elapsed < self.fixed_until:
            pos = self.position
        else:
            # 17,16,…,3 循环；都 >1，且相邻两次采样必不相等。
            pos = 17 - (len(self.positions) % 15)
        self.positions.append((elapsed, pos))
        return {"queued": True, "position": pos}


class Scenario:
    """runner.main() 的测试环境：假时钟 + 假 driver + 真实执行器，记录每次运行记录写入。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.data_dir = tmp_path
        self.clock = fake_clock.install(monkeypatch)
        self.t0 = self.clock.now()
        self.driver = fake_driver.FakeDriver(clock=self.clock)
        self.game_page = fake_driver.Page()
        self.driver.on_click = lambda d: d.open_game_window(self.game_page)
        monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("NARUTO_EXECUTOR", "1")
        monkeypatch.setattr(sys, "argv", ["runner.py", "main"])

        def launch(ctl: StartCloudController, *, headless: bool = True) -> None:
            ctl.driver = self.driver
            ctl._launched = True

        monkeypatch.setattr(StartCloudController, "launch", launch)
        self.executors: list[Any] = []
        self.writes: list[dict[str, Any]] = []
        self.clicks_at_write: list[int] = []
        resolve, surface = runner_mod.resolve_executor, runner_mod.surface_run

        def spy_resolve(**kwargs: Any) -> Any:
            self.executors.append(resolve(**kwargs))
            return self.executors[-1]

        def spy_surface(data_dir: Path, result: dict, *, run_id: str | None = None) -> None:
            self.writes.append(dict(result))
            self.clicks_at_write.append(self.driver.clicks())
            surface(data_dir, result, run_id=run_id)

        monkeypatch.setattr(runner_mod, "resolve_executor", spy_resolve)
        monkeypatch.setattr(runner_mod, "surface_run", spy_surface)
        self.clock.freeze_dates()
        self.out: list[str] = []
        self.enter: list[str] = []

    def run(self, capsys: pytest.CaptureFixture[str]) -> int:
        rc = runner_mod.main()
        self.out = capsys.readouterr().out.splitlines()
        # 控制器默认 _log 每行带 [HH:MM:SS] 前缀（假时钟下恒可预测）；enter 去掉前缀便于断言。
        self.enter = [re.sub(r"^\[\d\d:\d\d:\d\d\] ", "", line) for line in self.out]
        return rc

    def record(self) -> dict[str, Any]:
        return json.loads((self.data_dir / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))

    def session_state(self) -> dict[str, Any]:
        return json.loads((self.data_dir / "start_session_state.json").read_text(encoding="utf-8"))

    def signed_out_after(self, when: float) -> None:
        """详情页在虚拟时刻 when 之后变成「已退出」（START 会话失效）；其余窗口/时刻按默认应答。"""
        def answer(d: fake_driver.FakeDriver, args: tuple) -> Any:
            if d.current == "h-detail" and d.clock.now() >= when:
                return False
            return fake_driver.default_answer("LOGIN_OK_JS", d, args)

        self.driver.on("LOGIN_OK_JS", answer)


@pytest.fixture
def scenario(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Scenario:
    return Scenario(monkeypatch, tmp_path)


def _queue_writes(sc: Scenario) -> list[dict[str, Any]]:
    return [w for w in sc.writes if w.get("substage") == "queue_waiting"]


# ---------------------------------------------------------------- S6

def test_s6_queue_then_ready_enters_game(scenario: Scenario, capsys: pytest.CaptureFixture[str]) -> None:
    """S6 排队 → 就绪 → 进游戏：phase=ready、stage=game_window、queue_* 字段全量。"""
    scenario.game_page.queued = True
    scenario.game_page.position = 3
    ready_at = scenario.t0 + 120
    scenario.driver.on("CANVAS_READY_JS", lambda d, a: d.clock.now() >= ready_at)
    rc = scenario.run(capsys)
    assert rc == 3, scenario.out  # main 任务随后被 MFA 门拦下（无 game_login_state.json），与进游戏无关
    assert scenario.out[0] == "[runner] 登录闸：检查 START 会话"
    assert "[login] START 页面登录标志复核通过，准备检查启动按钮" in scenario.enter
    assert "[enter] 已切到游戏窗口（新 tab）" in scenario.enter
    assert "[enter] 游戏画面就绪（video/canvas，等待 120s）" in scenario.enter
    assert "[runner] 已进入游戏画面 phase=ready reason=canvas_ready" in scenario.enter
    assert "BLOCKED: MFA 任务层未放行 reason=mfa_blocked_game_login" in scenario.enter
    assert scenario.executors[0].last_enter == {
        "phase": "ready", "reason": "canvas_ready", "ok": True, "queue": {"position": 3}}
    # 中间态记录：排队阶段的 queue_* 字段全量，且只有一次真实点击（点「启动游戏」）。
    waiting = _queue_writes(scenario)
    assert [w["queue_waited_s"] for w in waiting] == [0, 30, 60, 90]
    last = waiting[-1]
    assert (last["round"], last["phase"], last["stage"], last["substage"]) == (
        "running", "queue", "game_window", "queue_waiting")
    assert (last["queue_position"], last["queue_waited_s"], last["queue_requeues"],
            last["queue_stalled"], last["queue_requeue_failures"], last["queue_session_expired"]) == (
        3, 90, 0, False, 0, False)
    assert (last["qr_issued"], last["qr_count"], last["qr_expired"], last["clicks"]) == (False, 0, False, 0)
    assert scenario.driver.clicks() == 1
    assert [p for cmd, p in scenario.driver.cdp_calls] == [
        {"type": kind, "x": 244, "y": 315, "button": "left", "clickCount": 1}
        for kind in ("mousePressed", "mouseReleased")]
    record = scenario.record()
    assert (record["id"], record["date"], record["state"], record["round"], record["clicks"]) == (
        RUN_ID, "2026-12-28", "blocked", "blocked", 0)
    assert record["tasks"] == [{"task": "main", "status": "blocked", "phase": "mfa_gate",
                                "reason": "mfa_blocked_game_login"}]
    # 文件副作用：会话快照为「已登录·复用既有会话」，出码阶段零张码。
    assert scenario.session_state() == {"status": "logged_in", "reused": True, "reason": None,
                                        "checked_at": "2026-12-28T09:00:00+0800"}
    assert not (scenario.data_dir / "private" / "qrcode_login.png").exists()


# ---------------------------------------------------------------- S7

def test_s7_queue_timeout_reports_last_position_and_wait(scenario: Scenario, capsys: pytest.CaptureFixture[str]) -> None:
    """S7 排队超时：reason=queue_timeout，queue_position / queue_waited_s / queue_requeues 进记录。"""
    scenario.game_page.queued = True
    script = QueueScript(scenario.driver, fixed_until=0)      # 位次一直滚动：整轮不停滞
    rc = scenario.run(capsys)
    assert rc == 3
    assert "[enter] 排队位次停滞" not in "\n".join(scenario.enter)
    assert "[enter] 超时：排队未轮到（最后位次=%d，等待 3599s）" % script.positions[-1][1] in scenario.enter
    assert "BLOCKED: 进游戏失败 phase=ready reason=queue_timeout" in scenario.enter
    record = scenario.record()
    assert (record["round"], record["state"], record["clicks"]) == ("blocked", "blocked", 0)
    assert (record["phase"], record["stage"], record["substage"]) == ("queue", "game_window", "queue_failed")
    assert (record["queue_position"], record["queue_waited_s"], record["queue_requeues"]) == (
        script.positions[-1][1], 3599, 0)
    assert (record["queue_stalled"], record["queue_requeue_failures"], record["queue_session_expired"]) == (
        False, 0, False)
    # 上限超时后做一次只读回页预检：导航一次、不重点启动、会话仍正常。
    assert scenario.driver.get_calls == [START_URL]
    assert scenario.driver.clicks() == 1
    assert scenario.session_state()["status"] == "logged_in"
    assert scenario.executors[0].last_enter["reason"] == "queue_timeout"


# ---------------------------------------------------------------- K1 / S8（队列仍活）

def test_k1_stall_keeps_queue_and_ends_with_queue_timeout(scenario: Scenario, capsys: pytest.CaptureFixture[str]) -> None:
    """K1 保队列优先：位次停滞只降级为诊断，不回页重排；预算耗尽时队列仍活 → queue_timeout。"""
    script = QueueScript(scenario.driver, fixed_until=310)   # 前 310s 位次恒 17 → 停滞；之后滚动
    rc = scenario.run(capsys)
    assert rc == 3
    assert STALL_LINE in scenario.enter
    assert "[enter] 超时：" not in "\n".join(scenario.enter)
    assert "BLOCKED: 进游戏失败 phase=ready reason=queue_timeout" in scenario.enter
    record = scenario.record()
    assert (record["queue_stalled"], record["queue_session_expired"]) == (True, True)
    assert (record["queue_requeues"], record["queue_requeue_failures"], record["clicks"]) == (0, 0, 0)
    # 收场前 _queue_still_alive 还会探测一次排队文案，但不更新位次；记录里是最后一次采样的位次。
    sampled = script.positions[:len(scenario.driver.sample_times("QUEUE_TEXT_JS")) - 1]
    assert record["queue_position"] == sampled[-1][1]
    assert record["queue_waited_s"] < 3600 - 300            # 第二段等待重新起算
    assert scenario.driver.get_calls == []                  # 不回页
    assert scenario.driver.clicks() == 1                    # 不重点「启动游戏」
    assert "[enter] 队列已失效" not in "\n".join(scenario.enter)
    assert scenario.session_state()["status"] == "logged_in"


# ---------------------------------------------------------------- K2

def test_k2_queue_stalled_is_diagnostic_only(scenario: Scenario, capsys: pytest.CaptureFixture[str]) -> None:
    """K2 queue_stalled 是诊断字段：中间态记录里为真时，真实点击次数不增加。"""
    QueueScript(scenario.driver, fixed_until=310)
    scenario.run(capsys)
    stalled = [i for i, w in enumerate(scenario.writes) if w.get("queue_stalled")]
    assert stalled, "停滞没有写进中间态记录"
    first = stalled[0]
    write = scenario.writes[first]
    assert (write["round"], write["phase"], write["stage"], write["substage"]) == (
        "running", "queue", "game_window", "queue_waiting")
    assert (write["queue_position"], write["queue_waited_s"], write["queue_session_expired"]) == (17, 300, False)
    assert set(scenario.clicks_at_write[first:]) == {1}      # 停滞被记录之后没有任何新点击
    assert scenario.driver.clicks() == 1
    assert scenario.record()["queue_stalled"] is True


# ---------------------------------------------------------------- S8（队列失效 → 预检 → 会话已退出）/ S9 / K3

def test_s8_queue_dead_then_session_expired_hands_back_to_login(scenario: Scenario,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    """S8/S9/K3 停滞 → 预算耗尽 → 队列失效 → 只读预检发现 START 会话已退出 → start_session_expired。"""
    QueueScript(scenario.driver, fixed_until=310, dead_at=3500)
    scenario.signed_out_after(scenario.t0 + 3500)
    rc = scenario.run(capsys)
    assert rc == 3
    assert STALL_LINE in scenario.enter
    assert "[enter] 队列已失效且 START 会话已退出，交还第一道门重新登录" in scenario.enter
    assert "BLOCKED: 进游戏失败 phase=ready reason=start_session_expired" in scenario.enter
    record = scenario.record()
    assert record["tasks"] == [{"task": "main", "status": "blocked", "phase": "ready",
                                "reason": "start_session_expired"}]
    # reason 取值顺序：会话失效优先于 queue_timeout；保队列标记与停滞诊断都保留。
    assert (record["queue_stalled"], record["queue_session_expired"]) == (True, True)
    assert (record["queue_requeues"], record["queue_requeue_failures"], record["clicks"]) == (0, 0, 0)
    assert scenario.driver.get_calls == [START_URL]          # 只读回页预检一次，零重排
    assert scenario.driver.clicks() == 1
    # 文件副作用：会话快照刷新为 signed_out（面板据此区分「需重新扫码」）。
    state = scenario.session_state()
    assert (state["status"], state["reused"], state["reason"]) == ("signed_out", False, None)
    assert state["checked_at"] == scenario.clock.strftime("%Y-%m-%dT%H:%M:%S%z")
    # K3：独立原因进白名单，NEXT_ACTION 交还登录任务，而不是被写成 queue_session_expired / login_unconfirmed。
    assert panel.next_action("start_session_expired")["task"] == "login"
    assert scenario.executors[0].last_enter["reason"] == "start_session_expired"


# ---------------------------------------------------------------- S8（队列失效 → 回页失败）

def test_s8_back_to_detail_failure_counts_independently(scenario: Scenario,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    """S8 回页失败支：requeue_back_* 原因进 last_enter，回页失败独立计数 1/2，收场原因仍为 queue_timeout。"""
    QueueScript(scenario.driver, fixed_until=310, dead_at=3500)
    scenario.driver.fail_get = True                          # 级 1 导航异常 → 级 2 新标签页导航也异常
    rc = scenario.run(capsys)
    assert rc == 3
    assert "[enter] 回页失败（requeue_back_newtab_failed），回页失败计数 1/2（不消耗点启动配额）" in scenario.enter
    assert "BLOCKED: 进游戏失败 phase=ready reason=queue_timeout" in scenario.enter
    record = scenario.record()
    assert (record["queue_requeue_failures"], record["queue_requeues"]) == (1, 0)
    assert (record["queue_stalled"], record["queue_session_expired"], record["clicks"]) == (True, True, 0)
    assert scenario.executors[0].last_enter["requeue_back_reason"] == "requeue_back_newtab_failed"
    assert scenario.driver.get_calls == [START_URL, START_URL]
    assert scenario.driver.new_windows == ["tab"]
    assert scenario.driver.clicks() == 1

"""进游戏闸（阶段 2b-2b）：enter_game 家族。

方法体从 `app/engine/start_cloud.py` 的 `StartCloudController` 逐字搬入（结构不变）。
宿主（StartCloudController）保留同名委托壳并 mixin 本类，parity 方法面不变。
本模块只依赖 L1（browser.page 常量）与 L2（queue/start_auth 纯函数），不 import
`engine.start_cloud`（否则 L3→L4 反向依赖，违反 check_layering L-6）。
"""
from __future__ import annotations

import time
from typing import Any

from engine.browser.page import GAME_ENTRY_URL, START_URL
from engine.queue import state_machine as queue_sm
from engine.queue.text import button_diag_summary
from engine.start_auth.qr_geometry import rect_center


class EnterGameGate:
    """进游戏混入：定位/点击「启动游戏」、切窗、等画面就绪、排队等待。

    依赖宿主提供的实例属性与类体常量：
    driver、last_enter、login_state、queue_* / requeue_* 计数、_detail_handle、
    logincallback、_log、以及 ENTER_BUTTON_JS / QUEUE_TEXT_JS / CANVAS_READY_JS /
    WINDOW_DUMP_JS / ENTER_DIAG_JS / HIT_TEST_JS / STALL_* / _TARGET_FAILURES。
    """

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 3600) -> bool:
        """登录后真实点击「启动游戏」→ 等 /game/ 窗口 → 等 video/canvas 就绪。

        0.1.17 修复（真机实证，0.1.16 是假成功）：
        - 0.1.16 用 JS .click() 点「启动游戏」不触发跳转（10s+ URL 仍是 gamedetail）；
        - 随即 _canvas_ready() 命中详情页横幅 canvas → 假 True，采集/runner 全部采错画面。
        本版：JS 只负责定位按钮 rect（getBoundingClientRect，不在首屏先 scrollIntoView），
        实际点击走 CDP Input.dispatchMouseEvent（mousePressed+mouseReleased 打在按钮中心）；
        进游戏页以「新窗口 handle 差集 + URL 含 /game/」判定（兼容同标签跳转），切过去后
        不再回旧窗口；画面就绪仅在 /game/ 窗口判定；排队时每 ~30s 打位次日志。

        两段语义：timeout=进游戏页（拿到 /game/ 窗口，秒级）；ready_timeout=画面就绪
        （排队可能数十分钟，默认 3600s）。超时区分原因：
        last_enter["reason"] = "queue_timeout"（排队未轮到，带最后位次）/ "ready_timeout"。

        0.1.28（架构师附条件签署）：排队**位次停滞**才自动重排，不是「超时即重排」。
        - 判据：连续 STALL_SAMPLES 次采样（每 30s，约 5 分钟）位次不变且仍 >1，
          且**至少取到过一次有效位次**（position 恒 null 时不得据此重排，只能等上限）。
        - 重排：整轮最多 requeue_limit（默认 2）次；每次重排必须重新走满停滞判据，
          不得连点。重排只重新点一次「启动游戏」（同一按钮、同一命中自检、同一路径），
          不重开浏览器、不清 profile、不动登录态。
        - 上限超时：仍在排队（有排队信息）→ queue_timeout（外部限制）；
          无排队信息 → ready_timeout（异常）。

        返回后调用方必须立刻开始动作——游戏长时间不操作会被踢出（真机实测）。
        """
        if not self.driver:
            self.last_enter = {"phase": "pre_click", "reason": "no_driver", "ok": False, "queue": None}
            self._log("[enter] 浏览器未启动，无法进游戏")
            return False
        self.last_enter = {"phase": "pre_click", "reason": "pending", "ok": False, "queue": None}
        handles_before = set(self._safe_handles())
        if not handles_before:
            self.last_enter['reason'] = 'window_probe_failed'
            return False
        try:
            detail_handle = self.driver.current_window_handle
        except Exception:  # noqa: BLE001
            detail_handle = None
        self._detail_handle = detail_handle
        if not self._login_ready_for_action():
            self.last_enter['reason'] = self.login_block or 'login_unconfirmed'
            return False
        # 0.1.29：整轮共享的等待截止时间（重排失败后按**剩余预算**继续等，不立刻判死）。
        # 0.1.30：本轮是否处于「会话快照显示已退出、但队列仍活」的保队列状态。
        self.queue_session_expired = False
        round_deadline = time.monotonic() + ready_timeout
        while True:
            if not self._launch_once(timeout, handles_before, detail_handle):
                # 0.1.30：按失败类别分流——
                # 会话级事实（start_session_expired / security_check）立即收场；
                # 只有「重排/回页场景」（queue_requeues > 0 或 queue_requeue_failures > 0）
                # 的导航/按钮类失败才按剩余预算继续等；首次启动 no_button 等失败
                # 须立即收场（tests/test_enter_retry_018.py 钉死 fast-fail 语义）。
                reason = self.last_enter.get("reason") if self.last_enter else None
                if reason in ('start_session_expired', 'security_check',
                              'login_probe_failed', 'oauth_security_probe_failed'):
                    return False
                if not (self.queue_requeues or self.queue_requeue_failures or self.queue_stalled):
                    return False
            remaining = round_deadline - time.monotonic()
            if remaining <= 0:
                state, queue = 'timeout', None
            else:
                state, queue = self._wait_ready(remaining)
            if state == 'ready':
                return True
            if state == 'blocked':
                # 安全验证/异常：原因已写入 last_enter（security_check 等），不得覆盖。
                return False
            if state == 'stalled':
                # 0.1.30（架构师签署）：重排触发器从「位次停滞」改为「确认队列已失效」。
                # 位次停滞只降级为诊断字段，不再触发回页重排（回页本身会主动放弃队列，
                # 且真机 2026-12-26 16:26 证明回页会触发 signed_out 快照）。
                self.queue_stalled = True
                self.queue_session_expired = True
                self._log(
                    "[enter] 排队位次停滞：第 %s 位，连续 %d 次采样未变（间隔 %ds，累计 %ds）；"
                    "按 0.1.30 口径保队列继续等，不回页重排"
                    % (self.queue_position, self.STALL_SAMPLES,
                       self.STALL_INTERVAL, self.STALL_SECONDS))
                # 保队列：直接在本窗口继续按剩余预算等待，不再走 _launch_once 点启动。
                remaining = round_deadline - time.monotonic()
                if remaining <= 0:
                    return False
                state2, queue2 = self._wait_ready(remaining)
                if state2 == 'ready':
                    return True
                if state2 == 'blocked':
                    return False
                # 到预算上限后按「队列失效」路径做会话预检（A/B 分流）。
                if self._queue_still_alive():
                    self.queue_session_expired = True
                    self.last_enter["reason"] = "queue_timeout"
                    return False
                pre = self._check_session_before_requeue(detail_handle)
                if pre == 'session_expired':
                    return False
                self.last_enter["reason"] = "queue_timeout" if queue2 else "ready_timeout"
                return False
            # 走到这里是上限超时
            # 0.1.30：队列失效路径先判 A（队列仍活 → 保队列不回页），
            # 否则详情页只读会话预检 → B（start_session_expired）或可重排。
            pre = self._check_session_before_requeue(detail_handle)
            if pre == 'session_expired':
                return False
            if queue:
                self.last_enter["reason"] = "queue_timeout"
                self._log("[enter] 超时：排队未轮到（最后位次=%s，等待 %ds）" % (
                    queue.get("position"), self.queue_waited_s))
            else:
                self.last_enter["reason"] = "ready_timeout"
                self._log("[enter] 超时：无 video/canvas 且无排队文案（等待 %ds）" % self.queue_waited_s)
            return False

    def _launch_once(self, timeout: int, handles_before: set[str],
                     detail_handle: str | None) -> bool:
        """点一次「启动游戏」并等到 /game/ 窗口（0.1.17 原 enter_game 的前两段）。"""
        if self._on_game_page():
            # 重入/同标签跳转：已在游戏页，直接等画面（不再点击、不再切窗口）
            self.last_enter["reason"] = "already_on_game"
            self._log('[enter] 已在游戏页，直接等画面就绪')
            return True
        # 0.1.18：登录后先在游戏详情页（登录可能重渲染/跳 home），再轮询按钮。
        if not self._ensure_detail_page():
            self.last_enter['reason'] = 'navigation_failed'
            return False
        if not self._login_ready_for_action():
            self.last_enter['reason'] = self.login_block or 'login_unconfirmed'
            return False
        rect = self._poll_enter_button(timeout)
        if self.login_block:
            self.last_enter.update(phase='pre_click', reason=self.login_block)
            return False
        if rect is None:
            self.last_enter["reason"] = "no_button"
            diag = self._evaluate(self.ENTER_DIAG_JS)
            if isinstance(diag, dict):
                ready, candidates = button_diag_summary(diag)
                self._log("[enter] 超时未找到「启动游戏/进入游戏」按钮：ready=%s 候选=%d" % (
                    ready, candidates))
            else:
                self._log("[enter] 超时未找到「启动游戏/进入游戏」按钮（页面诊断求值失败）")
            return False
        self._log('[enter] 启动控件存在，轮询次数=%d' % self._enter_polls)
        point = self._launch_point(rect)
        if point is None:
            reason = self.login_block or 'blocked_by_overlay'
            self.last_enter.update(phase='pre_click', reason=reason)
            self._log('[enter] 点击前拦截：%s，未点击启动游戏' % reason)
            return False
        cx, cy = point
        self.last_enter['phase'] = 'dispatch'
        try:
            self._dispatch_click(cx, cy)
        except Exception:  # noqa: BLE001 - CDP 调用失败直接放弃本轮
            self.last_enter["reason"] = "click_error"
            self._log('[enter] phase=dispatch reason=click_error')
            return False
        self.last_enter['phase'] = 'window'
        self._log('[enter] 命中自检通过，已派发启动点击')
        # 0.1.19：点击后等待窗口从 60s 提到 180s（排队可能先不跳转），
        # 期间每 15s 打一行进度（handles 数），失败前 dump 现场（不猜）。
        deadline = time.monotonic() + max(timeout, 180)
        last_report = 0.0
        while time.monotonic() < deadline:
            if self._switch_to_game_window(handles_before):
                return True
            if self.login_block:
                return False
            if time.monotonic() - last_report >= 15:
                waited = int(time.monotonic() - (deadline - max(timeout, 180)))
                self._log("[enter] 等待游戏窗口…已 %ds，handles=%d（点击后未跳转，继续等）" % (
                    waited, len(self._safe_handles())))
                last_report = time.monotonic()
            time.sleep(1)
        # 失败前必须 dump 现场：同标签排队 / 弹层 / 未知，细分原因。
        # 页内排队 → 继续等窗口（_dump_window_failure 内部处理，窗口出现返回 True）。
        return self._dump_window_failure(handles_before)

    def _launch_point(self, rect: list[int]) -> tuple[int, int] | None:
        """重渲染期间只观察；重取坐标后连续两次命中同一中心才允许一次点击。"""
        previous = None
        tried_close = False
        for attempt in range(13):
            if attempt:
                time.sleep(0.25)
                fresh = self._evaluate_rect(self.ENTER_BUTTON_JS)
                if self.login_block:
                    return None
                if not fresh:
                    previous = None
                    continue
                rect = fresh
            point = rect_center(rect)
            hit = self._hit_test(*point) or {}
            if hit.get('hit') in self._TARGET_FAILURES:
                self.login_block = hit['hit']
                return None
            if hit.get('hit') not in ('button', 'other'):
                self.login_block = 'hit_probe_failed'
                return None
            if hit.get('hit') == 'button':
                if point == previous:
                    return point
                previous = point
                continue
            previous = None
            if attempt in (0, 6, 12):
                tag = hit.get('tag')
                self._log('[enter] 命中自检失败，轮次=%d tag=%s full=%s fixed=%s modal=%s' % (
                    attempt + 1, tag if tag in ('DIV', 'IFRAME', 'SPAN', 'BUTTON') else 'unknown',
                    hit.get('full') is True, hit.get('fixed') is True, hit.get('modal') is True))
            if not tried_close and self._dialog_open():
                tried_close = True
                if not self.close_login_dialog():
                    return None
        return None

    def _poll_enter_button(self, timeout: int) -> list[int] | None:
        """0.1.18：按钮定位加重试——每秒轮询至 timeout（SPA 登录后重渲染晚，
        fast-fail 一次都不等 → no_button 假阴性，真机 15:41/15:49 复现）。"""
        self._enter_polls = 0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._enter_polls += 1
            rect = self._evaluate_rect(self.ENTER_BUTTON_JS)
            if rect is not None or self.login_block:
                return rect
            if self._enter_polls % 5 == 1:  # 每 5 次（~5s）记一行，不刷屏
                self._log("[enter] 等待「启动游戏」按钮…（第 %d 次）" % self._enter_polls)
            time.sleep(1)
        return None

    def _ensure_detail_page(self) -> bool:
        """0.1.18：登录放行后确保当前在游戏详情页（登录可能重渲染/跳到 home）。"""
        try:
            url = self.driver.current_url or ""
        except Exception:  # noqa: BLE001
            return False
        if url.split('?')[0].split('#')[0] == START_URL:
            return True
        self._log("[enter] 登录后不在游戏详情页，返回 START 详情页")
        try:
            self.driver.get(START_URL)
        except Exception:  # noqa: BLE001
            return False
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if self.driver.execute_script("return document.readyState;") == "complete":
                    return self.driver.current_url.split('?')[0].split('#')[0] == START_URL
            except Exception:  # noqa: BLE001
                return False
            time.sleep(0.5)
        return False

    def _dispatch_click(self, x: int, y: int) -> None:
        """CDP 真实鼠标事件（与 StartCloudExecutor.click 同款）打在视口坐标。

        0.1.16 用 JS .click() 不触发跳转（真机实证）；真实 mousePressed/mouseReleased
        会开新 tab 进游戏（真机实证，同一浏览器同一坐标）。
        """
        for kind in ("mousePressed", "mouseReleased"):
            self.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                "type": kind,
                "x": int(x),
                "y": int(y),
                "button": "left",
                "clickCount": 1,
            })

    def _hit_test(self, x: int, y: int) -> dict[str, Any] | None:
        """elementFromPoint 命中自检：确认 (x, y) 落在「启动游戏」按钮或其子节点上。

        返回 {"hit": "button", ...} 表示命中按钮；{"hit": "other", ...} 表示被遮罩/其它元素
        挡住；None 表示求值失败（停止点击，报 hit_probe_failed）。
        """
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(self.HIT_TEST_JS, int(x), int(y))
        except Exception:  # noqa: BLE001 - 求值失败按未命中处理
            return None
        if isinstance(value, dict) and value.get("hit"):
            return value
        return None

    def _switch_to_game_window(self, handles_before: set[str]) -> bool:
        """进游戏页判定：以 URL 含 /game/ 为主，handle 差集为辅。

        - 同标签跳转（当前窗口 URL 已变 /game/）→ True（不切窗口）；
        - 新开 tab：只在 handle 差集里找 URL 含 /game/ 的新窗口并切过去；
          切过去后不再回旧窗口（后续 content_rect/frame_provider 都取新窗口）。
        """
        if not self._safe_page('window_probe_failed'):
            return False
        if self._on_game_page():
            return True
        handles = self._safe_handles()
        if not handles:
            self.login_block = self.last_enter['reason'] = 'window_probe_failed'
            return False
        try:
            original = getattr(self.driver, 'current_window_handle', None)
        except Exception:  # noqa: BLE001
            self.login_block = 'window_probe_failed'
            if self.last_enter is not None:
                self.last_enter['reason'] = self.login_block
            return False
        for h in handles:
            if h in handles_before:
                continue
            try:
                self.driver.switch_to.window(h)
            except Exception:  # noqa: BLE001
                self.login_block = self.last_enter['reason'] = 'window_probe_failed'
                return False
            if not self._safe_page('window_probe_failed'):
                return False
            if self._on_game_page():
                self._log('[enter] 已切到游戏窗口（新 tab）')
                return True
            # 空白页加载期间仍回到详情页检查安全提示，避免旧窗口被漏检。
            if original is not None:
                try:
                    self.driver.switch_to.window(original)
                except Exception:  # noqa: BLE001
                    self.login_block = self.last_enter['reason'] = 'window_probe_failed'
                    return False
                if not self._safe_page('window_probe_failed'):
                    return False
        return False

    def _wait_window_extended(self, handles_before: set[str]) -> bool:
        """同标签页内排队时继续等窗口（到 ready_timeout）；窗口出现返回 True。"""
        deadline = time.monotonic() + 1800
        last_report = 0.0
        while time.monotonic() < deadline:
            if self._switch_to_game_window(handles_before):
                return True
            if self.login_block:
                return False
            if time.monotonic() - last_report >= 30:
                waited = int(time.monotonic() - (deadline - 1800))
                self._log("[enter] 页内排队等待窗口…已 %ds，handles=%d" % (waited, len(self._safe_handles())))
                last_report = time.monotonic()
            time.sleep(1)
        if not self._safe_page('window_probe_failed'):
            return False
        self.last_enter["reason"] = "queue_timeout"
        self._log("[enter] 页内排队超时（1800s 未开窗口）")
        return False

    def _dump_window_failure(self, handles_before: set[str]) -> bool:
        """同标签排队才继续等；页面原文和 URL 不进入诊断。"""
        diag = self._evaluate(self.WINDOW_DUMP_JS)
        if diag == 'security_check':
            self.login_block = self.last_enter['reason'] = 'security_check'
            return False
        if not isinstance(diag, dict) or type(diag.get('modals')) is not int:
            self.last_enter['reason'] = 'window_probe_failed'
            return False
        ready = diag.get('ready')
        self._log('[enter] start=%s ready=%s handles=%d modals=%d' % (
            diag.get('start') is True, ready if ready in ('loading','interactive','complete') else '?',
            len(self._safe_handles()), diag['modals']))
        if diag.get('queued') is True:
            self.last_enter["reason"] = "queued_in_page"
            self._log('[enter] 按同标签排队继续等窗口')
            return self._wait_window_extended(handles_before)
        self.last_enter['reason'] = 'no_window_with_modal' if diag['modals'] else 'no_window_unknown'
        return False

    def _safe_handles(self) -> list[str]:
        if not self.driver:
            return []
        try:
            return list(self.driver.window_handles)
        except Exception:  # noqa: BLE001
            return []

    def _on_game_page(self) -> bool:
        """当前窗口是否已是 /game/ 游戏页（进游戏页判据，兼容同标签跳转）。"""
        if not self.driver:
            return False
        try:
            return (self.driver.current_url or '').split('?')[0].split('#')[0] == GAME_ENTRY_URL
        except Exception:  # noqa: BLE001 - 取 URL 失败按未进游戏处理
            return False

    def _wait_ready(self, ready_timeout: int) -> tuple[str, dict[str, Any] | None]:
        """0.1.28：等画面就绪；返回 ('ready'|'stalled'|'blocked'|'timeout', queue)。

        停滞判据（架构师签署 + 真机补充事实 2026-12-25 18:00）：
        - 「位次不变」：连续 STALL_SAMPLES 次采样（每 30s）位次不变且仍 >1；
        - 「位次消失」：**曾经**取到过有效位次，随后连续 STALL_SAMPLES 次采样都取不到
          → 视为停滞（可重排）。真机事实：第 2 轮排队走到第 2 位后位次读不到，
          日志从「第 2 位」变成「未取到位次」，最终 queue_timeout 收场。
        - 「全程从未取到有效位次」（position 恒 null）→ **不得据此重排**，只能等上限
          （架构师明确要求，避免盲点「启动游戏」）。
        """
        self.last_enter = {"phase": "ready", "reason": "pending", "ok": False, "queue": None}
        queue: dict[str, Any] | None = None
        started = time.monotonic()
        deadline = started + ready_timeout
        # 0.1.29：采样节流在纯状态机内（每次 _wait_ready 新建，采样状态归零是基线行为）。
        tracker = queue_sm.QueueTracker(started, interval_s=self.STALL_INTERVAL,
                                        samples=self.STALL_SAMPLES)
        while time.monotonic() < deadline:
            if not self._safe_page('ready_probe_failed'):
                # 被安全验证/异常阻断：原因已由 _safe_page 写入 last_enter，不得被超时覆盖。
                return 'blocked', queue
            if self._canvas_ready():
                self.last_enter.update(ok=True, reason="canvas_ready", queue=queue)
                self._log("[enter] 游戏画面就绪（video/canvas，等待 %ds）" % int(time.monotonic() - started))
                return 'ready', queue
            if self.login_block:
                self.last_enter['reason'] = self.login_block
                return 'blocked', queue
            now = time.monotonic()
            # 0.1.29：安全快检与画面就绪仍每轮都做；只有**位次采样**受 30s 节流。
            # 超时出口留给 while 条件 + 循环外 _notify_progress：门面不传剩余预算（remaining_s=None，不判 TIMEOUT）。
            result = tracker.tick(now, sample=self._queue_state)
            self.queue_waited_s = result.queue_waited_s
            if result.sampled and self.login_block:
                self.last_enter['reason'] = self.login_block
                return 'blocked', queue
            if result.queue is not None:
                queue = result.queue
                self.last_enter["queue"] = result.queue
                self.queue_position = result.queue_position
            if result.stalled:
                self.queue_stalled = True
            for event in result.events:
                if isinstance(event, queue_sm.LogStalled):
                    if event.kind == 'unchanged':
                        self._log(
                            "[enter] 排队位次停滞：第 %d 位，连续 %d 次采样未变（间隔 %ds，累计 %ds）"
                            % (event.position, event.count, self.STALL_INTERVAL,
                               event.count * self.STALL_INTERVAL))
                    else:
                        self._log(
                            "[enter] 排队位次消失：曾取到过有效位次，连续 %d 次取不到，"
                            "视为停滞（间隔 %ds，累计 %ds）"
                            % (event.count, self.STALL_INTERVAL,
                               event.count * self.STALL_INTERVAL))
                elif isinstance(event, queue_sm.LogProgress):
                    if event.position is not None:
                        self._log("[enter] 排队中：第 %d 位（已等待 %ds）" % (event.position, event.waited))
                    elif event.has_queue:
                        self._log("[enter] 排队中（未取到位次，已等待 %ds）" % event.waited)
                else:
                    self._notify_progress()
            if result.decision is queue_sm.Decision.STALLED:
                return 'stalled', queue
            time.sleep(1)
        self._notify_progress()
        return 'timeout', queue

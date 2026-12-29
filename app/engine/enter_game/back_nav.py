"""回页与队列状态（阶段 2b-2b）：`_back_to_detail_page` 家族。

方法体从 `app/engine/start_cloud.py` 的 `StartCloudController` 逐字搬入（结构不变）。
宿主保留同名委托壳并 mixin 本类；本模块只依赖 L1/L2（不 import `engine.start_cloud`）。
"""
from __future__ import annotations

import time
from typing import Any

from engine.browser.page import START_URL
from engine.queue.text import canvas_state, is_detail_url, queue_position


class BackNavGate:
    """回页混入：三级兜底回详情页、会话预检、队列状态与画面就绪判定。"""

    def _back_to_detail_page(self, detail_handle: str | None) -> tuple[bool, str | None]:
        """0.1.29 重排前回到 START 详情页（三级兜底）。

        0.1.28 缺陷（真机 21:10）：以 `_on_game_page()` 为导航前提，而云游戏排队页
        不是 /game/ 页 → 条件恒不成立 → 根本不导航；URL 又要求严格相等 →
        30 秒后必然失败并整轮判死（queue_requeue_failed）。

        0.1.29 三级：
        - 级 1：切回原窗口 → **无条件** driver.get(START_URL) → 等 readyState=complete
          且 **pathname 含 gamedetail/700724**（允许 query/hash 差异，不放宽到任意域）；
        - 级 2：原窗口不可用/导航失败 → switch_to.new_window('tab') 新开标签页打开
          START_URL，新句柄记为本轮详情句柄（selenium>=4.20 自带，不引入新依赖）；
        - 级 3：**不强制回页**，在当前窗口直接找「启动游戏」按钮（命中自检须通过）。

        返回 (成功, 失败原因枚举)；失败原因记固定枚举，不静默吞异常。
        """
        reason: str | None = None
        if detail_handle:
            try:
                self.driver.switch_to.window(detail_handle)
            except Exception:  # noqa: BLE001
                reason = 'requeue_back_switch_failed'
        if reason is None:
            try:
                self.driver.get(START_URL)
            except Exception:  # noqa: BLE001
                reason = 'requeue_back_nav_failed'
        if reason is None:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    if self.driver.execute_script("return document.readyState;") == "complete":
                        url = self.driver.current_url or ""
                        if is_detail_url(url):
                            return True, None
                        reason = 'requeue_back_not_detail'
                        break
                except Exception:  # noqa: BLE001
                    reason = 'requeue_back_probe_failed'
                    break
                time.sleep(0.5)
        # 级 2：新开标签页直接打开详情页。
        try:
            self.driver.switch_to.new_window('tab')
            self.driver.get(START_URL)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    if self.driver.execute_script("return document.readyState;") == "complete":
                        url = self.driver.current_url or ""
                        if is_detail_url(url):
                            try:
                                self._detail_handle = self.driver.current_window_handle
                            except Exception:  # noqa: BLE001
                                pass
                            return True, None
                except Exception:  # noqa: BLE001
                    reason = 'requeue_back_newtab_probe_failed'
                    break
                time.sleep(0.5)
            else:
                reason = reason or 'requeue_back_newtab_not_detail'
        except Exception:  # noqa: BLE001
            reason = 'requeue_back_newtab_failed'
        return False, reason

    def _check_session_before_requeue(self, detail_handle: str | None) -> str:
        """0.1.30：队列失效后、回页重排前的只读会话预检（A/B 分流）。

        只在详情页/回页前调用一次只读 login_ok()；排队 30s 节拍绝不调本方法
        （在 /game/ 窗口调 LOGIN_OK_JS 会恒返回 login_unconfirmed 并污染 session 快照）。
        返回 'session_expired'（B：须重新扫码）或 'clear'（可重排）。
        """
        ok, back_reason = self._back_to_detail_page(detail_handle)
        if not ok:
            self.queue_requeue_failures += 1
            self.last_enter["requeue_back_reason"] = back_reason
            self._log("[enter] 回页失败（%s），回页失败计数 %d/%d（不消耗点启动配额）" % (
                back_reason or 'unknown', self.queue_requeue_failures,
                self.requeue_failure_limit))
            return 'back_failed'
        self._detail_handle = self._detail_handle or detail_handle
        if not self._login_ready_for_action():
            reason = self.last_enter.get('reason') if self.last_enter else None
            if reason == 'start_session_expired' or self.login_state == 'signed_out':
                self.last_enter['reason'] = 'start_session_expired'
                self.queue_session_expired = True
                self._log("[enter] 队列已失效且 START 会话已退出，交还第一道门重新登录")
                return 'session_expired'
        return 'clear'

    def _queue_still_alive(self) -> bool:
        """0.1.30 方案 A 三条件：/game/ 窗口 + 有排队文案 + 无画面。三项同时成立才算队列仍活。"""
        try:
            return (self._on_game_page()
                    and self._queue_state() is not None
                    and not self._canvas_ready())
        except Exception:  # noqa: BLE001
            return False

    def _canvas_ready(self) -> bool:
        """画面就绪判定：只在 /game/ 窗口有效（0.1.17 消灭详情页 canvas 假阳性）。

        详情页自带 canvas（横幅/预览），0.1.16 在此直接返回 True → 假成功；
        本版先断言当前窗口 URL 含 /game/，再要求 video.videoWidth>0 或 canvas 尺寸>0。
        """
        if not self.driver:
            return False
        if not self._on_game_page():
            return False
        try:
            state = self.driver.execute_script(self.CANVAS_READY_JS)
        except Exception:  # noqa: BLE001
            state = None
        block = canvas_state(state)
        if block:
            self.login_block = block
        return state is True

    def _queue_state(self) -> dict[str, Any] | None:
        """排队状态：无排队/等候文案返回 None；有则带 position（第 N 位，可能为 null）。"""
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(self.QUEUE_TEXT_JS)
        except Exception:  # noqa: BLE001
            self.login_block = 'ready_probe_failed'
            return None
        if value == 'security_check':
            self.login_block = 'security_check'
            return None
        return queue_position(value)

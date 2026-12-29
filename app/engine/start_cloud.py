"""火影 START 云游戏协议层（L1 批 1，适配自基座壳壳引擎框架，只借机制不抄绕过逻辑）。

把上游游戏云游戏协议层（上游 module/game/cloud.py 的 CloudGameController）换成火影 START：

- 游戏入口：START 网页版 webpc `game_id=700724`（start.qq.com/webgame/gamedetail/700724）；
- 登录：START 登录弹层 `.login-btn` → QQ OAuth graph.qq.com iframe（旧 spike qrrefresh_probe
  已验证的路径）→ 二维码只写 **DATA/private/（0700）**（panel.py 已改读 private，取证红线）；
- 扫码人工完成：只出码 + 轮询登录态，不自动登录、不点确认；
- 进游戏：登录后 CDP 真实鼠标点击「启动游戏」（JS .click() 不触发跳转，0.1.16 假成功
  实证）→ 等 /game/ 新窗口/tab（或同标签跳转）→ 等 video/canvas 就绪
  （start.qq.com/game/arm-game/；排队可能数十分钟，每 ~30s 打位次，超时区分「排队未轮到」）；
- profile 复用旧方案 private/profiles/s2-webpc-6（run6 登录态，若在可免重扫）。

安全红线（比上游更严）：**不注入** `--disable-blink-features=AutomationControlled` 等任何
绕过/stealth 参数（上游 cloud.py 有，必须剔除）；浏览器参数经 `assert_no_bypass` 校验。

CI 无真实浏览器：本模块真机验证在装机后（阶段 4）；单测覆盖常量/参数白名单/路径红线/逻辑。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from engine.audit.log import format_log_line
from engine.audit.reasons import TARGET_FAILURES
from engine.queue import state_machine as queue_sm
from engine.queue.text import (button_diag_summary, canvas_state, diag_summary,
                             is_detail_url, queue_position)
from engine.enter_game.back_nav import BackNavGate  # 阶段 2b-2b：回页/队列状态
from engine.enter_game.launch import EnterGameGate  # 阶段 2b-2b：进游戏家族
from engine.browser.page import (  # 阶段 2b-2a：浏览器生命周期与安全参数
    LaunchGate,
    BROWSER_ENV,
    BROWSER_FLAGS,
    ENGINE_MARKER,
    FORBIDDEN_MARKERS,
    ForbiddenFlagError,
    GAME_ENTRY_URL,
    GAME_PATH,
    PROFILE_ENV,
    START_URL,
    assert_no_bypass,
    resolve_browser,
    _pick_free_port,
)
from engine.start_auth import probes, session_state
from engine.start_auth.controller import LoginGate
from engine.start_auth.qr_files import (QR_VALID_SUFFIX, invalidate_qr_file,
                                        qr_valid_marker)
from engine.start_auth.qr_geometry import offset_into_frame, parse_rect, rect_center, valid_rect_list
from engine.start_auth.session_state import (build_session_snapshot, load_cookies,
                                            marker_payload, qr_valid_marker,
                                            save_cookies, session_status)

class StartCloudController(LaunchGate, EnterGameGate, BackNavGate):
    """START 云游戏控制器（火影协议层）：起浏览器、出码、轮询登录、进游戏、抓帧。

    QR 落点：由外部传入（面板 QR_FILE = DATA/private/qrcode_login.png，0700）；
    本类绝不写 LOGS/ 或任何日志目录（取证红线）。
    阶段 2b-2a：browser_args / launch / relaunch 方法体已搬入 LaunchGate（L1）；
    此处保留同签名委托壳，parity 方法面不变。
    """

    def __init__(self, *, data_dir: Path, qr_file: Path, browser: str | None = None,
                 profile_dir: Path | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.qr_file = Path(qr_file)
        self.browser = browser or resolve_browser()
        self.profile_dir = Path(profile_dir) if profile_dir is not None else Path(
            os.environ.get(PROFILE_ENV, self.data_dir / "browser" / "profile"))
        self.debug_port = _pick_free_port()
        self.driver: Any = None  # selenium WebDriver，懒加载
        self._launched = False
        self._login_miss = 0  # 0.1.13：连续未命中登录按钮计数（~20s 后 dump 页面诊断）
        # 0.1.17：enter_game 诊断（phase/reason/queue/ok），供调用方区分「排队未轮到」等失败
        self.last_enter: dict[str, Any] | None = None
        self._login_block: str | None = None
        self._dialog_root: Any = None
        self.login_state = 'unknown'
        # 0.1.28：码过期观测（qr_expired=True 表示本轮见过过期层；
        # qr_refresh_clicked=True 表示已点过一次刷新控件，整轮只点一次）。
        self.qr_expired = False
        self.qr_refresh_clicked = False
        # 0.1.28：排队诊断（位次/累计等待/重排次数/是否停滞）。
        self.queue_position: int | None = None
        self.queue_waited_s = 0
        self.queue_requeues = 0
        self.queue_stalled = False
        # 0.1.29：计数口径（架构师裁定）——
        #   「点启动游戏的总次数 ≤2」= queue_requeues（停滞重排）+ 就地重排次数，合计 ≤2；
        #   queue_requeue_failures（回页失败）**独立计数、上限 2**，不消耗点启动配额
        #   （回页不点启动、无云端压力；两者不是共享预算）。
        self.queue_requeue_failures = 0
        self.requeue_limit = 2
        self.requeue_failure_limit = 2
        self._detail_handle: str | None = None
        # 0.1.30：会话快照显示已退出但队列仍活（保队列优先，不回页不重排）。
        self.queue_session_expired = False
        self.progress_callback: Any = None
        # 本轮进闸时是否已登录（复用既有会话）；由 executor 在确认后置真并刷新快照。
        self.login_reused = False
        # 诊断日志：每行带时间戳，只记步骤/存在性/域名（G4 红线：不记 URL/token/码值）
        self._log = log or (lambda msg: print(
            format_log_line(msg, time.strftime("%H:%M:%S")), flush=True))

    # ---- 登录闸（委托 engine.start_auth.controller.LoginGate）----
    # 阶段 2a：登录闸方法体已搬入 LoginGate；此处保留同签名门面，逐字节等价。

    @property
    def login_block(self) -> str | None:
        return LoginGate.login_block.fget(self)

    @login_block.setter
    def login_block(self, value: str | None) -> None:
        """任何阻断原因都立即作废旧码，不等下一轮轮询。"""
        LoginGate.login_block.fset(self, value)

    def invalidate_qr(self) -> bool:
        return LoginGate.invalidate_qr(self)

    def _notify_progress(self) -> None:
        """0.1.28：进度回调（排队阶段就地更新运行记录）。"""
        LoginGate._notify_progress(self)

    def ensure_login_dialog(self) -> bool:
        return LoginGate.ensure_login_dialog(self)

    def _dialog_open(self) -> bool:
        """OAuth iframe 是否已开（幂等判定：QR_IFRAME_JS 命中 4 元 rect 即已开）。"""
        return LoginGate._dialog_open(self)

    def _remember_dialog_root(self, frame: Any) -> None:
        LoginGate._remember_dialog_root(self, frame)

    def _oauth_guard(self) -> bool:
        return LoginGate._oauth_guard(self)

    def close_login_dialog(self) -> bool:
        return LoginGate.close_login_dialog(self)

    def refresh_expired_qr(self) -> bool:
        return LoginGate.refresh_expired_qr(self)

    def extract_qr(self) -> bytes | None:
        return LoginGate.extract_qr(self)

    @staticmethod
    def _qr_rect(value):
        return LoginGate._qr_rect(value)

    def check_oauth_status(self):
        return LoginGate.check_oauth_status(self)

    def _qr_clip(self, *, security_only=False):
        return LoginGate._qr_clip(self, security_only=security_only)

    def save_qr(self, png: bytes) -> None:
        """写出二维码到 DATA/private/（0700）并落有效标记。"""
        return LoginGate.save_qr(self, png)

    def login_ok(self) -> bool:
        return LoginGate.login_ok(self)

    def _record_session_state(self, state) -> None:
        LoginGate._record_session_state(self, state)

    def note_login_reused(self) -> None:
        LoginGate.note_login_reused(self)

    def login_pending(self) -> bool:
        return LoginGate.login_pending(self)

    def _safe_page(self, failure: str, *, oauth: bool = False) -> bool:
        return LoginGate._safe_page(self, failure, oauth=oauth)


    def _qr_clip_attempt(self, *, security_only=False):
        return LoginGate._qr_clip_attempt(self, security_only=security_only)

    def _login_ready_for_action(self) -> bool:
        return LoginGate._login_ready_for_action(self)






    # ---- 浏览器 ----

    def browser_args(self, *, headless: bool = True) -> list[str]:
        """安全参数：白名单 + 引擎标记 + 调试端口 + profile（面板靠它抓帧）。"""
        return LaunchGate.browser_args(self, headless=headless)

    def launch(self, *, headless: bool = True) -> None:
        """委托 LaunchGate.launch（阶段 2b-2a：方法体已搬入 browser.page）。"""
        LaunchGate.launch(self, headless=headless)

    def driver_alive(self) -> bool:
        """浏览器连接是否存活（死连接不再每 2 秒假报「未找到登录按钮」）。"""
        if self.driver is None:
            return False
        try:
            self.driver.execute_script("return 1;")
            return True
        except Exception:  # noqa: BLE001 - 连接失效/进程退出
            return False

    def relaunch(self, *, headless: bool = True) -> bool:
        """浏览器进程退出后重启（0.1.13：避免对死连接无限轮询刷屏）。"""
        return LaunchGate.relaunch(self, headless=headless)

    # ---- 登录与二维码 ----

    # 0.1.26：OAuth iframe 刚出现时内层框/码图可能尚未就绪，做有界等待再判失败。
    QR_READY_TIMEOUT = 6.0
    QR_READY_POLL = 0.4
    # 0.1.28：排队位次停滞判据——连续 STALL_SAMPLES 次采样位次不变且仍 >1 才判停滞。
    # 0.1.29（真机 21:09 缺陷）：采样必须**真正按 STALL_INTERVAL 节流**——0.1.28 把计数
    # 累加放在每秒主循环里（last_report 只管日志），导致 14 秒就攒够 10 次误判停滞。
    # 现在只有距上次**有效采样** ≥ STALL_INTERVAL 才采样并累加计数。
    STALL_INTERVAL = queue_sm.STALL_INTERVAL_S   # 单一来源：engine.queue.state_machine
    STALL_SAMPLES = queue_sm.STALL_SAMPLES       # 单一来源：engine.queue.state_machine
    # 停滞判定时长**由单一来源导出**（测试工程师 A3：不得两处各写一份）。
    STALL_SECONDS = STALL_INTERVAL * STALL_SAMPLES   # = 300s（5 分钟）

    # ---- JS 探针常量（阶段 1 搬入 start_auth/probes.py；类属性同名再导出，值/顺序/sha256 不变）----
    QR_IFRAME_JS = probes.QR_IFRAME_JS
    _GUARD_JS = probes._GUARD_JS
    SECURITY_JS = probes.SECURITY_JS
    OAUTH_SECURITY_JS = probes.OAUTH_SECURITY_JS
    _ENTRY_JS = probes._ENTRY_JS
    LOGIN_BUTTON_JS = probes.LOGIN_BUTTON_JS
    LOGIN_CLICK_JS = probes.LOGIN_CLICK_JS
    _ACCOUNT_JS = probes._ACCOUNT_JS
    LOGIN_OK_JS = probes.LOGIN_OK_JS
    LOGIN_PENDING_JS = probes.LOGIN_PENDING_JS
    QR_FRAME_JS = probes.QR_FRAME_JS
    QR_ELEMENT_JS = probes.QR_ELEMENT_JS
    QR_REFRESH_JS = probes.QR_REFRESH_JS
    QR_REFRESH_CLICK_JS = probes.QR_REFRESH_CLICK_JS
    QR_CLIP_JS = probes.QR_CLIP_JS
    PAGE_DIAG_JS = probes.PAGE_DIAG_JS


    # ---- 进游戏 ----

    # 0.1.17：「启动游戏」按钮定位（滚动到可见后取视口 rect）。
    # JS .click() 在 START 实测不触发跳转（0.1.16 假成功根因 1），只用来定位/滚动，
    # 实际点击走 CDP Input.dispatchMouseEvent（与 StartCloudExecutor.click 同款）。
    # 0.1.18：真机 DOM 实证——按钮是 DIV（launch-box/launch-btn-container-label 等，
    # 无 role=button），文本在最内层 DIV（launch-btn-text，88×30）；完整祖先链待真机复核。
    # 同文案不是身份证明。定位和命中共用同一详情页、登录态和唯一控件检查。
    _TARGET_JS = probes._TARGET_JS
    ENTER_BUTTON_JS = probes.ENTER_BUTTON_JS
    ENTER_DIAG_JS = probes.ENTER_DIAG_JS
    WINDOW_DUMP_JS = probes.WINDOW_DUMP_JS
    QUEUE_TEXT_JS = probes.QUEUE_TEXT_JS
    CANVAS_READY_JS = probes.CANVAS_READY_JS
    HIT_TEST_JS = probes.HIT_TEST_JS
    DIALOG_ROOT_JS = probes.DIALOG_ROOT_JS
    CLOSE_DIALOG_BTN_JS = probes.CLOSE_DIALOG_BTN_JS

    def _launch_point(self, rect: list[int]) -> tuple[int, int] | None:
        return EnterGameGate._launch_point(self, rect=rect)

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 3600) -> bool:
        return EnterGameGate.enter_game(self, timeout=timeout, ready_timeout=ready_timeout)

    def _queue_still_alive(self) -> bool:
        return BackNavGate._queue_still_alive(self)

    def _check_session_before_requeue(self, detail_handle: str | None) -> str:
        return BackNavGate._check_session_before_requeue(self, detail_handle=detail_handle)

    def _launch_once(self, timeout: int, handles_before: set[str],
                     detail_handle: str | None) -> bool:
        return EnterGameGate._launch_once(self, timeout=timeout, handles_before=handles_before, detail_handle=detail_handle)

    def _back_to_detail_page(self, detail_handle: str | None) -> tuple[bool, str | None]:
        return BackNavGate._back_to_detail_page(self, detail_handle=detail_handle)

    def _wait_ready(self, ready_timeout: int) -> tuple[str, dict[str, Any] | None]:
        return EnterGameGate._wait_ready(self, ready_timeout=ready_timeout)

    def _ensure_detail_page(self) -> bool:
        return EnterGameGate._ensure_detail_page(self)

    def _poll_enter_button(self, timeout: int) -> list[int] | None:
        return EnterGameGate._poll_enter_button(self, timeout=timeout)

    def _dump_window_failure(self, handles_before: set[str]) -> bool:
        return EnterGameGate._dump_window_failure(self, handles_before=handles_before)

    def _wait_window_extended(self, handles_before: set[str]) -> bool:
        return EnterGameGate._wait_window_extended(self, handles_before=handles_before)

    def _on_game_page(self) -> bool:
        return EnterGameGate._on_game_page(self)

    def _safe_handles(self) -> list[str]:
        return EnterGameGate._safe_handles(self)

    def _dispatch_click(self, x: int, y: int) -> None:
        return EnterGameGate._dispatch_click(self, x=x, y=y)

    def _hit_test(self, x: int, y: int) -> dict[str, Any] | None:
        return EnterGameGate._hit_test(self, x=x, y=y)

    def _switch_to_game_window(self, handles_before: set[str]) -> bool:
        return EnterGameGate._switch_to_game_window(self, handles_before=handles_before)

    def _queue_state(self) -> dict[str, Any] | None:
        return BackNavGate._queue_state(self)

    def _canvas_ready(self) -> bool:
        return BackNavGate._canvas_ready(self)

    # ---- 登录态持久化（profile 复用 s2-webpc-6 思路） ----

    def save_cookies(self) -> bool:
        return save_cookies(self.driver, self.profile_dir)

    def load_cookies(self) -> bool:
        return load_cookies(self.driver, self.profile_dir)

    # ---- 工具 ----

    def _evaluate(self, js: str, *args: object) -> object:
        """原始求值（返回列表/字典/纯值）；异常返回 None。"""
        return LoginGate._evaluate(self, js, *args)

    def _evaluate_bool(self, js: str) -> bool:
        return LoginGate._evaluate_bool(self, js)

    def _evaluate_rect(self, js: str) -> list[int] | None:
        return LoginGate._evaluate_rect(self, js)

    def _dump_page_diagnostics(self) -> None:
        """仅记录域名白名单与计数。"""
        LoginGate._dump_page_diagnostics(self)

    _TARGET_FAILURES = TARGET_FAILURES

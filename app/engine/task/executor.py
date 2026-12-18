"""真实执行器（0.1.7）：把 START 协议层（engine/start_cloud.py）接到 runner 执行器与 Detector。

- `NARUTO_EXECUTOR=1` 启用真实浏览器（生产）；缺省/CI 关 → 占位（红线安全，不拉浏览器）。
- 登录闸 `ensure_start_login()`：起浏览器进 START → 登录弹层出二维码写 **private/0700**
  （面板 /api/qrcode.png 读 QR_FILE 出图）→ 轮询登录态（扫码人工，不自动登录）→ 就绪。
- 帧：`frame_provider()` 供 RapidOcrDetector 裁剪 ROI；面板 /api/live 靠引擎
  `--naruto-daily-engine` 标记 + `--remote-debugging-port` 抓帧（start_cloud.py 已带）。
- 点击：CDP `Input.dispatchMouseEvent`（游戏 canvas 上 elementFromPoint 不可靠，走帧坐标）。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from engine.start_cloud import START_URL, StartCloudController
from engine.task.flow import ClickExecutor

EXECUTOR_ENV = "NARUTO_EXECUTOR"
SCAN_TIMEOUT_SECONDS = 300  # 用户扫码等待上限（单任务 10 分钟预算内）
QR_REFRESH_SECONDS = 90     # 0.1.14：QQ 登录码约 2 分钟过期，提前 ~30s 刷新保码可扫


class StartCloudExecutor(ClickExecutor):
    """真实执行器：懒起 StartCloudController，CDP 帧坐标点击 + 画面就绪判定。"""

    def __init__(
        self,
        *,
        data_dir: Path,
        qr_file: Path,
        browser: str | None = None,
        profile_dir: Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.qr_file = Path(qr_file)
        self.browser = browser
        # profile 复用：默认 data_dir/private/profiles/s2-webpc-6（0700；旧 spike 登录态可拷入该处）
        self.profile_dir = Path(profile_dir) if profile_dir is not None else Path(
            os.environ.get("NARUTO_PROFILE_DIR", self.data_dir / "private" / "profiles" / "s2-webpc-6"))
        self._controller: StartCloudController | None = None
        self._login_done = False
        self._qr_saved = False
        self._qr_saved_at: float | None = None
        self._log = lambda msg: print(
            "[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)

    def _ensure_controller(self) -> StartCloudController:
        if self._controller is None:
            ctl = StartCloudController(
                data_dir=self.data_dir, qr_file=self.qr_file,
                browser=self.browser, profile_dir=self.profile_dir,
            )
            ctl.launch(headless=True)
            self._controller = ctl
            return self._controller
        return self._controller

    # ---- ClickExecutor 契约 ----

    def ready(self) -> bool:
        if self._controller is None:
            return False
        try:
            return self._controller._canvas_ready()
        except Exception:  # noqa: BLE001 - 画面未就绪按 False 处理（不进点击）
            return False

    def click(self, x: int, y: int) -> None:
        ctl = self._ensure_controller()
        if ctl.driver is None:
            raise RuntimeError("浏览器未启动，禁止点击")
        params = {"type": "mousePressed", "x": int(x), "y": int(y), "button": "left", "clickCount": 1}
        ctl.driver.execute_cdp_cmd("Input.dispatchMouseEvent", params)
        ctl.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {**params, "type": "mouseReleased"})

    def content_rect(self) -> tuple[int, int, int, int]:
        ctl = self._ensure_controller()
        if ctl.driver is not None:
            try:
                value = ctl.driver.execute_script("return [window.innerWidth, window.innerHeight];")
                if isinstance(value, list) and len(value) == 2:
                    return 0, 0, int(value[0]), int(value[1])
            except Exception:  # noqa: BLE001
                pass
        return 0, 0, 1280, 520

    # ---- 帧 / 登录闸 ----

    def frame_provider(self):
        """供 RapidOcrDetector 取当前帧（CDP 整帧 PNG）。"""
        def _frame() -> bytes | None:
            ctl = self._controller
            if ctl is None or ctl.driver is None:
                return None
            try:
                return ctl.driver.get_screenshot_as_png()
            except Exception:  # noqa: BLE001
                return None
        return _frame

    def detector(self):
        """0.1.15 采集端：真机 OCR 检测器（frame_provider 注入），供 collect.py 用。"""
        from engine.task.detector import RapidOcrDetector  # noqa: PLC0415

        return RapidOcrDetector(frame_provider=self.frame_provider())

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        """0.1.17：进游戏桥接——真实点击「启动游戏」→ /game/ 窗口 → 画面就绪。

        0.1.16 假成功（真机实证）：JS .click() 不触发跳转、详情页 canvas 假阳性，
        导致 content_rect/frame_provider 仍是详情页画面——本版由 controller 改为
        CDP 真实鼠标点击 + URL/窗口判定 + 排队识别（详见 start_cloud.enter_game）。
        timeout=进游戏页（拿到 /game/ 窗口）；ready_timeout=画面就绪（排队可数十分钟，
        实测约 25min，默认 1800s）。失败原因可区分：见 last_enter["reason"]，
        "queue_timeout" = 排队未轮到。
        返回后调用方必须立刻开始动作（游戏长时间不操作会被踢出，真机实测）。
        """
        ctl = self._ensure_controller()
        return ctl.enter_game(timeout=timeout, ready_timeout=ready_timeout)

    @property
    def last_enter(self) -> dict[str, Any] | None:
        """最近一次 enter_game 诊断（controller.last_enter；未起控制器为 None）。"""
        ctl = self._controller
        if ctl is None:
            return None
        return getattr(ctl, "last_enter", None)

    def ensure_start_login(self, *, scan_timeout: int = SCAN_TIMEOUT_SECONDS) -> bool:
        """登录闸：起浏览器 → START → 出二维码（private/0700）→ 等扫码（人工）。

        返回 True=START 会话就绪（可继续三任务）；False=超时未登录（本轮 blocked）。

        0.1.19 必修（真机 2026-12-19 00:00 连跑 3 次全挂）：
        入口先判登录态——已登录绝不点「登录」按钮、绝不开弹层、绝不生成二维码
        （否则弹层+全屏遮罩挡住「启动游戏」，enter_game 点击打遮罩 → no_game_window）。
        放行前一律 close_login_dialog()：无论「本来已登录」还是「扫码成功」，
        弹层都必须清掉再返回，并把「弹层已关闭」写日志。
        """
        if self._login_done:
            return True
        ctl = self._ensure_controller()
        # 0.1.19：入口先判登录态（有会话 cookie 且页面已渲染出登录态 → 直接放行）
        if ctl.login_ok():
            ctl.close_login_dialog()
            self._login_done = True
            return True
        deadline = time.monotonic() + scan_timeout
        relaunch_count = 0
        while time.monotonic() < deadline:
            # 0.1.13：浏览器进程退出后不再对死连接每 2 秒假报「未找到登录按钮」，
            # 先健康检查，失效则重启（限 3 次），仍失败本轮 blocked。
            if not ctl.driver_alive():
                relaunch_count += 1
                if relaunch_count > 3:
                    self._log("[login] 浏览器连续重启仍失效，登录闸放弃（本轮 blocked）")
                    return False
                self._log("[login] 浏览器进程可能已退出，准备重启（第 %d 次）" % relaunch_count)
                if not ctl.relaunch():
                    time.sleep(2)
                    continue
                # 浏览器重启后弹层/二维码已失效：重置，重新开弹层提码
                self._qr_saved = False
                self._qr_saved_at = None
                time.sleep(2)  # 等新进程起稳
                continue
            try:
                if ctl.login_ok():
                    # 0.1.19：放行前必须关弹层（竞态：登录态在弹层后渲染完成，
                    # 弹层不关会挡住「启动游戏」按钮 → no_game_window）
                    ctl.close_login_dialog()
                    self._login_done = True
                    return True
                if not self._qr_saved:
                    # 首提：幂等开弹层（已开不重开）+ 提码存 private/0700（首存去重）
                    if ctl.ensure_login_dialog():
                        png = ctl.extract_qr()
                        if png:
                            ctl.save_qr(png)
                            self._qr_saved = True
                            self._qr_saved_at = time.monotonic()
                elif (self._qr_saved_at is not None
                      and time.monotonic() - self._qr_saved_at >= QR_REFRESH_SECONDS):
                    # QR 过期刷新：弹层保持已开，不重开不重点，只重提码覆盖（保码可扫）
                    png = ctl.extract_qr()
                    if png:
                        ctl.save_qr(png)
                        self._qr_saved_at = time.monotonic()
            except Exception:  # noqa: BLE001 - 出码失败下一轮重试
                pass
            time.sleep(2)
        return False


def resolve_executor(
    *,
    data_dir: Path,
    qr_file: Path,
    browser: str | None = None,
    profile_dir: Path | None = None,
) -> ClickExecutor:
    """生产接真实执行器（NARUTO_EXECUTOR=1）；缺省/CI 用占位（红线安全）。"""
    if os.environ.get(EXECUTOR_ENV) == "1":
        return StartCloudExecutor(
            data_dir=data_dir, qr_file=qr_file, browser=browser, profile_dir=profile_dir,
        )
    return NoopExecutor()


class NoopExecutor(ClickExecutor):
    """占位执行器：画面未就绪——所有点击都会被红线拒绝（CI/未真机验证时预期）。"""

    def ready(self) -> bool:
        return False

    def click(self, x: int, y: int) -> None:
        raise RuntimeError("NoopExecutor 不发送点击")

    def content_rect(self) -> tuple[int, int, int, int]:
        return (0, 0, 1280, 520)

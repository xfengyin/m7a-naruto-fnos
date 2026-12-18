"""0.1.19 修复单测：登录弹层不关挡启动按钮 → 命中自检 + 失败原因细分（stub 驱动，CI 无浏览器）。

真机实证（2026-12-19 00:00，已装 0.1.18，连跑 3 次全挂）：
- ensure_start_login 在有会话 cookie、login_ok() 已 true 时仍先去点「登录」按钮，
  把 OAuth 弹层（iframe 285..1000 × 142..542 + 全屏遮罩）打开、出码；
- 随后轮询发现 login_ok()==true 就返回 True，但弹层没关；
- enter_game 在 (1037,655) 点「启动游戏」——点落在遮罩上 → 60s no_game_window。
- 16:51 成功只是竞态：页面加载慢没渲染出登录按钮，没点、没开弹层（不能碰运气）。

本组用例钉死：
① 已登录时 ensure_start_login 绝不点登录按钮（断言点击序列无登录点击）；
② 登录闸放行前必须关弹层（无论扫码成功还是本来已登录）；
③ elementFromPoint 命中遮罩 → 报 blocked_by_overlay 而不是 no_game_window（快速失败）；
④ 关闭弹层后正常点「启动游戏」进 /game/ 的路径；
⑤ 命中自检通过时直接 CDP 点击（0.1.17 行为不回归）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from engine.start_cloud import StartCloudController
from engine.task.executor import StartCloudExecutor


class FakeSwitchTo:
    def __init__(self, driver: "FakeDriver") -> None:
        self.driver = driver

    def window(self, handle: str) -> None:
        self.driver.current = handle


class FakeDriver:
    """stub WebDriver：模拟「已登录/未登录 + 弹层开/关 + 遮罩挡/不挡」的状态机。"""

    def __init__(self) -> None:
        self.handles = ["h-detail"]
        self.current = "h-detail"
        self.urls = {"h-detail": "https://start.qq.com/webgame/gamedetail/700724"}
        self.switch_to = FakeSwitchTo(self)
        self.cdp_calls: list[tuple[str, dict[str, Any]]] = []
        self.script_calls: list[str] = []
        self.logged_in = False            # LOGIN_OK_JS：页面已渲染出登录态
        self.login_ok_after_dialog = True  # 模拟竞态：弹层打开后登录态才渲染完成
        self.dialog_open = False          # OAuth iframe 弹层是否开着
        self.hit_blocked = False          # elementFromPoint 命中遮罩（即使弹层已关也挡）
        self.enter_button = [1037, 655, 89, 30]
        self.login_button = [100, 100, 100, 30]
        self.canvas_ready = True
        self.queue_text: dict[str, Any] | None = None
        self.click_opens_game = True
        self.frames = {"h-detail": b"detail-frame", "h-game": b"game-frame"}

    @property
    def window_handles(self) -> list[str]:
        return list(self.handles)

    @property
    def current_url(self) -> str:
        return self.urls.get(self.current, "")

    def execute_script(self, js: str, *args: Any) -> Any:
        self.script_calls.append(js)
        if "videoWidth" in js:  # CANVAS_READY_JS
            return self.canvas_ready
        if "排队" in js:  # QUEUE_TEXT_JS
            return self.queue_text
        if "f.remove()" in js:  # 移除 OAuth iframe（弹层关闭最后手段）
            self.dialog_open = False
            return 1
        if "el-dialog" in js:  # CLOSE_DIALOG_BTN_JS
            if self.dialog_open:
                self.dialog_open = False
                return True
            return False
        if "elementFromPoint" in js and ".click()" in js:  # 登录按钮点击（开弹层）
            self.dialog_open = True
            return None
        if "elementFromPoint" in js:  # HIT_TEST_JS
            if self.hit_blocked or self.dialog_open:
                return {"hit": "other", "tag": "DIV", "cls": "mask"}
            return {"hit": "button", "tag": "DIV"}
        if "user-nick" in js:  # LOGIN_OK_JS
            return bool(self.logged_in or (self.login_ok_after_dialog and self.dialog_open))
        if "启动游戏" in js:  # ENTER_BUTTON_JS
            return None if self.enter_button is None else list(self.enter_button)
        if "扫码登录" in js:  # LOGIN_BUTTON_JS
            return list(self.login_button)
        if "graph.qq.com" in js:  # QR_IFRAME_JS
            return [285, 142, 715, 400] if self.dialog_open else None
        if "innerWidth" in js:  # content_rect 视口尺寸
            return [1280, 720] if self.current == "h-game" else [1024, 700]
        if "readyState" in js:  # _ensure_detail_page / driver_alive
            return "complete"
        return None

    def execute_cdp_cmd(self, cmd: str, params: dict[str, Any]) -> None:
        self.cdp_calls.append((cmd, params))
        if cmd == "Input.dispatchKeyEvent" and params.get("key") == "Escape":
            self.dialog_open = False
        if cmd == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased" and self.click_opens_game:
            if "h-game" not in self.handles:
                self.handles.append("h-game")
                self.urls["h-game"] = "https://start.qq.com/game/arm-game/?ADTAG=1"

    def find_elements(self, by: str, value: str) -> list[Any]:
        return []

    def get_screenshot_as_png(self) -> bytes:
        return b"\x89PNG-fake"

    def get(self, url: str) -> None:
        self.urls[self.current] = url


def _ctl(driver: FakeDriver, tmp_path: Path, logs: list[str] | None = None) -> StartCloudController:
    ctl = StartCloudController(
        data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
        log=(logs.append if logs is not None else lambda msg: None))
    ctl.driver = driver  # type: ignore[attr-defined]
    return ctl


def _ex(ctl: StartCloudController, tmp_path: Path) -> StartCloudExecutor:
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    return ex


def _login_click_calls(d: FakeDriver) -> list[str]:
    """断言用的「登录按钮那次点击」= elementFromPoint(...).click() 的 execute_script 调用。"""
    return [js for js in d.script_calls if "elementFromPoint" in js and ".click()" in js]


def _mouse_pressed(d: FakeDriver) -> list[dict[str, Any]]:
    return [p for cmd, p in d.cdp_calls
            if cmd == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]


def test_already_logged_in_never_clicks_login_button(tmp_path: Path) -> None:
    """①已登录：入口 login_ok()==true → 直接放行，绝不点登录按钮/开弹层/出码。"""
    d = FakeDriver()
    d.logged_in = True
    ctl = _ctl(d, tmp_path)
    ex = _ex(ctl, tmp_path)
    ok = ex.ensure_start_login(scan_timeout=5)
    assert ok is True
    assert _login_click_calls(d) == [], "已登录时绝不点「登录」按钮"
    assert d.dialog_open is False, "已登录时绝不打开弹层"
    assert ex._qr_saved is False, "已登录时绝不生成二维码"
    assert ex._login_done is True


def test_ensure_start_login_closes_dialog_before_return(tmp_path: Path) -> None:
    """②竞态：入口未登录 → 点了按钮开了弹层 → 登录态随后渲染完成 → 放行前必须关弹层。"""
    logs: list[str] = []
    d = FakeDriver()
    d.logged_in = False
    d.login_ok_after_dialog = True  # 弹层打开后 login_ok 才变 true（真机 00:00 竞态）
    ctl = _ctl(d, tmp_path, logs)
    ex = _ex(ctl, tmp_path)
    ok = ex.ensure_start_login(scan_timeout=6)
    assert ok is True
    assert _login_click_calls(d), "入口未登录 → 会点一次登录按钮（开弹层出码）"
    assert ex._qr_saved is True, "弹层路径应出过码（证明走的是竞态路径）"
    assert d.dialog_open is False, "放行前弹层必须已关闭"
    assert any("登录弹层已关闭" in line for line in logs), "必须写「弹层已关闭」日志"
    assert ex._login_done is True


def test_enter_game_overlay_reports_blocked_by_overlay(tmp_path: Path) -> None:
    """③elementFromPoint 命中遮罩（关弹层后仍挡）→ blocked_by_overlay，快速失败不傻等 60s。"""
    d = FakeDriver()
    d.dialog_open = True
    d.hit_blocked = True  # 遮罩持续存在（真实页面残余）
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=5, ready_timeout=5)
    assert ok is False
    assert ctl.last_enter and ctl.last_enter["reason"] == "blocked_by_overlay", (
        "被遮罩挡住必须报 blocked_by_overlay 而不是 no_game_window")
    assert _mouse_pressed(d) == [], "遮罩未清除前不得发出真实点击"
    assert "blocked_by_overlay" in str(ctl.last_enter["reason"])


def test_enter_game_closes_dialog_then_clicks_launch(tmp_path: Path) -> None:
    """④弹层开着（遮罩来自弹层）→ 关弹层 → 命中自检通过 → 点「启动游戏」进 /game/。"""
    logs: list[str] = []
    d = FakeDriver()
    d.dialog_open = True  # 弹层+遮罩挡着按钮（0.1.19 根因场景）
    d.hit_blocked = False  # 弹层关掉后遮罩消失
    ctl = _ctl(d, tmp_path, logs)
    ok = ctl.enter_game(timeout=5, ready_timeout=5)
    assert ok is True
    assert any("命中自检失败" in line for line in logs), "应先命中自检失败（被弹层遮罩挡）"
    assert any("登录弹层已关闭" in line for line in logs), "必须关弹层"
    assert any("命中自检通过" in line for line in logs), "关弹层后应命中通过"
    pressed = _mouse_pressed(d)
    assert pressed, "必须发出 CDP 真实点击"
    cx, cy = d.enter_button[0] + d.enter_button[2] // 2, d.enter_button[1] + d.enter_button[3] // 2
    assert pressed[0]["x"] == cx and pressed[0]["y"] == cy, "点击必须在启动按钮中心"
    assert d.current == "h-game", "切到游戏窗口"
    assert ctl.last_enter and ctl.last_enter["reason"] == "canvas_ready"


def test_enter_game_hit_test_passes_clicks_directly(tmp_path: Path) -> None:
    """⑤无弹层无遮罩：命中自检直接通过 → CDP 点击（0.1.17 行为不回归）。"""
    d = FakeDriver()
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=5, ready_timeout=5)
    assert ok is True
    pressed = _mouse_pressed(d)
    assert pressed, "正常路径必须发出 CDP 真实点击"
    cx, cy = d.enter_button[0] + d.enter_button[2] // 2, d.enter_button[1] + d.enter_button[3] // 2
    assert pressed[0]["x"] == cx and pressed[0]["y"] == cy
    assert ctl.last_enter and ctl.last_enter["reason"] == "canvas_ready"


def test_failure_reasons_are_distinguishable(tmp_path: Path) -> None:
    """④失败原因细分：no_button / blocked_by_overlay / queue_timeout 互相可区分。

    点击后无新窗口的细分（no_window_with_modal / no_window_unknown / queued_in_page）
    由 test_window_dump_019 覆盖（main 已有 0.1.19 窗口诊断，等待窗口至 180s 再 dump）；
    本组只钉「点击前」的快速失败：遮罩 → blocked_by_overlay（不等 180s）。
    """
    d = FakeDriver()
    d.dialog_open = True
    d.hit_blocked = True
    ctl = _ctl(d, tmp_path)
    ctl.enter_game(timeout=1, ready_timeout=1)
    assert ctl.last_enter and ctl.last_enter["reason"] == "blocked_by_overlay"
    # no_button：按钮始终不出现
    d2 = FakeDriver()
    d2.enter_button = None
    ctl2 = _ctl(d2, tmp_path)
    ctl2.enter_game(timeout=1, ready_timeout=1)
    assert ctl2.last_enter and ctl2.last_enter["reason"] == "no_button"
    # queue_timeout：排队未轮到
    d3 = FakeDriver()
    d3.canvas_ready = False
    d3.queue_text = {"queued": True, "position": 16, "sample": "第16位"}
    ctl3 = _ctl(d3, tmp_path)
    ctl3.enter_game(timeout=1, ready_timeout=1)
    assert ctl3.last_enter and ctl3.last_enter["reason"] == "queue_timeout"
    reasons = [ctl.last_enter["reason"], ctl2.last_enter["reason"], ctl3.last_enter["reason"]]
    assert len(set(reasons)) == 3, f"三原因必须互相可区分：{reasons}"

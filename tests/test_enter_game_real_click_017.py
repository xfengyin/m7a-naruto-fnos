"""0.1.17 修复单测：enter_game 真实点击 + /game/ 窗口判定 + 排队识别（stub 驱动，CI 无浏览器）。

0.1.16 假成功实证（真机，Chief 2026-12-18）：
1. JS .click() 点「启动游戏」不触发跳转（10s+ URL 仍是 start.qq.com/webgame/gamedetail/700724）；
2. 详情页本身有 canvas（横幅/预览）→ _canvas_ready() 立刻返回 True → 假成功；
3. content_rect/frame_provider 全取的是详情页画面（frame_provider = current_window 截图）。
对照实测：真实 Input.dispatchMouseEvent（mousePressed+mouseReleased）打在按钮中心会
新开 tab：start.qq.com/game/arm-game/?ADTAG=… → 先排队页（第 N 位，实测约 25min 轮到）。

本组用例用 stub WebDriver 断言：
- CDP 真实点击被调用（按钮中心坐标）；
- 没有新 /game/ 窗口时不得返回 True（哪怕详情页 canvas 就绪）；
- 仅在 /game/ 窗口且 video/canvas 就绪才 True；切过去后不再回旧窗口；
- 排队页超时返回可区分的 queue_timeout（带最后位次）；
- 同标签跳转（URL 变 /game/）兼容；
- 切窗后 content_rect / frame_provider 指向游戏窗口。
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
    """stub WebDriver：按 JS 内容分派求值，模拟「真实点击后开游戏 tab」。"""

    def __init__(self) -> None:
        self.handles = ["h-detail"]
        self.current = "h-detail"
        self.urls = {"h-detail": "https://start.qq.com/webgame/gamedetail/700724"}
        self.switch_to = FakeSwitchTo(self)
        self.cdp_calls: list[tuple[str, dict[str, Any]]] = []
        self.click_opens_game = True
        self.new_tab_url = "https://start.qq.com/game/arm-game/?ADTAG=10000000"
        self.canvas_ready = False
        self.queue_text: dict[str, Any] | None = None
        self.frames = {"h-detail": b"detail-frame", "h-game": b"game-frame"}

    @property
    def window_handles(self) -> list[str]:
        return list(self.handles)

    @property
    def current_url(self) -> str:
        return self.urls.get(self.current, "")

    def execute_script(self, js: str, *args: Any) -> Any:
        if js == StartCloudController.SECURITY_JS:
            return 'clear'
        if js == StartCloudController.LOGIN_OK_JS:
            return True
        if js == StartCloudController.WINDOW_DUMP_JS:
            return {'modals': 0, 'queued': False}
        if "videoWidth" in js:  # CANVAS_READY_JS
            return self.canvas_ready
        if "排队" in js:  # QUEUE_TEXT_JS
            return self.queue_text
        if "elementFromPoint" in js:  # HIT_TEST_JS（0.1.19 命中自检）
            return {"hit": "button", "tag": "DIV"}
        if "启动游戏" in js:  # ENTER_BUTTON_JS（按钮定位）
            return [100, 100, 200, 50]
        if "innerWidth" in js:  # content_rect 的视口尺寸
            return [1280, 720] if self.current == "h-game" else [1024, 700]
        return None

    def execute_cdp_cmd(self, cmd: str, params: dict[str, Any]) -> None:
        self.cdp_calls.append((cmd, params))
        # 真实点击后：新开游戏 tab（模拟 START 行为；0.1.16 的 JS .click 不开）
        if params.get("type") == "mouseReleased" and self.click_opens_game:
            if "h-game" not in self.handles:
                self.handles.append("h-game")
                self.urls["h-game"] = self.new_tab_url

    def get_screenshot_as_png(self) -> bytes:
        return self.frames.get(self.current, b"")


def _ctl(driver: FakeDriver, tmp_path: Path) -> StartCloudController:
    ctl = StartCloudController(
        data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png", log=lambda msg: None)
    ctl.driver = driver  # type: ignore[attr-defined]
    return ctl


def _ex(ctl: StartCloudController, tmp_path: Path) -> StartCloudExecutor:
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    return ex


def _cdp_pressed(d: FakeDriver) -> list[dict[str, Any]]:
    return [p for cmd, p in d.cdp_calls
            if cmd == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]


def test_enter_game_uses_cdp_real_click_on_button_center(tmp_path: Path) -> None:
    """0.1.17 根因 1：不用 JS .click()，用 CDP 真实鼠标事件打在按钮中心。

    0.1.19 注：点击后窗口等待已延至 180s（生产排队设计，见 test_window_dump_019），
    「无新窗口」的失败分类改由 _dump_window_failure 直接验证（下两个用例），
    本用例走成功路径快速验证点击行为本身。
    """
    d = FakeDriver()
    d.canvas_ready = True  # 点击后开游戏 tab + 画面就绪 → 快速成功
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=5, ready_timeout=5)
    assert ok is True
    kinds = [p["type"] for cmd, p in d.cdp_calls if cmd == "Input.dispatchMouseEvent"]
    assert kinds == ["mousePressed", "mouseReleased"], "必须 mousePressed+mouseReleased 一对"
    pressed = _cdp_pressed(d)
    assert pressed, "必须发出 Input.dispatchMouseEvent mousePressed"
    # 按钮 rect=[100,100,200,50] → 中心 (200, 125)
    assert pressed[0]["x"] == 200 and pressed[0]["y"] == 125
    assert ctl.last_enter and ctl.last_enter["reason"] == "canvas_ready"


def test_no_new_window_never_returns_true_even_with_detail_canvas(tmp_path: Path) -> None:
    """根因 2+3 回归：没有 /game/ 新窗口时不得返回 True，哪怕详情页 canvas 就绪。

    0.1.19 注：生产上点击后窗口等待延至 180s 再 dump 分类（queued_in_page /
    no_window_with_modal / no_window_unknown，见 test_window_dump_019）；本用例
    直接调用失败分类 + URL 门联合，快速验证「无新窗口 + 详情页 canvas ≠ 成功」。
    """
    d = FakeDriver()
    d.canvas_ready = True  # 详情页横幅 canvas（0.1.16 假阳性来源）
    ctl = _ctl(d, tmp_path)
    assert ctl._canvas_ready() is False, "详情页 canvas 不得算就绪（URL 门联合）"
    ctl.last_enter = {"phase": "window", "reason": "pending", "ok": False, "queue": None}
    ok = ctl._dump_window_failure(set())
    assert ok is False, "无 /game/ 新窗口时必须失败（不得因详情页 canvas 假成功）"
    assert ctl.last_enter["reason"] in ("no_window_unknown", "no_window_with_modal")


def test_canvas_ready_gated_by_game_url(tmp_path: Path) -> None:
    """根因 2：_canvas_ready 只在 /game/ 窗口有效（详情页 canvas 不算就绪）。"""
    d = FakeDriver()
    d.canvas_ready = True
    ctl = _ctl(d, tmp_path)
    assert ctl._canvas_ready() is False, "详情页 canvas 不得算就绪（URL 门联合）"


def test_game_window_switch_and_canvas_ready_returns_true(tmp_path: Path) -> None:
    """新开 /game/ tab + video/canvas 就绪 → True；切过去后停在游戏窗口。"""
    d = FakeDriver()
    d.canvas_ready = True
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=5, ready_timeout=5)
    assert ok is True
    assert d.current == "h-game", "必须已切到游戏窗口（不再用旧窗口）"
    assert ctl.last_enter and ctl.last_enter["reason"] == "canvas_ready"


def test_new_tab_that_is_not_game_page_not_accepted(tmp_path: Path) -> None:
    """新 tab 不是游戏页（广告/空白）→ 不得切过去当成功（URL 门联合，快速直验）。"""
    d = FakeDriver()
    d.canvas_ready = True
    ctl = _ctl(d, tmp_path)
    # 造一个非游戏页的新 tab（广告），_switch_to_game_window 必须不把它当成功
    d.handles.append("h-ad")
    d.urls["h-ad"] = "https://ads.example.com/promo"
    assert ctl._switch_to_game_window({"h-detail"}) is False, "非 /game/ 新 tab 不得算进游戏页"
    ctl.last_enter = {"phase": "window", "reason": "pending", "ok": False, "queue": None}
    assert ctl._dump_window_failure({"h-detail"}) is False
    assert ctl.last_enter["reason"] == "no_window_unknown"


def test_queue_timeout_reports_queue_not_reached(tmp_path: Path) -> None:
    """排队页超时：返回可区分的 queue_timeout（带最后位次），不是笼统 False。"""
    d = FakeDriver()
    d.canvas_ready = False
    d.queue_text = {"queued": True, "position": 16, "sample": "当前玩家过多需要排队，第16位"}
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=1, ready_timeout=2)
    assert ok is False
    assert ctl.last_enter and ctl.last_enter["reason"] == "queue_timeout", "排队未轮到必须可区分"
    assert ctl.last_enter["queue"]["position"] == 16
    assert 'sample' not in ctl.last_enter['queue']


def test_same_tab_jump_to_game_page_supported(tmp_path: Path) -> None:
    """START 若改成同标签跳转（URL 变 /game/）：以 URL 判定为主，不再点击/切窗。"""
    d = FakeDriver()
    d.urls["h-detail"] = "https://start.qq.com/game/arm-game/"
    d.canvas_ready = True
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=2, ready_timeout=2)
    assert ok is True
    assert d.cdp_calls == [], "已在游戏页时不得再发点击"
    assert ctl.last_enter and ctl.last_enter["reason"] == "canvas_ready"


def test_executor_forwards_ready_timeout_and_last_enter(tmp_path: Path) -> None:
    """executor 转发双超时参数；last_enter 透出 controller 诊断。"""
    d = FakeDriver()
    d.canvas_ready = True
    ctl = _ctl(d, tmp_path)
    ex = _ex(ctl, tmp_path)
    ok = ex.enter_game(timeout=7, ready_timeout=9)
    assert ok is True
    assert ex.last_enter and ex.last_enter["reason"] == "canvas_ready"


def test_content_rect_and_frame_point_to_game_window_after_enter(tmp_path: Path) -> None:
    """根因 3：切窗后 content_rect / frame_provider 必须指向游戏窗口（不再是详情页）。"""
    d = FakeDriver()
    d.canvas_ready = True
    ctl = _ctl(d, tmp_path)
    ex = _ex(ctl, tmp_path)
    # 切窗前：content_rect 是详情页视口（1024x700），帧是详情页
    assert ex.content_rect() == (0, 0, 1024, 700)
    assert ex.frame_provider()() == b"detail-frame"
    assert ex.enter_game(timeout=5, ready_timeout=5) is True
    assert d.current == "h-game"
    assert ex.content_rect() == (0, 0, 1280, 720), "切窗后必须重取游戏窗口视口"
    assert ex.frame_provider()() == b"game-frame", "帧必须来自游戏窗口"


def test_enter_button_js_matches_div_text(tmp_path: Path) -> None:
    """不再按全页同文案最小面积放行。"""
    js = StartCloudController.ENTER_BUTTON_JS
    assert '.launch-box-right-btn' in js and '.launch-btn-text' in js
    assert "启动游戏" in js and "进入游戏" in js
    assert 'ambiguous_button' in js and 'sort(' not in js
    # 旧选择器已移除（不再只查 button/a/div[role=button]）
    assert "div[role=button]" not in js
    for banned in ("login-platform/mobile.html", "?tk=", "二维码图像", "expire="):
        assert banned not in js

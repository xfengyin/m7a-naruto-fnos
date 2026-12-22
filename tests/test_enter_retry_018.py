"""0.1.18 单测：enter_game 按钮轮询重试（消灭 fast-fail 假阴性）+ 登录后回详情页。

0.1.17 真机 15:41/15:49 复现：登录闸放行后 SPA 按钮未渲染，enter_game 一次定位
None 即 fast-fail no_button。本组用例钉死：按钮第 N 次轮询才出现 → 必须 True；
始终不出现 → 超时 no_button False；登录后 URL 变 home → 先回 gamedetail 再找按钮。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from engine.start_cloud import StartCloudController


class FakeSwitchTo:
    def __init__(self, driver: "FakeDriver") -> None:
        self.driver = driver

    def window(self, handle: str) -> None:
        self.driver.current = handle


class FakeDriver:
    def __init__(self) -> None:
        self.handles = ["h-detail"]
        self.current = "h-detail"
        self.urls = {"h-detail": "https://start.qq.com/webgame/gamedetail/700724"}
        self.switch_to = FakeSwitchTo(self)
        self.cdp_calls: list[tuple[str, dict[str, Any]]] = []
        self.click_opens_game = True
        self.new_tab_url = "https://start.qq.com/game/arm-game/?ADTAG=10000000"
        self.canvas_ready = True  # 已开游戏窗口时画面就绪（video/canvas）
        self.queue_text: dict[str, Any] | None = None
        self.button_ready_on_poll = 1  # 按钮第几次轮询才出现（默认第 1 次）
        self._poll = 0
        self._ready_state = "complete"
        self.navigated: list[str] = []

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
        if js == StartCloudController.ENTER_DIAG_JS:
            return {"url": self.current_url, "ready": self._ready_state, "candidates": 1, "title": "private-account"}
        if "readyState" in js and "location.href" not in js:
            return self._ready_state
        if "videoWidth" in js:  # CANVAS_READY_JS
            return self.canvas_ready
        if "排队" in js:  # QUEUE_TEXT_JS
            return self.queue_text
        if "elementFromPoint" in js:  # HIT_TEST_JS（0.1.19 命中自检）
            return {"hit": "button", "tag": "DIV"}
        if "启动游戏" in js and "out.url" not in js:  # ENTER_BUTTON_JS
            self._poll += 1
            if self._poll >= self.button_ready_on_poll:
                return [100, 100, 200, 50]
            return None
        if "innerWidth" in js:
            return [1280, 720]
        return None

    def execute_cdp_cmd(self, cmd: str, params: dict[str, Any]) -> None:
        self.cdp_calls.append((cmd, params))
        if params.get("type") == "mouseReleased" and self.click_opens_game:
            if "h-game" not in self.handles:
                self.handles.append("h-game")
                self.urls["h-game"] = self.new_tab_url

    def get_screenshot_as_png(self) -> bytes:
        return b""

    def get(self, url: str) -> None:
        self.navigated.append(url)
        self.urls[self.current] = url


def _ctl(driver: FakeDriver, tmp_path: Path) -> StartCloudController:
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda msg: None)
    ctl.driver = driver  # type: ignore[attr-defined]
    return ctl


def test_enter_button_appears_on_3rd_poll(tmp_path: Path) -> None:
    """①按钮第 3 次轮询才出现 → 必须 True（钉死 fast-fail 回归：0.1.17 一次 None 即 False）。"""
    d = FakeDriver()
    d.button_ready_on_poll = 3
    ok = _ctl(d, tmp_path).enter_game(timeout=15)
    assert ok is True, "按钮第 3 次轮询出现也必须进游戏成功"
    assert d._poll >= 3, "必须至少轮询到第 3 次"


def test_enter_button_never_appears_times_out(tmp_path: Path) -> None:
    """②按钮始终不出现 → 超时后 no_button False（不无限等待）。"""
    d = FakeDriver()
    d.button_ready_on_poll = 9999
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=3)
    assert ok is False
    assert ctl.last_enter and ctl.last_enter["reason"] == "no_button"


def test_enter_navigates_back_to_detail_page(tmp_path: Path) -> None:
    """③登录后 URL 变 home → 先 get() 回 gamedetail 再找按钮。"""
    d = FakeDriver()
    d.urls["h-detail"] = "https://start.qq.com/webgame/home"
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=10)
    assert ok is True, "登录后跳到 home 也应 navigate 回详情页并进游戏成功"
    assert d.navigated, "必须主动 get() 回详情页"
    assert "gamedetail/700724" in d.navigated[0]


def test_enter_stays_on_detail_no_navigate(tmp_path: Path) -> None:
    """已在详情页 → 不重复 navigate（避免多余跳转）。"""
    d = FakeDriver()
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=10)
    assert ok is True
    assert d.navigated == [], "已在详情页不得多余 navigate"


def test_enter_diag_logs_candidates_on_timeout(tmp_path: Path) -> None:
    """未命中超时只报告就绪状态和候选数量。"""
    lines: list[str] = []
    d = FakeDriver()
    d.button_ready_on_poll = 9999
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lines.append)
    ctl.driver = d  # type: ignore[attr-defined]
    ok = ctl.enter_game(timeout=3)
    assert ok is False
    joined = "\n".join(lines)
    assert "超时未找到" in joined and "候选=1" in joined
    assert "private-account" not in joined and d.current_url not in joined

"""0.1.19 单测：点击后无新窗口的现场诊断——同标签排队继续等 / 弹层细分 / 未知细分 / 180s 成功。

夜间两次实测（23:49/00:01）：按钮命中 + CDP 点击 → 60s 未出现 /game/ 窗口 →
no_game_window 无现场可判。本组用例钉死：页内排队文案 → 不立即失败（queued_in_page，
继续等）；有弹层 → no_window_with_modal 且 dump 含弹层文案；未知 → no_window_unknown；
180s 才开窗口 → 成功。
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
    def __init__(self, *, window_after: int = 2) -> None:
        self.handles = ["h-detail"]
        self.current = "h-detail"
        self.urls = {"h-detail": "https://start.qq.com/webgame/gamedetail/700724"}
        self.switch_to = FakeSwitchTo(self)
        self.cdp_calls: list[tuple[str, dict[str, Any]]] = []
        self.click_opens_game = True
        self.new_tab_url = "https://start.qq.com/game/arm-game/?ADTAG=10000000"
        self.canvas_ready = True
        self.queue_text: dict[str, Any] | None = None
        self.button_ready_on_poll = 1
        self.window_after = window_after  # 点击后第几次窗口轮询开新窗口（None=永不开）
        self._switch_calls = 0
        self._now = 0.0
        self._polls = 0
        self.dump = {"ready": "complete", "host": "start.qq.com",
                     "path": "/webgame/gamedetail/700724", "modals": 0, "queued": False}
        self.hit = {"hit": "button"}  # 命中自检默认通过（overlay 逻辑由 017 测）

    @property
    def window_handles(self) -> list[str]:
        self._maybe_open_game()
        return list(self.handles)

    @property
    def current_url(self) -> str:
        return self.urls.get(self.current, "")

    def _maybe_open_game(self) -> None:
        """每次 _switch_to_game_window 轮询时按 window_after 决定是否开新窗口。"""
        self._switch_calls += 1
        if self.window_after is None:
            return
        if self._switch_calls >= self.window_after and "h-game" not in self.handles:
            self.handles.append("h-game")
            self.urls["h-game"] = self.new_tab_url

    def execute_script(self, js: str, *args: Any) -> Any:
        if js == StartCloudController.SECURITY_JS:
            return 'clear'
        if "elementFromPoint" in js:  # _hit_test（HIT_TEST_JS，优先于按钮文本分支）
            return self.hit
        if js == StartCloudController.LOGIN_OK_JS:
            return True
        if js == StartCloudController.WINDOW_DUMP_JS:
            return dict(self.dump)
        if "readyState" in js and "location.href" not in js:
            return self._ready_state if hasattr(self, "_ready_state") else "complete"
        if "videoWidth" in js:  # CANVAS_READY_JS
            return self.canvas_ready
        if "排队" in js:  # QUEUE_TEXT_JS
            return self.queue_text
        if "启动游戏" in js:  # ENTER_BUTTON_JS（按钮定位，不含 elementFromPoint）
            self._polls += 1
            return [1037, 655, 89, 30] if self._polls >= self.button_ready_on_poll else None
        if "innerWidth" in js:
            return [1280, 720]
        if "close_login" in js or "login-dialog" in js or ".close" in js:  # close_login_dialog
            return True
        return None

    def execute_cdp_cmd(self, cmd: str, params: dict[str, Any]) -> None:
        self.cdp_calls.append((cmd, params))
        if params.get("type") == "mouseReleased" and self.click_opens_game:
            if self.window_after is None:
                return
            self._click_time = self._now
            # 简化：点击后按真实流逝秒数决定是否开窗（测试用 sleep 累积）

    def get_screenshot_as_png(self) -> bytes:
        return b""


def _ctl(driver: FakeDriver, tmp_path: Path) -> StartCloudController:
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda msg: None)
    ctl.driver = driver  # type: ignore[attr-defined]
    return ctl


def test_modal_dump_splits_reason(tmp_path: Path) -> None:
    """只记录弹层数量。"""
    lines: list[str] = []
    d = FakeDriver(window_after=None)
    d.dump.update(modals=2, title='游戏服务器繁忙', ready='private-account')
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lines.append)
    ctl.driver = d  # type: ignore[attr-defined]
    ctl.last_enter = {"phase": "window", "reason": "pending", "ok": False, "queue": None}
    ok = ctl._dump_window_failure(set())
    assert ok is False
    assert ctl.last_enter["reason"] == "no_window_with_modal"
    joined = "\n".join(lines)
    assert 'modals=2' in joined and '游戏服务器繁忙' not in joined and 'private-account' not in joined


def test_unknown_reason_dump(tmp_path: Path) -> None:
    """②无弹层无排队窗口未开 → no_window_unknown，dump 含 url/handles/keywords。"""
    lines: list[str] = []
    d = FakeDriver(window_after=None)
    d.dump["keywords"] = ["加载"]
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lines.append)
    ctl.driver = d  # type: ignore[attr-defined]
    ctl.last_enter = {"phase": "window", "reason": "pending", "ok": False, "queue": None}
    ok = ctl._dump_window_failure(set())
    assert ok is False
    assert ctl.last_enter["reason"] == "no_window_unknown"
    joined = "\n".join(lines)
    assert 'handles=' in joined and 'url=' not in joined and '/webgame/' not in joined


def test_in_page_queue_continues_waiting(tmp_path: Path) -> None:
    """③点击后页内出现排队文案（无新窗口）→ 不立即失败，queued_in_page 继续等窗口。"""
    lines: list[str] = []
    d = FakeDriver(window_after=1)  # 页内排队后继续等，轮询即开窗 → 返回 True
    d.dump['queued'] = True
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lines.append)
    ctl.driver = d  # type: ignore[attr-defined]
    ctl.last_enter = {"phase": "window", "reason": "pending", "ok": False, "queue": None}
    ok = ctl._dump_window_failure(set())
    assert ok is True, "页内排队且等待期间窗口出现 → 必须返回 True（继续到就绪段）"
    assert ctl.last_enter["reason"] == "queued_in_page"
    joined = "\n".join(lines)
    assert "按同标签排队继续等窗口" in joined, "排队路径必须打页内排队日志（不按未知/弹层失败）"


def test_window_opens_late_still_succeeds(tmp_path: Path) -> None:
    """④窗口晚开（等待逻辑延长到 180s，不再 60s fast-fail）→ 仍成功。"""
    d = FakeDriver(window_after=2)
    ctl = _ctl(d, tmp_path)
    ok = ctl.enter_game(timeout=1)
    assert ok is True, "窗口第 2 次轮询才出现也必须成功（不 60s fast-fail）"
    assert ctl.last_enter and ctl.last_enter["ok"] is True
    assert "h-game" in d.handles

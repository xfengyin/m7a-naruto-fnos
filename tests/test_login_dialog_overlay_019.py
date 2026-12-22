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

import base64
from pathlib import Path
from typing import Any

from engine.start_cloud import StartCloudController
from engine.task.executor import StartCloudExecutor


class FakeSwitchTo:
    def __init__(self, driver: "FakeDriver") -> None:
        self.driver = driver

    def window(self, handle: str) -> None:
        self.driver.current = handle

    def frame(self, frame: Any) -> None:
        self.driver._frame_depth += 1

    def parent_frame(self) -> None:
        self.driver._frame_depth -= 1

    def default_content(self) -> None:
        self.driver._frame_depth = 0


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
        self._frame_depth = 0
        self.oauth_challenge = False

    @property
    def window_handles(self) -> list[str]:
        return list(self.handles)

    @property
    def current_url(self) -> str:
        return self.urls.get(self.current, "")

    def execute_script(self, js: str, *args: Any) -> Any:
        self.script_calls.append(js)
        if js == StartCloudController.SECURITY_JS:
            return 'clear'
        if js == StartCloudController.OAUTH_SECURITY_JS:
            return 'security_check' if self.oauth_challenge else 'clear'
        if js == StartCloudController.QR_FRAME_JS:
            if not self.dialog_open:
                return 'pending'
            return ['frame', 285, 142, 715, 400] if self._frame_depth == 0 else 'pending'
        if js == StartCloudController.QR_ELEMENT_JS:
            return [469, 290, 87, 87]
        if js == StartCloudController.QR_CLIP_JS:
            return list(args[1:5])
        if js == StartCloudController.DIALOG_ROOT_JS:
            return 'root' if self.dialog_open and self._frame_depth == 0 else None
        if "videoWidth" in js:  # CANVAS_READY_JS
            return self.canvas_ready
        if "排队" in js:  # QUEUE_TEXT_JS
            return self.queue_text
        if js == StartCloudController.CLOSE_DIALOG_BTN_JS:
            if not self.dialog_open:
                return 'clear'
            if len(args) < 2 or not args[1]:
                return 'waiting'
            self.dialog_open = False
            return 'closing'
        if "elementFromPoint" in js and ".click()" in js:  # 登录按钮点击（开弹层）
            self.dialog_open = True
            return True
        if "elementFromPoint" in js:  # HIT_TEST_JS
            if self.hit_blocked or self.dialog_open:
                return {"hit": "other", "tag": "DIV", "cls": "mask"}
            return {"hit": "button", "tag": "DIV"}
        if js == StartCloudController.LOGIN_OK_JS:
            if self.login_ok_after_dialog and self.dialog_open:
                self.logged_in = True
            if not self.logged_in:
                return False
            return 'blocked_by_overlay' if self.dialog_open else True
        if js == StartCloudController.LOGIN_PENDING_JS:
            if self.login_ok_after_dialog and self.dialog_open:
                self.logged_in = True
            return self.logged_in
        if js == StartCloudController.ENTER_BUTTON_JS:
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
        if cmd == "Page.captureScreenshot":
            png = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (87).to_bytes(4, 'big') * 2
            return {'data': base64.b64encode(png)}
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
    return [js for js in d.script_calls if "elementFromPoint" in js and "el.click()" in js]


def _mouse_pressed(d: FakeDriver) -> list[dict[str, Any]]:
    return [p for cmd, p in d.cdp_calls
            if cmd == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]


def test_stuck_dialog_never_releases_login(tmp_path, monkeypatch):
    monkeypatch.setattr('time.sleep', lambda _: None)
    d = FakeDriver()
    d.logged_in = d.dialog_open = True
    ctl = _ctl(d, tmp_path)
    ex = _ex(ctl, tmp_path)
    attempts = []
    original = d.execute_script

    def probe(js, *args):
        if js == ctl.CLOSE_DIALOG_BTN_JS:
            attempts.append(args[1])
            return 'waiting'
        return original(js, *args)

    monkeypatch.setattr(d, 'execute_script', probe)
    assert not ex.ensure_start_login() and not ex._login_done
    assert ex.login_failure == 'blocked_by_overlay'
    assert len(attempts) == 13 and sum(1 for a in attempts if a) == 9
    assert not d.cdp_calls and not any('.remove(' in js for js in d.script_calls)


def test_login_signal_must_survive_close(tmp_path, monkeypatch):
    d = FakeDriver()
    ctl = _ctl(d, tmp_path)
    ex = _ex(ctl, tmp_path)
    states = iter([True, False])
    monkeypatch.setattr(ctl, 'login_ok', lambda: next(states))
    monkeypatch.setattr(ctl, 'login_pending', lambda: True)
    assert not ex.ensure_start_login() and not ex._login_done
    assert ex.login_failure == 'login_unconfirmed' and not d.cdp_calls


def test_transient_div_relocates_before_single_click(tmp_path, monkeypatch):
    d = FakeDriver()
    d.logged_in = True
    logs = []
    ctl = _ctl(d, tmp_path, logs)
    points = []

    def hit(x, y):
        points.append((x, y))
        if len(points) == 1:
            d.enter_button = [200, 100, 100, 40]
            return {'hit': 'other', 'tag': 'DIV', 'cls': 'account-secret', 'full': True}
        return {'hit': 'button'}

    monkeypatch.setattr(ctl, '_hit_test', hit)
    assert ctl.enter_game(timeout=3, ready_timeout=3)
    assert points == [(1081, 670), (250, 120), (250, 120)]
    assert [(p['x'], p['y']) for p in _mouse_pressed(d)] == [(250, 120)]
    assert 'account-secret' not in ''.join(logs)
    assert ctl.CLOSE_DIALOG_BTN_JS not in d.script_calls


def test_unknown_overlay_challenge_and_failed_probe_stop(tmp_path, monkeypatch):
    monkeypatch.setattr('time.sleep', lambda _: None)
    for hit, reason, count in (({'hit': 'other', 'tag': 'DIV'}, 'blocked_by_overlay', 13),
                               ({'hit': 'security_check'}, 'security_check', 1),
                               (None, 'hit_probe_failed', 1)):
        d = FakeDriver()
        d.logged_in = True
        ctl = _ctl(d, tmp_path)
        seen = []
        monkeypatch.setattr(ctl, '_hit_test', lambda *xy: seen.append(xy) or hit)
        assert not ctl.enter_game(timeout=3)
        assert ctl.last_enter['phase'] == 'pre_click' and ctl.last_enter['reason'] == reason
        assert len(seen) == count and not d.cdp_calls
        assert ctl.CLOSE_DIALOG_BTN_JS not in d.script_calls


def test_security_after_launch_stops_without_retry(tmp_path, monkeypatch):
    from engine.task.executor import start_failure

    for point in ('detail', 'new_tab', 'dump', 'extended', 'queue', 'ready', 'late_ready'):
        d = FakeDriver()
        d.logged_in = True
        d.click_opens_game = point not in ('dump', 'extended')
        d.canvas_ready = point not in ('queue', 'late_ready')
        ctl = _ctl(d, tmp_path)
        original = d.execute_script
        clock = [0]
        seen = []
        monkeypatch.setattr('time.monotonic', lambda: clock[0])
        monkeypatch.setattr('time.sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))

        def probe(js, *args):
            seen.append(js)
            if js == ctl.SECURITY_JS:
                if ((point == 'detail' and d.current == 'h-detail') or
                        (point == 'new_tab' and d.current == 'h-game') or
                        (point == 'extended' and ctl.WINDOW_DUMP_JS in seen) or
                        (point == 'late_ready' and ctl.QUEUE_TEXT_JS in seen)):
                    return 'security_check'
            if js == ctl.WINDOW_DUMP_JS:
                return 'security_check' if point == 'dump' else {'modals': 0, 'queued': True}
            if js == ctl.QUEUE_TEXT_JS:
                return 'security_check' if point == 'queue' else {'queued': True, 'position': 1}
            if js == ctl.CANVAS_READY_JS and point == 'ready':
                return 'security_check'
            return original(js, *args)

        monkeypatch.setattr(d, 'execute_script', probe)
        assert not ctl.enter_game(timeout=2, ready_timeout=5), point
        phase = 'ready' if point in ('queue', 'ready', 'late_ready') else 'window'
        assert start_failure(_ex(ctl, tmp_path)) == (phase, 'security_check'), point
        assert len(_mouse_pressed(d)) == 1 and not ctl.last_enter['ok']
        assert clock[0] < (181 if point in ('dump', 'extended') else 2)


def test_runner_preserves_phase_and_reason(tmp_path, monkeypatch, capsys):
    import json

    from engine.task import runner

    ex = _ex(_ctl(FakeDriver(), tmp_path), tmp_path)
    monkeypatch.setattr(runner.sys, 'argv', ['runner', 'main'])
    monkeypatch.setenv('NARUTO_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(runner, 'resolve_executor', lambda **kw: ex)
    monkeypatch.setattr(ex, 'ensure_start_login', lambda: True)
    monkeypatch.setattr(ex, 'enter_game', lambda **kw: False)
    runs = tmp_path / 'logs' / 'runs'
    for phase, reason in [('pre_click', 'blocked_by_overlay'), ('pre_click', 'no_button'),
                          ('dispatch', 'click_error'), ('window', 'no_window_unknown'),
                          ('window', 'security_check'), ('ready', 'security_check'),
                          ('ready', 'queue_timeout'), ('ready', 'private-account'),
                          ('pre_click', 'login_unconfirmed')]:
        ex._controller.last_enter = {'phase': phase, 'reason': reason}
        assert runner.main() == 3
        active = json.loads((runs / 'active.json').read_text())
        record = json.loads((runs / (active['id'] + '.json')).read_text())
        expected = 'unknown' if reason == 'private-account' else reason
        assert record['state'] == 'blocked' and record['clicks'] == 0
        assert record['tasks'] == [dict(task='main', status='blocked', phase=phase, reason=expected)]
        output = capsys.readouterr().out
        assert f'phase={phase} reason={expected}' in output
        assert 'private-account' not in output + str(record)


def test_navigation_invalidates_login_and_probes_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr('time.sleep', lambda _: None)
    for failing, expected in [('navigation', 'login_unconfirmed'), ('login', 'login_probe_failed'),
                              ('button', 'button_probe_failed'), ('hit', 'hit_probe_failed'),
                              ('dispatch', 'click_error')]:
        d = FakeDriver()
        d.logged_in = True
        d.urls[d.current] = 'https://start.qq.com/webgame/home'
        logs = []
        ctl = _ctl(d, tmp_path, logs)
        original = d.execute_script

        def probe(js, *args):
            if js == ctl.LOGIN_OK_JS and failing == 'navigation' and 'gamedetail' in d.current_url:
                return False
            if js == {'login': ctl.LOGIN_OK_JS, 'button': ctl.ENTER_BUTTON_JS, 'hit': ctl.HIT_TEST_JS}.get(failing):
                raise RuntimeError('private-account')
            return original(js, *args)

        def fail_dispatch(*args):
            raise RuntimeError('private-account')

        monkeypatch.setattr(d, 'execute_script', probe)
        if failing == 'dispatch':
            monkeypatch.setattr(d, 'execute_cdp_cmd', fail_dispatch)
        assert not ctl.enter_game(timeout=1, ready_timeout=1)
        assert ctl.last_enter['phase'] == ('dispatch' if failing == 'dispatch' else 'pre_click')
        assert ctl.last_enter['reason'] == expected and not d.cdp_calls
        assert 'private-account' not in ''.join(logs)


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
    d.logged_in = True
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
    d2.logged_in = True
    d2.enter_button = None
    ctl2 = _ctl(d2, tmp_path)
    ctl2.enter_game(timeout=1, ready_timeout=1)
    assert ctl2.last_enter and ctl2.last_enter["reason"] == "no_button"
    # queue_timeout：排队未轮到
    d3 = FakeDriver()
    d3.logged_in = True
    d3.canvas_ready = False
    d3.queue_text = {"queued": True, "position": 16, "sample": "第16位"}
    ctl3 = _ctl(d3, tmp_path)
    ctl3.enter_game(timeout=1, ready_timeout=1)
    assert ctl3.last_enter and ctl3.last_enter["reason"] == "queue_timeout"
    reasons = [ctl.last_enter["reason"], ctl2.last_enter["reason"], ctl3.last_enter["reason"]]
    assert len(set(reasons)) == 3, f"三原因必须互相可区分：{reasons}"

"""R1 第五稿：关闭弹层前复核授权子框 + 旧二维码统一立即失效。

覆盖：
- 本人账号区域已确认但 OAuth 子框仍有安全验证 / 跨域无法判定 / 子框切换异常 → 不关闭弹层、不启动；
- 失败原因贯通执行器、runner 运行记录与面板 /api/run；
- 旧码在 login_block、登录确认、超时、新一轮开始时失效；
- 面板 /api/qrcode 与 /api/qrcode.png 对失效、缺标记、坏标记、尺寸不符、非法 PNG、符号链接一律不可见；
- 截图 CDP 异常、非法 Base64、PNG 尺寸不符 → qr_capture_failed，不写新码、不回退整图。
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from engine.start_cloud import (
    StartCloudController,
    invalidate_qr_file,
    qr_valid_marker,
)
from engine.task.executor import StartCloudExecutor, start_failure

PNG = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (87).to_bytes(4, 'big') * 2


class FakeSwitchTo:
    def __init__(self, driver: "GuardDriver") -> None:
        self.driver = driver

    def frame(self, frame: Any) -> None:
        if self.driver.mode == 'frame_error':
            raise RuntimeError('private-cross-origin-fixture')
        self.driver.depth += 1

    def parent_frame(self) -> None:
        self.driver.depth -= 1

    def default_content(self) -> None:
        self.driver.depth = 0

    def window(self, handle: str) -> None:
        pass


class GuardDriver:
    """模拟「本人区域已确认（LOGIN_OK_JS=True）+ 授权子框仍在」的跨域页面。"""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.depth = 0
        self.switch_to = FakeSwitchTo(self)
        self.close_calls: list[tuple] = []
        self.close_clicks = 0
        self.dialog_open = True
        self.frame_present = mode not in (
            'frame_gone', 'frame_gone_no_root', 'frame_gone_no_control')
        self.root_ok = mode not in ('frame_gone_no_root',)
        self.close_control = mode != 'frame_gone_no_control'

    def execute_script(self, js: str, *args: Any) -> Any:
        if js == StartCloudController.SECURITY_JS:
            return 'clear'
        if js == StartCloudController.LOGIN_OK_JS:
            return True  # 本人账号区域已出现（模拟已核实选择器）
        if js == StartCloudController.LOGIN_PENDING_JS:
            return True  # 登录身份已确认，允许关闭已知登录弹层
        if js == StartCloudController.DIALOG_ROOT_JS:
            if self.depth != 0 or not self.dialog_open or not self.root_ok:
                return None
            return 'root'
        if js == StartCloudController.QR_FRAME_JS:
            if self.mode == 'ambiguous':
                return 'ambiguous'
            if self.mode == 'hosts':
                return {'hosts': ['graph.qq.com']}
            if self.mode == 'deep':
                if self.depth == 0:
                    return ['outer', 285, 142, 715, 400]
                if self.depth == 1:
                    return ['inner', 100, 50, 300, 300]
                return ['third', 10, 10, 100, 100]
            if not self.frame_present:
                return 'pending'
            if self.mode == 'frame_then_gone':
                if self.depth != 0:
                    return 'pending'
                self.frame_present = False
                return ['frame', 285, 142, 715, 400]
            if self.depth == 0:
                return ['frame', 285, 142, 715, 400]
            return 'pending'
        if js == StartCloudController.OAUTH_SECURITY_JS:
            if self.mode == 'challenge':
                return 'security_check'
            if self.mode == 'unknown':
                return None
            return 'clear'
        if js == StartCloudController.CLOSE_DIALOG_BTN_JS:
            root = args[0] if args else None
            allow = bool(args[1]) if len(args) > 1 else False
            self.close_calls.append((root, allow))
            if not self.dialog_open:
                return 'clear'
            if not allow:
                return 'waiting'
            if not self.close_control or root is None or root != ('root' if self.root_ok else None):
                return 'waiting'
            self.close_clicks += 1
            self.frame_present = False
            self.dialog_open = False
            return 'closing'
        if js == 'return 1;':
            return 1
        return None

    def execute_cdp_cmd(self, cmd: str, params: dict[str, Any]) -> Any:
        raise AssertionError('授权复核失败时不得截图')


def _ctl(mode: str, tmp_path: Path, logs: list[str] | None = None) -> StartCloudController:
    ctl = StartCloudController(
        data_dir=tmp_path,
        qr_file=tmp_path / 'private' / 'qrcode_login.png',
        log=(logs.append if logs is not None else (lambda _: None)),
    )
    ctl.driver = GuardDriver(mode)  # type: ignore[assignment]
    return ctl


@pytest.mark.parametrize('mode,expected', [
    ('challenge', 'security_check'),
    ('unknown', 'oauth_security_probe_failed'),
    ('frame_error', 'oauth_security_probe_failed'),
    ('ambiguous', 'oauth_security_probe_failed'),
    ('hosts', 'oauth_security_probe_failed'),
    ('deep', 'oauth_security_probe_failed'),
])
def test_close_blocks_on_oauth_subframe_challenge(tmp_path: Path, mode: str, expected: str) -> None:
    """本人区域已确认 + 授权子框验证/不可判定 → 不得关闭弹层、不得启动。"""
    logs: list[str] = []
    ctl = _ctl(mode, tmp_path, logs)
    ctl.save_qr(PNG)
    assert ctl.close_login_dialog() is False
    assert ctl.login_block == expected
    assert ctl.driver.close_calls == [], '复核未通过时不得评估/执行关闭按钮'
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()
    joined = '\n'.join(logs)
    assert '授权框安全复核未通过' in joined and expected in joined
    assert 'private-cross-origin-fixture' not in joined
    assert not any('二维码路径' in line for line in logs)


def test_close_allows_verified_clear_oauth_frame(tmp_path: Path) -> None:
    """跨域子框可进入且安全判定 clear 时才允许关闭；关闭后旧码仍立即失效。"""
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)
    assert ctl.close_login_dialog() is True
    assert ctl.driver.close_clicks == 1
    assert [allow for _, allow in ctl.driver.close_calls] == [
        False, False, False, False, True, False]
    assert all(root == 'root' for root, _ in ctl.driver.close_calls)
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


def test_close_uses_confirmed_root_after_oauth_frame_disappears(tmp_path: Path) -> None:
    """本人已确认、授权框消失但外层弹层仍在：仅关闭曾复核确认的根节点。"""
    ctl = _ctl('frame_then_gone', tmp_path)
    ctl.save_qr(PNG)
    assert ctl.close_login_dialog() is True
    assert ctl.driver.close_clicks == 1
    assert ctl.driver.frame_present is False and ctl.driver.dialog_open is False
    assert [allow for _, allow in ctl.driver.close_calls].count(True) == 1
    assert all(root == 'root' for root, _ in ctl.driver.close_calls)
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


@pytest.mark.parametrize('mode,preset_root', [
    ('frame_gone', False),
    ('frame_gone_no_control', True),
])
def test_close_without_confirmed_root_or_control_stops_blocked(
        tmp_path: Path, mode: str, preset_root: bool) -> None:
    """根节点未确认或已确认根节点内无关闭控件：不猜测，13 轮后 blocked_by_overlay。"""
    ctl = _ctl(mode, tmp_path)
    if preset_root:
        ctl._dialog_root = 'root'
    ctl.save_qr(PNG)
    assert ctl.close_login_dialog() is False
    assert ctl.login_block == 'blocked_by_overlay'
    assert ctl.driver.close_clicks == 0 and ctl.driver.dialog_open is True
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


def test_qr_invalidated_on_block_and_confirmation(tmp_path: Path) -> None:
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)
    assert qr_valid_marker(ctl.qr_file).is_file()
    ctl.login_block = 'security_check'
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()

    ctl2 = _ctl('clear', tmp_path)
    ctl2.login_block = None
    ctl2.save_qr(PNG)
    assert ctl2.login_ok() is True and ctl2.login_state == 'confirmed'
    assert not ctl2.qr_file.exists() and not qr_valid_marker(ctl2.qr_file).exists()


def test_qr_invalidated_on_new_round_before_probe(tmp_path: Path, monkeypatch) -> None:
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)
    events: list[str] = []
    monkeypatch.setattr('engine.task.executor.invalidate_qr_file',
                        lambda path: events.append('invalidate') or invalidate_qr_file(path))
    ctl.login_ok = lambda: events.append('login_ok') or False  # type: ignore[method-assign]
    ctl.ensure_login_dialog = lambda: events.append('dialog') or False  # type: ignore[method-assign]
    ctl.driver_alive = lambda: True  # type: ignore[method-assign]
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    assert ex.ensure_start_login(scan_timeout=0) is False
    assert events and events[0] == 'invalidate' and events[1] == 'login_ok'
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


def test_qr_invalidated_on_scan_timeout(tmp_path: Path, monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr('time.sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)

    class Ctl:
        login_state = 'signed_out'
        login_block = None

        def driver_alive(self) -> bool:
            return True

        def login_ok(self) -> bool:
            return False

        def ensure_login_dialog(self) -> bool:
            return True

        def extract_qr(self) -> bytes:
            return PNG

        def save_qr(self, png: bytes) -> None:
            StartCloudController.save_qr(ctl, png)

    stub = Ctl()
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = stub  # type: ignore[assignment]
    ex._ensure_controller = lambda: stub  # type: ignore[method-assign]
    assert ex.ensure_start_login(scan_timeout=3) is False
    assert ex.login_failure == 'login_timeout'
    assert clock[0] >= 3
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


def test_block_reason_reaches_runner_record_and_panel_api(tmp_path: Path, monkeypatch, capsys) -> None:
    from engine.task import runner

    for mode, expected in [('challenge', 'security_check'),
                           ('unknown', 'oauth_security_probe_failed')]:
        ctl = _ctl(mode, tmp_path)
        ctl.save_qr(PNG)
        ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
        ex._controller = ctl
        ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
        monkeypatch.setattr(runner.sys, 'argv', ['runner', 'main'])
        monkeypatch.setenv('NARUTO_DATA_DIR', str(tmp_path))
        monkeypatch.setattr(runner, 'resolve_executor', lambda **kw: ex)
        monkeypatch.setattr('time.sleep', lambda _: None)
        assert runner.main() == 3
        runs = tmp_path / 'logs' / 'runs'
        active = json.loads((runs / 'active.json').read_text(encoding='utf-8'))
        record = json.loads((runs / (active['id'] + '.json')).read_text(encoding='utf-8'))
        assert record['state'] == 'blocked' and record['clicks'] == 0
        assert record['tasks'] == [dict(task='main', status='blocked',
                                        phase='pre_click', reason=expected)]
        assert f'phase=pre_click reason={expected}' in capsys.readouterr().out
        panel = load_panel(tmp_path)
        assert panel.latest_run()['tasks'][0]['reason'] == expected
        sent = _get(panel, '/api/run')
        assert sent[0] == 'json' and sent[2]['exists'] is True
        assert sent[2]['run']['tasks'][0]['reason'] == expected
        assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


def test_invalidate_qr_file_reports_removal_failure(tmp_path: Path) -> None:
    private = tmp_path / 'private'
    private.mkdir()
    qr = private / 'q.png'
    qr.write_bytes(PNG)
    qr_valid_marker(qr).mkdir()  # 标记是目录：删除与清空都无法完成
    assert invalidate_qr_file(qr) is False
    assert not qr.exists() and qr_valid_marker(qr).is_dir()
    qr2 = private / 'q2.png'
    qr2.mkdir()  # 码图是目录：无法删除
    assert invalidate_qr_file(qr2) is False
    assert qr2.is_dir()


def test_invalidation_failure_blocks_login_gate(tmp_path: Path, monkeypatch) -> None:
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)
    monkeypatch.setattr('engine.task.executor.invalidate_qr_file', lambda path: False)
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    assert ex.ensure_start_login(scan_timeout=1) is False
    assert ex.login_failure == 'qr_invalidate_failed' and not ex._login_done
    assert start_failure(ex, login=True) == ('pre_click', 'qr_invalidate_failed')


def test_login_ok_blocks_when_invalidation_fails(tmp_path: Path, monkeypatch) -> None:
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)
    monkeypatch.setattr(ctl, 'invalidate_qr', lambda: False)
    assert ctl.login_ok() is False
    assert ctl.login_block == 'qr_invalidate_failed'


def test_ensure_login_dialog_exception_invalidates_old_qr(tmp_path: Path, monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr('time.sleep', lambda s: clock.__setitem__(0, clock[0] + s))
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)

    class Ctl:
        login_state = 'signed_out'
        login_block = None

        def driver_alive(self) -> bool:
            return True

        def login_ok(self) -> bool:
            return False

        def ensure_login_dialog(self) -> bool:
            raise RuntimeError('private-dialog-boom')

    stub = Ctl()
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = stub  # type: ignore[assignment]
    ex._ensure_controller = lambda: stub  # type: ignore[method-assign]
    assert ex.ensure_start_login(scan_timeout=2) is False
    assert ex.login_failure == 'login_probe_failed'
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


def test_browser_restart_invalidates_old_qr(tmp_path: Path, monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr('time.sleep', lambda s: clock.__setitem__(0, clock[0] + s))
    ctl = _ctl('clear', tmp_path)
    ctl.save_qr(PNG)
    events: list[str] = []
    real_inv = invalidate_qr_file
    monkeypatch.setattr('engine.task.executor.invalidate_qr_file',
                        lambda path: events.append('invalidate') or real_inv(path))

    class Ctl:
        login_state = 'signed_out'
        login_block = None

        def __init__(self) -> None:
            self.alive = False

        def driver_alive(self) -> bool:
            return self.alive

        def relaunch(self, *, headless: bool = True) -> bool:
            events.append('relaunch')
            self.alive = True
            return True

        def login_ok(self) -> bool:
            return False

        def ensure_login_dialog(self) -> bool:
            return False

    stub = Ctl()
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = stub  # type: ignore[assignment]
    ex._ensure_controller = lambda: stub  # type: ignore[method-assign]
    assert ex.ensure_start_login(scan_timeout=4) is False
    assert 'relaunch' in events
    assert events[events.index('relaunch') - 1] == 'invalidate'
    assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()


# ---- 面板二维码接口 ----

def load_panel(tmp: Path) -> object:
    os.environ['NARUTO_DATA_DIR'] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        'panel_mod', str(Path(__file__).resolve().parents[1] / 'app' / 'panel' / 'panel.py'))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class FakeGet:
    def __init__(self, path: str) -> None:
        self.path = path
        self.sent = None

    def is_authed(self) -> bool:
        return True

    def send_json(self, status: int, payload: dict) -> None:
        self.sent = ('json', status, payload)

    def send_bytes(self, status: int, data: bytes, content_type: str = 'text/plain') -> None:
        self.sent = ('bytes', status, data, content_type)

    def send_text(self, status: int, body: str, content_type: str = 'text/plain') -> None:
        self.sent = ('text', status, body)

    def redirect(self, location: str, cookie: str | None = None) -> None:
        self.sent = ('redirect', location)


def _get(panel: object, path: str) -> tuple:
    handler = FakeGet(path)
    panel.Handler.do_GET(handler)  # type: ignore[attr-defined]
    return handler.sent


def _sync_marker(panel: object) -> None:
    info = panel.QR_FILE.stat()
    panel.QR_VALID.write_text(
        json.dumps({'size': info.st_size, 'mtime_ns': info.st_mtime_ns}), encoding='utf-8')


def _assert_hidden(panel: object) -> None:
    info = _get(panel, '/api/qrcode')
    assert info[0] == 'json' and info[2] == {'exists': False}
    image = _get(panel, '/api/qrcode.png')
    assert image == ('text', 404, 'not found')


def test_panel_start_task_invalidates_old_qr(tmp_path: Path, monkeypatch) -> None:
    panel = load_panel(tmp_path)
    ctl = StartCloudController(data_dir=tmp_path, qr_file=panel.QR_FILE)
    ctl.save_qr(PNG)
    order: list[str] = []
    original = panel.invalidate_qr
    monkeypatch.setattr(panel, 'invalidate_qr',
                        lambda: (order.append('invalidate'), original())[1])
    monkeypatch.setattr(panel, 'installed', lambda: True)
    monkeypatch.setattr(panel, 'TASK_NAME', {'main': '完整运行'})
    monkeypatch.setattr(panel, 'task_snapshot', lambda: {'status': 'finished', 'pid': None})
    monkeypatch.setattr(panel, 'collecting_active', lambda: False)
    monkeypatch.setattr(panel, 'cleanup_browser', lambda: order.append('cleanup'))
    monkeypatch.setattr(panel, 'py_exe', lambda: sys.executable)
    monkeypatch.setattr(panel, 'save_task', lambda state: order.append('save'))
    monkeypatch.delenv('NARUTO_BROWSER', raising=False)

    class Proc:
        pid = 4242

    monkeypatch.setattr(panel.subprocess, 'Popen',
                        lambda *a, **k: (order.append('popen'), Proc())[1])
    ok, msg = panel.start_task('main')
    assert ok is True and msg is None
    assert order[:3] == ['cleanup', 'invalidate', 'popen']
    assert not panel.QR_FILE.exists() and not panel.QR_VALID.exists()


def test_panel_qr_endpoints_require_valid_marker_and_regular_png(tmp_path: Path) -> None:
    panel = load_panel(tmp_path)
    ctl = StartCloudController(data_dir=tmp_path, qr_file=panel.QR_FILE)
    ctl.save_qr(PNG)
    assert qr_valid_marker(panel.QR_FILE).is_file()
    assert qr_valid_marker(panel.QR_FILE).stat().st_mode & 0o777 == 0o600
    info = _get(panel, '/api/qrcode')
    assert info[0] == 'json' and info[2]['exists'] is True
    image = _get(panel, '/api/qrcode.png')
    assert image == ('bytes', 200, PNG, 'image/png')

    # 失效后接口立即不可用
    invalidate_qr_file(panel.QR_FILE)
    _assert_hidden(panel)

    cases = ['missing_marker', 'bad_marker', 'mismatch', 'bad_png',
             'symlink', 'missing_qr', 'empty_marker',
             'marker_symlink', 'marker_dir']
    for case in cases:
        if cmd_ok(tmp_path, panel):
            ctl.save_qr(PNG)
        if case == 'missing_marker':
            panel.QR_VALID.unlink()
        elif case == 'bad_marker':
            panel.QR_VALID.write_text('{not json', encoding='utf-8')
        elif case == 'mismatch':
            _sync_marker(panel)
            meta = json.loads(panel.QR_VALID.read_text(encoding='utf-8'))
            meta['size'] = int(meta['size']) + 1
            panel.QR_VALID.write_text(json.dumps(meta), encoding='utf-8')
        elif case == 'bad_png':
            panel.QR_FILE.write_bytes(b'not-a-png')
            _sync_marker(panel)
        elif case == 'symlink':
            target = tmp_path / 'outside.png'
            target.write_bytes(PNG)
            panel.QR_FILE.unlink()
            panel.QR_FILE.symlink_to(target)
            _sync_marker(panel)
        elif case == 'missing_qr':
            panel.QR_FILE.unlink()
        elif case == 'empty_marker':
            panel.QR_VALID.write_bytes(b'')
        elif case == 'marker_symlink':
            target = tmp_path / 'marker_target.json'
            info2 = panel.QR_FILE.stat()
            target.write_text(json.dumps(
                {'size': info2.st_size, 'mtime_ns': info2.st_mtime_ns}), encoding='utf-8')
            panel.QR_VALID.unlink()
            panel.QR_VALID.symlink_to(target)
        elif case == 'marker_dir':
            panel.QR_VALID.unlink()
            panel.QR_VALID.mkdir()
        _assert_hidden(panel)
        invalidate_qr_file(panel.QR_FILE)


def cmd_ok(tmp_path: Path, panel: object) -> bool:
    """清理上一个坏样本后重建可用码图。"""
    try:
        if panel.QR_FILE.is_dir() and not panel.QR_FILE.is_symlink():
            shutil.rmtree(panel.QR_FILE)
        elif panel.QR_FILE.is_symlink() or panel.QR_FILE.exists():
            panel.QR_FILE.unlink()
        if panel.QR_VALID.is_dir() and not panel.QR_VALID.is_symlink():
            shutil.rmtree(panel.QR_VALID)
        elif panel.QR_VALID.is_symlink() or panel.QR_VALID.exists():
            panel.QR_VALID.unlink()
        return True
    except OSError:
        return False


def test_capture_failures_write_no_qr_and_no_full_screenshot(tmp_path: Path) -> None:
    for fault, expected in [('cdp_raise', 'qr_capture_failed'),
                            ('bad_base64', 'qr_capture_failed'),
                            ('bad_size', 'qr_capture_failed')]:
        events: list[str] = []
        clock = [0.0]
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr('time.monotonic', lambda: clock[0])
        monkeypatch.setattr('time.sleep', lambda s: clock.__setitem__(0, clock[0] + s))
        try:
            frame = ['\u5916\u90e8', 285, 142, 715, 400]

            class Driver:
                depth = 0

                @property
                def switch_to(self):
                    return self

                def frame(self, f):
                    self.depth += 1

                def parent_frame(self):
                    self.depth -= 1

                def default_content(self):
                    self.depth = 0

                def execute_script(self, js, *args):
                    if js == StartCloudController.LOGIN_OK_JS:
                        return 'authorizing'
                    if js == StartCloudController.SECURITY_JS:
                        return 'clear'
                    if js == StartCloudController.QR_IFRAME_JS:
                        return [285, 142, 715, 400]
                    if js == StartCloudController.OAUTH_SECURITY_JS:
                        return 'clear'
                    if js == StartCloudController.QR_FRAME_JS:
                        return frame if self.depth == 0 else 'pending'
                    if js == StartCloudController.QR_ELEMENT_JS:
                        return [84, 98, 87, 87]
                    if js == StartCloudController.QR_CLIP_JS:
                        return list(args[1:5])
                    if js == 'return 1;':
                        return 1
                    return None

                def get_screenshot_as_png(self):
                    events.append('full')

                def execute_cdp_cmd(self, cmd, params):
                    events.append('shot')
                    if fault == 'cdp_raise':
                        raise RuntimeError('private-cdp')
                    if fault == 'bad_base64':
                        return {'data': '***not-base64***'}
                    wrong = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (84).to_bytes(4, 'big') * 2
                    return {'data': base64.b64encode(wrong)}

            ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / 'private' / 'q.png',
                                       log=lambda _: None)
            ctl.save_qr(PNG)
            ctl.driver = Driver()
            ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
            ex._controller = ctl
            assert ex.ensure_start_login(scan_timeout=2) is False
            assert start_failure(ex, login=True) == ('pre_click', expected)
            assert events == ['shot'] and 'full' not in events
            assert not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()
        finally:
            monkeypatch.undo()


def test_panel_stop_task_invalidates_qr_and_api_hidden(tmp_path: Path, monkeypatch) -> None:
    panel = load_panel(tmp_path)
    ctl = StartCloudController(data_dir=tmp_path, qr_file=panel.QR_FILE)
    ctl.save_qr(PNG)
    assert _get(panel, '/api/qrcode')[2]['exists'] is True
    monkeypatch.setattr(panel, 'task_snapshot', lambda: {'status': 'running', 'pid': 4242})
    monkeypatch.setattr(panel, 'process_alive', lambda pid: False)
    monkeypatch.setattr(panel, 'save_task', lambda state: None)
    monkeypatch.setattr(panel.os, 'killpg', lambda *a, **k: None)
    ok, msg = panel.stop_task()
    assert ok is True and msg is None
    _assert_hidden(panel)


def test_panel_cleanup_and_account_termination_paths_invalidate_qr(tmp_path: Path, monkeypatch) -> None:
    panel = load_panel(tmp_path)
    ctl = StartCloudController(data_dir=tmp_path, qr_file=panel.QR_FILE)

    monkeypatch.setattr(panel.subprocess, 'run', lambda *a, **k: None)
    ctl.save_qr(PNG)
    panel.cleanup_browser()
    _assert_hidden(panel)

    monkeypatch.setattr(panel, 'stop_task', lambda: (False, 'mock'))
    ctl.save_qr(PNG)
    panel.account_clear()
    _assert_hidden(panel)

    monkeypatch.setattr(panel, 'installed', lambda: True)
    monkeypatch.setattr(panel, 'start_task', lambda *a, **k: (True, None))
    ctl.save_qr(PNG)
    panel.account_relogin()
    _assert_hidden(panel)


def test_panel_start_task_refuses_when_invalidation_fails(tmp_path: Path, monkeypatch) -> None:
    panel = load_panel(tmp_path)
    monkeypatch.setattr(panel, 'installed', lambda: True)
    monkeypatch.setattr(panel, 'TASK_NAME', {'main': '完整运行'})
    monkeypatch.setattr(panel, 'task_snapshot', lambda: {'status': 'finished', 'pid': None})
    monkeypatch.setattr(panel, 'collecting_active', lambda: False)
    monkeypatch.setattr(panel, 'cleanup_browser', lambda: None)
    monkeypatch.setattr(panel, 'invalidate_qr', lambda: False)
    started: list[int] = []
    monkeypatch.setattr(panel.subprocess, 'Popen', lambda *a, **k: started.append(1))
    ok, msg = panel.start_task('main')
    assert ok is False and '二维码' in msg and not started

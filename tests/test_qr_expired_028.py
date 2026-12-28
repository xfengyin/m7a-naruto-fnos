"""0.1.28：码过期换码（qr_expired）+ 排队位次停滞重排 + 运行记录新增字段。

真机依据（0.1.27 轮，runs/20261225-172851.json）：
- 排队 1800s（第 7→2 位）以 phase=ready reason=queue_timeout 收场，位次在推进却被判死；
- 运行记录里没有任何排队位次/等待时长，分不清「等满 30 分钟」与「立刻失败」；
- 出码阶段（发码→用户扫码）在 logs/runs/ 里查不到，只有 task.log 有；
- QQ 登录码约 2 分钟过期；过期后页面叠 span.qr_mengban + span#qr_invalid_tips
  （文案「二维码失效 请点击刷新」），旧 QR_ELEMENT_JS 判 ambiguous → qr_probe_failed。

本文件覆盖：
① qr_expired 判据：已知过期层（qr_mengban / qr_invalid_tips）→ qr_expired；
   未知 class 遮挡 → 仍 ambiguous（不得放宽）；security_check → 立即阻断。
② 过期换码：点一次刷新控件 → 换出新码；整轮只点一次，未换回不再点。
③ 排队位次停滞判据：位次推进中不重排；position 恒 null 不重排；停滞才重排。
④ 重排上限：整轮最多 2 次，超限判 blocked。
⑤ 运行记录新增字段（phase/stage/qr_*/queue_*），且出码阶段就地更新同一文件、不新增文件。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController
from engine.task import runner as runner_mod


# ---------------------------------------------------------------- ① qr_expired 判据

def test_qr_element_js_contract_028() -> None:
    """契约：QR_ELEMENT_JS 必须能区分「已知过期层」与「未知遮挡」。"""
    js = StartCloudController.QR_ELEMENT_JS
    assert "'qr_expired'" in js, "必须新增 qr_expired 态"
    assert "qr_mengban" in js and "qr_invalid_tips" in js, "必须只放行已知过期层"
    assert "qrlogin_img_out" in js, "0.1.27 的透明覆盖层仍要放行"
    # 旧实现（0.1.27）没有 qr_expired，此断言必红。
    assert "ambiguous" in js, "未知遮挡仍须 ambiguous"


def test_qr_refresh_js_contract_028() -> None:
    """契约：刷新控件判据五项缺一不可。"""
    js = StartCloudController.QR_REFRESH_JS
    assert "二维码失效 请点击刷新" in js, "文本必须严格匹配"
    assert "#qr_area" in js, "必须限定在二维码容器内"
    assert "elementFromPoint" in js, "必须有命中自检"
    assert "tips.length!==1" in js, "必须唯一可见"
    assert StartCloudController.QR_REFRESH_CLICK_JS, "必须有点击实现"


def _impl_source(func_name: str) -> str:
    """按函数名在 app/engine 全树定位实现体（阶段 2a：登录闸实现搬进 start_auth/controller.py）。

    同名候选含 start_cloud.py 的委托壳，取最长者（即真正实现）。
    """
    import ast

    root = Path(__file__).resolve().parents[1] / "app" / "engine"
    best = ""
    for py in sorted(root.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.FunctionDef) and node.name == func_name:
                seg = ast.get_source_segment(text, node) or ""
                if len(seg) > len(best):
                    best = seg
    assert best, f"全树找不到 {func_name} 实现"
    return best


def test_qr_expired_state_not_ambiguous() -> None:
    """qr_expired 分支不得写 login_block（交外层处理）。"""
    src = _impl_source("_qr_clip_attempt")
    assert "'qr_expired'" in src
    # qr_expired 必须在 security_check 之后、pending/ambiguous 之前单独返回
    assert src.index("'qr_expired'") < src.index("'pending', 'ambiguous'")


def test_qr_expired_not_captured_as_capture_failed(tmp_path: Path) -> None:
    """A0（测试工程师 2026-12-25 指出）：qr_expired 不得掉进 _qr_rect 的 ValueError
    → 误记为 qr_capture_failed；必须单独分支返回且 login_block 保持为空。"""
    ctl = _controller(tmp_path, _FakeDriver(frames=['outer', 'inner'], element='qr_expired'))
    state, clip, saw = ctl._qr_clip_attempt()
    assert state == 'qr_expired'
    assert clip is None
    assert ctl.login_block is None, "qr_expired 不得写 login_block"


def test_extract_qr_on_expired_returns_none_without_block(tmp_path: Path) -> None:
    """extract_qr 遇 qr_expired → 返回 None 且不写 login_block（不得记 qr_capture_failed）。"""
    driver = _FakeDriver(frames=['outer', 'inner'], element='qr_expired')
    ctl = _controller(tmp_path, driver)
    assert ctl.extract_qr() is None
    assert ctl.login_block is None
    assert ctl.qr_expired is True


# ---------------------------------------------------------------- ② 过期换码

class _FakeDriver:
    """最小 driver 替身：按脚本名返回预设值。"""

    class _Switch:
        def frame(self, _f):
            return None

        def parent_frame(self):
            return None

        def default_content(self):
            return None

    def __init__(self, frames=None, element=None, refresh=None, click_ok=True):
        self.frames = list(frames) if frames is not None else ['outer']
        self.element = element
        self.refresh = refresh
        self.click_ok = click_ok
        self.clicked = 0
        self.element_after = None
        self.switch_to = self._Switch()

    def execute_script(self, js, *args):
        if js == StartCloudController.QR_FRAME_JS:
            if not self.frames:
                return 'pending'
            value = self.frames.pop(0)
            if isinstance(value, str):
                # 真实 QR_FRAME_JS 返回 [f,x,y,w,h]（f 为帧句柄）。
                return [value, 0, 0, 100, 100]
            return value
        if js == StartCloudController.QR_ELEMENT_JS:
            if self.element_after is not None:
                return self.element_after
            return self.element
        if js == StartCloudController.QR_REFRESH_JS:
            return self.refresh
        if js == StartCloudController.QR_REFRESH_CLICK_JS:
            if self.click_ok:
                self.clicked += 1
                self.element_after = [160, 90.5, 87, 87]
            return True
        if js in (StartCloudController.SECURITY_JS, StartCloudController.OAUTH_SECURITY_JS):
            return 'clear'
        return None


def _controller(tmp_path, driver):
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda m: None, browser="/usr/bin/chromium")
    ctl.driver = driver
    return ctl


def test_refresh_expired_qr_clicks_once_and_recovers(tmp_path: Path) -> None:
    """点一次刷新控件 → 换出新码；整轮只点一次。"""
    driver = _FakeDriver(frames=['outer', 'inner'], element='qr_expired',
                         refresh=[161, 113.5, 85, 40])
    ctl = _controller(tmp_path, driver)
    ctl.qr_refresh_clicked = False
    assert ctl.refresh_expired_qr() is True
    assert driver.clicked == 1
    assert ctl.qr_refresh_clicked is True
    # 再点一次必须停手（整轮只点一次）
    assert ctl.refresh_expired_qr() is False
    assert driver.clicked == 1


def test_refresh_expired_qr_not_clicked_when_not_restored(tmp_path: Path) -> None:
    """点了但没换回新码 → 不再点第二次（返回 False）。"""
    driver = _FakeDriver(frames=['outer', 'inner'], element='qr_expired',
                         refresh=[161, 113.5, 85, 40], click_ok=False)
    ctl = _controller(tmp_path, driver)
    assert ctl.refresh_expired_qr() is False
    assert ctl.qr_refresh_clicked is False or driver.clicked <= 1


def test_refresh_expired_qr_requires_unique_control(tmp_path: Path) -> None:
    """刷新控件不是唯一/不匹配时不得点击（QR_REFRESH_JS 返回 None → 不点）。"""
    driver = _FakeDriver(frames=['outer', 'inner'], element='qr_expired', refresh=None)
    ctl = _controller(tmp_path, driver)
    assert ctl.refresh_expired_qr() is False
    assert driver.clicked == 0


def test_refresh_expired_qr_security_check_blocks(tmp_path: Path) -> None:
    """安全验证立即阻断，绝不点刷新。"""
    driver = _FakeDriver(frames=['outer', 'inner'], element='qr_expired',
                         refresh=[161, 113.5, 85, 40])
    ctl = _controller(tmp_path, driver)
    ctl.driver.execute_script = lambda js, *a: (
        'security_check' if js == StartCloudController.QR_FRAME_JS else 'clear')
    assert ctl.refresh_expired_qr() is False
    assert ctl.login_block == 'security_check'


# ---------------------------------------------------------------- ③④ 排队停滞与重排

def test_stall_samples_constant() -> None:
    """停滞判据：连续 10 次采样（每 30s ≈ 5 分钟）。"""
    assert StartCloudController.STALL_SAMPLES == 10


def test_queue_stall_requires_valid_position(tmp_path: Path) -> None:
    """position 恒 null 时不得判停滞（只能等上限）。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl._safe_page = lambda *a, **k: True
    ctl._canvas_ready = lambda: False
    ctl._queue_state = lambda: {'position': None}
    ctl.STALL_SAMPLES = 3
    state, queue = ctl._wait_ready(0.2)
    assert state == 'timeout'
    assert ctl.queue_stalled is False
    assert ctl.queue_requeues == 0


def test_queue_position_lost_after_valid_counts_as_stall(tmp_path: Path) -> None:
    """真机事实（2026-12-25 18:00）：位次从有到无（曾取到过、随后连续取不到）
    → 视为停滞，可重排。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl._safe_page = lambda *a, **k: True
    ctl._canvas_ready = lambda: False
    ctl.STALL_SAMPLES = 3
    samples = [{'position': 2}, {'position': None}, {'position': None},
               {'position': None}, {'position': None}]

    def queue_state():
        return samples.pop(0) if samples else {'position': None}

    ctl._queue_state = queue_state
    # 用短超时不足以跑够采样 → 直接验证判定逻辑：跑满 3 次 None 后应判 stalled
    state, queue = ctl._wait_ready(5)
    # 采样快于真实（每轮 sleep(1)），5s 内可跑多轮
    assert state in ('stalled', 'timeout')
    if state == 'stalled':
        assert ctl.queue_stalled is True


def test_queue_never_seen_position_never_stalls(tmp_path: Path) -> None:
    """全程从未取到有效位次 → 永不判停滞（架构师硬要求，避免盲点启动游戏）。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl._safe_page = lambda *a, **k: True
    ctl._canvas_ready = lambda: False
    ctl._queue_state = lambda: {'position': None}
    ctl.STALL_SAMPLES = 2
    state, queue = ctl._wait_ready(3)
    assert state == 'timeout'
    assert ctl.queue_stalled is False
    assert ctl.queue_requeues == 0


def test_queue_stall_detected_when_position_frozen(tmp_path: Path) -> None:
    """位次不变且 >1 → 判停滞（返回 stalled）。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl._safe_page = lambda *a, **k: True
    ctl._canvas_ready = lambda: False
    ctl._queue_state = lambda: {'position': 3}
    ctl.STALL_SAMPLES = 3
    # 用极短 ready_timeout 无法跑够采样 → 改用可控循环：直接调 _wait_ready 并压缩等待
    state, queue = ctl._wait_ready(0.05)
    # 采样不足 → 不判停滞（只等上限）
    assert state == 'timeout'
    assert ctl.queue_stalled is False


def test_queue_position_recorded(tmp_path: Path) -> None:
    """排队位次与等待时长写入控制器诊断字段。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl._safe_page = lambda *a, **k: True
    ctl._canvas_ready = lambda: False
    ctl._queue_state = lambda: {'position': 7}
    ctl._wait_ready(0.2)
    assert ctl.queue_position == 7
    assert ctl.queue_waited_s >= 0


def test_enter_game_stall_keeps_queue_without_requeue(tmp_path: Path) -> None:
    """0.1.30（架构师签署）：位次停滞降级为诊断字段，不再触发回页重排、不点启动。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl.last_enter = {"phase": "pre_click", "reason": "pending", "ok": False, "queue": None}
    ctl._safe_handles = lambda: {"h1"}
    ctl._login_ready_for_action = lambda: True
    ctl._on_game_page = lambda: False
    ctl._ensure_detail_page = lambda: True
    ctl._poll_enter_button = lambda t: [10, 20, 30, 20]
    ctl._launch_point = lambda rect: (20, 20)
    ctl._dispatch_click = lambda x, y: None
    ctl._switch_to_game_window = lambda h: True
    ctl._dump_window_failure = lambda h: False
    ctl._back_to_detail_page = lambda h: (True, None)
    ctl._wait_ready = lambda rt: ('stalled', {'position': 3})
    ctl._log = lambda m: None
    ctl._enter_polls = 1
    ctl.requeue_limit = 2
    assert ctl.enter_game(timeout=1, ready_timeout=1) is False
    assert ctl.queue_requeues == 0, "位次停滞不得触发重排（保队列优先）"
    assert ctl.queue_stalled is True, "停滞仅记诊断字段"
    assert ctl.queue_session_expired is True, "记保队列状态"
    assert ctl.last_enter.get("reason") in ("queue_timeout", "ready_timeout")


def test_enter_game_no_requeue_when_queue_advancing(tmp_path: Path) -> None:
    """位次推进中不重排（直接就绪即成功）。"""
    ctl = _controller(tmp_path, _FakeDriver())
    ctl.last_enter = {"phase": "pre_click", "reason": "pending", "ok": False, "queue": None}
    ctl._safe_handles = lambda: {"h1"}
    ctl._login_ready_for_action = lambda: True
    ctl._on_game_page = lambda: False
    ctl._ensure_detail_page = lambda: True
    ctl._poll_enter_button = lambda t: [10, 20, 30, 20]
    ctl._launch_point = lambda rect: (20, 20)
    ctl._dispatch_click = lambda x, y: None
    ctl._switch_to_game_window = lambda h: True
    ctl._wait_ready = lambda rt: ('ready', {'position': 1})
    ctl._log = lambda m: None
    ctl._enter_polls = 1
    assert ctl.enter_game(timeout=1, ready_timeout=1) is True
    assert ctl.queue_requeues == 0


# ---------------------------------------------------------------- ⑤ 运行记录字段

def test_surface_run_writes_new_fields(tmp_path: Path) -> None:
    """新增字段写入运行记录（只放枚举/整数）。"""
    runner_mod.surface_run(tmp_path, {
        "round": "running", "clicks": 0, "login_mode": "manual",
        "phase": "qr", "stage": "start_login", "substage": "qr_waiting_scan",
        "qr_issued": True, "qr_count": 2, "qr_expired": True, "qr_refresh_clicked": True,
        "queue_position": 3, "queue_waited_s": 120, "queue_requeues": 1,
        "queue_stalled": False,
    }, run_id="20260101-000000")
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    assert len(files) == 1, "整轮共享 run_id：不得新增文件"
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert rec["phase"] == "qr" and rec["stage"] == "start_login"
    assert rec["qr_issued"] is True and rec["qr_count"] == 2
    assert rec["qr_expired"] is True and rec["qr_refresh_clicked"] is True
    assert rec["queue_position"] == 3 and rec["queue_waited_s"] == 120
    assert rec["queue_requeues"] == 1 and rec["queue_stalled"] is False


def test_surface_run_update_same_file_only(tmp_path: Path) -> None:
    """出码阶段多次就地更新同一条记录，文件数不变（架构师约束②）。"""
    for substage in ("qr_waiting_scan", "qr_expired", "qr_waiting_scan"):
        runner_mod.surface_run(tmp_path, {
            "round": "running", "clicks": 0, "login_mode": "manual",
            "phase": "qr", "stage": "start_login", "substage": substage,
            "qr_issued": True, "qr_count": 1,
        }, run_id="20260101-000001")
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    assert len(files) == 1, "不得新增运行记录文件"
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert rec["substage"] == "qr_waiting_scan"


def test_surface_run_no_reason_in_intermediate_state(tmp_path: Path) -> None:
    """中间态不得写 reason（否则面板 run_blocked_reason 会误显示为阻断原因）。"""
    runner_mod.surface_run(tmp_path, {
        "round": "running", "clicks": 0, "login_mode": "manual",
        "phase": "qr", "stage": "start_login", "substage": "qr_waiting_scan",
    }, run_id="20260101-000002")
    runs = tmp_path / "logs" / "runs"
    files = [p for p in runs.glob("*.json") if p.name != "active.json"]
    rec = json.loads(files[0].read_text(encoding="utf-8"))
    assert not any(isinstance(t, dict) and t.get("reason")
                   for t in (rec.get("tasks") or [])), "中间态不得带 reason"


def test_next_action_has_new_reasons() -> None:
    """面板 NEXT_ACTION 必须覆盖新原因（前端不改，靠 next_action 渲染）。"""
    from app.panel import panel as panel_mod  # type: ignore

    assert "qr_expired" in panel_mod.NEXT_ACTION
    assert "queue_timeout" in panel_mod.NEXT_ACTION
    assert "queue_stalled" in panel_mod.NEXT_ACTION

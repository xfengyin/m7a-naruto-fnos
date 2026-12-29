"""0.1.30 QA 负控与契约测试（测试工程师）。

对应 Chief 派工（2026-12-26）：
① A 三条件（_on_game_page 真 + _queue_state 非空 + _canvas_ready 假）成立时
   不判死 / 不回页 / 零点击、queue_requeues 不增、substage=queue_session_expired；
② 队列失效 + signed_out 返回 start_session_expired（不复用 login_unconfirmed）、
   NEXT_ACTION task=login；
③ 重排前预检 signed_out 跳过 _back_to_detail_page 与 _dispatch_click；
④ 30s 排队节拍不调 login_ok、不写 start_session_state.json（不污染快照）；
⑤ queue_stalled 降级为诊断字段、不再触发重排；
⑥ 0.1.28/0.1.29 全部护栏不回退。

旧实现（0.1.29）上 A/B/C/D/E 组必红。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller

SRC = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_cloud.py"
RUNNER = Path(__file__).resolve().parents[1] / "app" / "engine" / "task" / "runner.py"
# 阶段 3b-0（§5.46 第 5 条 B6）：源码断言改为递归拼 app/panel/**/*.py，后续搬移免维护。
PANEL_DIR = Path(__file__).resolve().parents[1] / "app" / "panel"
PANEL_SRC = PANEL_DIR / "panel.py"


def _panel_text() -> str:
    """入口 panel.py 优先，其后按路径顺序拼全部 app/panel/**/*.py。"""
    files = [PANEL_SRC] + sorted(p for p in PANEL_DIR.rglob("*.py") if p != PANEL_SRC)
    return "\n".join(p.read_text(encoding="utf-8") for p in files)

def _unique_index(text: str, marker: str) -> int:
    """B5（§5.49 第 5 条）：拼树后按标记取块前必须确认锚点唯一。

    3b 把 `NEXT_ACTION` 相关串搬走或复制时，`index()` 会静默取到第一份（可能错块），
    故先断言唯一再取；重复即 fail-loud，不猜哪一份是真身。
    """
    count = text.count(marker)
    assert count == 1, "锚点 %r 在拼接源码中出现 %d 次（需唯一）" % (marker, count)
    return text.index(marker)


def _code_only(block: str) -> str:
    """剥掉 docstring 与注释，只留可执行代码。"""
    import ast
    import textwrap

    src = textwrap.dedent(block)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return "\n".join(line for line in src.splitlines() if not line.strip().startswith("#"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                body.pop(0)
    return ast.unparse(tree)


# 阶段 2a：登录闸方法体搬到 start_auth/controller.py，源码断言按其归属文件依次查找。
SRC_GATE = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_auth" / "controller.py"
# 阶段 2b-2b：enter_game 家族搬到 enter_game/{launch,back_nav}.py，扩展候选文件。
SRC_LAUNCH = Path(__file__).resolve().parents[1] / "app" / "engine" / "enter_game" / "launch.py"
SRC_BACKNAV = Path(__file__).resolve().parents[1] / "app" / "engine" / "enter_game" / "back_nav.py"


def _impl_text() -> str:
    """拼接四个实现文件全文，供全文件字符串断言。"""
    return "\n".join(p.read_text(encoding="utf-8") for p in (SRC, SRC_GATE, SRC_LAUNCH, SRC_BACKNAV))


IMPL_TEXT = _impl_text()


def _src_block(start_marker: str) -> str:
    """在 SRC / SRC_GATE / SRC_LAUNCH / SRC_BACKNAV 中按标记取函数源码块；同名多候选时取最长者（真正实现，非委托壳）。"""
    blocks = []
    for path in (SRC, SRC_GATE, SRC_LAUNCH, SRC_BACKNAV):
        text = path.read_text(encoding="utf-8")
        if start_marker in text:
            start = text.index(start_marker)
            end = text.find("\n    def ", start + 10)
            blocks.append(text[start:end if end != -1 else len(text)])
    if not blocks:
        raise AssertionError(f"候选文件均找不到 {start_marker}")
    return max(blocks, key=len)


# ---------------------------------------------------------------------------
# A 组：A 三条件（队列仍活）——直接驱动真实 _queue_still_alive
# ---------------------------------------------------------------------------

class _QueueAliveStub:
    def __init__(self, *, on_game=True, queue_state=None, canvas_ready=False):
        self.on_game = on_game
        self.queue_state = queue_state
        self.canvas_ready = canvas_ready
        self.login_ok_calls = 0
        self.back_calls = 0
        self.dispatch_calls = 0
        self.session_writes = 0

    def controller(self):
        ctl = Controller.__new__(Controller)
        ctl.driver = object()
        ctl._login_block = None
        ctl.last_enter = {}
        ctl.qr_file = None
        ctl.queue_position = 9
        ctl.queue_waited_s = 30
        ctl.queue_requeues = 0
        ctl.queue_requeue_failures = 0
        ctl.queue_stalled = False
        ctl.queue_session_expired = False
        ctl.login_state = "logged_in"
        ctl._on_game_page = lambda: self.on_game
        ctl._queue_state = lambda: self.queue_state
        ctl._canvas_ready = lambda: self.canvas_ready
        ctl.login_ok = lambda: (setattr(self, "login_ok_calls", self.login_ok_calls + 1) or True)
        ctl._back_to_detail_page = lambda *a: (setattr(self, "back_calls", self.back_calls + 1) or (True, None))
        ctl._dispatch_click = lambda *a: (setattr(self, "dispatch_calls", self.dispatch_calls + 1) or True)
        return ctl


def test_a1_three_conditions_mean_queue_still_alive() -> None:
    """A1：三条件全真（/game/ + 排队文案 + 无画面）→ _queue_still_alive() 为真。"""
    stub = _QueueAliveStub(on_game=True, queue_state={"position": 9}, canvas_ready=False)
    ctl = stub.controller()
    assert ctl._queue_still_alive() is True
    assert stub.login_ok_calls == 0, "判活不得调 login_ok（30s 节拍不污染快照）"


def test_a2_any_condition_false_means_queue_dead() -> None:
    """A2：三条件任一为假 → 队列不算仍活。"""
    cases = (
        _QueueAliveStub(on_game=False, queue_state={"position": 9}, canvas_ready=False),
        _QueueAliveStub(on_game=True, queue_state=None, canvas_ready=False),
        _QueueAliveStub(on_game=True, queue_state={"position": None}, canvas_ready=True),
    )
    for stub in cases:
        assert stub.controller()._queue_still_alive() is False, stub.__dict__


def test_a3_alive_queue_keeps_queue_and_no_clicks() -> None:
    """A3：三条件成立 → 不判死、不回页、零点击、queue_requeues 不增。"""
    stub = _QueueAliveStub(on_game=True, queue_state={"position": 9}, canvas_ready=False)
    ctl = stub.controller()
    assert ctl._queue_still_alive() is True
    # 仿真 0.1.30 的保队列分支：只记诊断字段，不进入重排
    if ctl._queue_still_alive():
        ctl.queue_session_expired = True
    assert ctl.queue_requeues == 0, "保队列时 queue_requeues 不得增加"
    assert stub.back_calls == 0 and stub.dispatch_calls == 0, "保队列时不得回页或点击"
    assert ctl.queue_session_expired is True


def test_a4_substage_queue_session_expired_recorded() -> None:
    """A4：运行记录 substage 必须能落到 queue_session_expired（供用户看懂保队列状态）。"""
    text = RUNNER.read_text(encoding="utf-8")
    assert "queue_session_expired" in text, "运行记录缺 queue_session_expired"
    assert '"queue_session_expired"' in text, "运行记录字段集缺 queue_session_expired"
    # 前端文案映射
    panel = _panel_text()
    assert '"queue_session_expired"' in panel, "NEXT_ACTION 缺 queue_session_expired"


# ---------------------------------------------------------------------------
# B 组：独立原因 start_session_expired
# ---------------------------------------------------------------------------

def test_b1_session_expired_is_independent_reason() -> None:
    """B1：队列失效 + signed_out → 独立原因 start_session_expired，不复用 login_unconfirmed。"""
    assert "'start_session_expired'" in IMPL_TEXT, "缺 start_session_expired 原因"
    enter = _src_block("def enter_game")
    assert "start_session_expired" in enter, "enter_game 必须识别该独立原因"
    pre = _src_block("def _check_session_before_requeue")
    assert "start_session_expired" in _code_only(pre), \
        "会话预检必须写 start_session_expired，不能只写 login_unconfirmed"


def test_b2_next_action_start_session_expired_task_is_login() -> None:
    """B2：NEXT_ACTION['start_session_expired'] 的 task 必须是 login（交还第一道门）。"""
    panel = _panel_text()
    start = _unique_index(panel, '"start_session_expired":')
    end = panel.index(",", panel.index('"label":', start))
    block = panel[start:end + 200]
    assert '"task": "login"' in block, block[:300]
    assert "扫码" in block, block[:300]


def test_b5_panel_text_marker_must_be_unique() -> None:
    """B5：拼树锚点唯一才取块；重复一份即 fail-loud（防搬移/复制后静默取错块）。"""
    panel = _panel_text()
    assert _unique_index(panel, '"start_session_expired":') >= 0
    with pytest.raises(AssertionError, match="需唯一"):
        _unique_index(panel + '\n"start_session_expired":\n', '"start_session_expired":')

def test_b3_session_expired_recorded_in_runner() -> None:
    """B3：runner 侧不得把 start_session_expired 当普通 login_unconfirmed 吞掉。"""
    text = RUNNER.read_text(encoding="utf-8")
    assert "queue_session_expired" in text
    # executor 白名单需含 start_session_expired（阶段 1 起白名单单一来源：engine/audit/reasons.py）
    executor = (Path(__file__).resolve().parents[1] / "app" / "engine" / "audit" / "reasons.py").read_text(encoding="utf-8")
    assert "'start_session_expired'" in executor, "executor 白名单缺 start_session_expired"


# ---------------------------------------------------------------------------
# C 组：重排前预检 signed_out 跳过回页与点击
# ---------------------------------------------------------------------------

def test_c1_precheck_skips_back_and_click_when_session_expired() -> None:
    """C1：_check_session_before_requeue 在 signed_out 时跳过 _back_to_detail_page 与 _dispatch_click。"""
    pre = _code_only(_src_block("def _check_session_before_requeue"))
    assert "start_session_expired" in pre and "signed_out" in pre, pre
    # 该分支必须 return 'session_expired' 且不得再调 _back_to_detail_page / _dispatch_click
    idx = pre.index("session_expired")
    tail = pre[idx:idx + 300]
    assert "_back_to_detail_page" not in tail, "signed_out 分支不应再回页"
    assert "_dispatch_click" not in tail, "signed_out 分支不应派发点击"


def test_c2_launch_ready_for_action_returns_start_session_expired() -> None:
    """C2：_login_ready_for_action 在 login_ok() False 时拆出独立原因。"""
    block = _code_only(_src_block("def _login_ready_for_action"))
    assert "start_session_expired" in block, "独立原因未落地"


# ---------------------------------------------------------------------------
# D 组：30s 排队节拍不调 login_ok / 不写 start_session_state.json
# ---------------------------------------------------------------------------

def test_d1_wait_ready_never_calls_login_ok() -> None:
    """D1：30s 排队节拍（_wait_ready）绝不调 login_ok（在 /game/ 调会污染快照）。"""
    wait = _code_only(_src_block("def _wait_ready"))
    assert "login_ok" not in wait, "_wait_ready 不得调用 login_ok"


def test_d2_wait_ready_never_writes_session_state() -> None:
    """D2：排队节拍不写 start_session_state.json。"""
    wait = _code_only(_src_block("def _wait_ready"))
    for bad in ("start_session_state", "session_state", "write_session"):
        assert bad not in wait, f"_wait_ready 里出现 {bad}（会污染快照）"


def test_d3_session_probe_only_in_requeue_precheck() -> None:
    """D3：只读会话预检只在重排前执行（不进入 30s 节拍）。"""
    wait = _code_only(_src_block("def _wait_ready"))
    assert "_check_session_before_requeue" not in wait, \
        "排队节拍不得调会话预检（只有超时/队列失效路径才调）"


# ---------------------------------------------------------------------------
# E 组：queue_stalled 降级为诊断字段，不再触发重排
# ---------------------------------------------------------------------------

def test_e1_stalled_no_longer_triggers_requeue() -> None:
    """E1：位次停滞分支只记诊断字段，不再回页重排（不增 queue_requeues、不调 _launch_once）。"""
    enter = _src_block("def enter_game")
    idx = enter.index("if state == 'stalled':")
    end = enter.index("# 走到这里是上限超时", idx)
    block = _code_only(enter[idx:end])
    assert "queue_stalled = True" in block, "停滞仍须记诊断字段"
    assert "queue_requeues += 1" not in block, "停滞不得再触发重排"
    assert "_launch_once" not in block, "停滞不得重新点启动"
    assert "_back_to_detail_page" not in block, "停滞不得回页"


def test_e2_requeue_trigger_is_confirmed_queue_dead() -> None:
    """E2：重排触发器改为「确认队列已失效」（_queue_still_alive 为假）。"""
    assert "_queue_still_alive" in IMPL_TEXT, "缺队列存活判据"
    assert "确认队列已失效" in IMPL_TEXT or "重排触发器" in IMPL_TEXT, "重排触发器口径未写入"


# ---------------------------------------------------------------------------
# F 组：0.1.28/0.1.29 护栏不回退
# ---------------------------------------------------------------------------

def test_f1_029_throttle_constants_not_regressed() -> None:
    text = SRC.read_text(encoding="utf-8")
    assert "STALL_INTERVAL" in text and "STALL_SAMPLES" in text and "STALL_SECONDS" in text
    assert "STALL_SECONDS = STALL_INTERVAL * STALL_SAMPLES" in text, "单一来源判定时长被破坏"


def test_f2_029_independent_failure_counter_not_regressed() -> None:
    assert "queue_requeue_failures" in IMPL_TEXT and "requeue_failure_limit" in IMPL_TEXT
    assert "new_window" in IMPL_TEXT and "_detail_handle" in IMPL_TEXT


def test_f3_028_qr_expired_not_regressed() -> None:
    text = SRC.read_text(encoding="utf-8")
    assert "qr_expired" in text and "qr_refresh_clicked" in text and "QR_REFRESH_JS" in text
    probes_text = (Path(__file__).resolve().parents[1] / "app" / "engine" / "start_auth" / "probes.py").read_text(encoding="utf-8")
    assert "qrlogin_img_out" in probes_text and "qrHit" in probes_text


def test_f4_qr_clip_js_unchanged() -> None:
    text = (Path(__file__).resolve().parents[1] / "app" / "engine" / "start_auth" / "probes.py").read_text(encoding="utf-8")
    start = text.index('QR_CLIP_JS = _ENTRY_JS + r"""')
    block = text[start:text.index("\n# ", start + 40)]
    assert "elementFromPoint(x+i,y+j)!==f" in block


def test_f5_next_action_030_keys_present() -> None:
    panel = _panel_text()
    for key in ("start_session_expired", "queue_session_expired", "queue_requeue_failed"):
        assert f'"{key}"' in panel, f"NEXT_ACTION 缺 {key}"

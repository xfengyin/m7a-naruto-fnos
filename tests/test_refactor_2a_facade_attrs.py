"""阶段 2a 守卫 C50 / C51：属性面写后语义与执行器状态重置。

与门禁的分工（CHIEF-rulings §5.24）：
  - `scripts/check_facade_parity.py` 做**静态/结构**断言（属性集合、W-1..W-5 的结构化校验）；
  - 本文件做**运行时语义**断言（真实构造对象、真实调用序），两者独立、互为交叉验证。

C50（§5.20 第 3 条）：`StartCloudController` 的属性名集合与写后语义——
重点保 `login_block` setter 的非空即 `invalidate_qr()` 副作用，以及
`_login_block` / `_dialog_root` / `_detail_handle` / `_launched` 四处私有名直写的可见性。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller

#: 测试侧会读写的实例属性（属性面基准的一部分；常量变更须配负控证据）。
ATTRS = (
    "data_dir", "qr_file", "browser", "profile_dir", "debug_port", "driver", "last_enter",
    "login_state", "login_reused", "qr_expired", "qr_refresh_clicked", "queue_position",
    "queue_waited_s", "queue_requeues", "queue_stalled", "queue_requeue_failures",
    "requeue_limit", "requeue_failure_limit", "_detail_handle", "queue_session_expired",
    "progress_callback", "_launched", "_login_miss", "_login_block", "_dialog_root", "_log",
)


def _bare_controller(tmp_path: Path) -> Controller:
    """只替换外部依赖的最小控制器：用 __new__ 跳过 __init__（既有测试同一手法）。"""
    ctl = Controller.__new__(Controller)
    ctl.data_dir = tmp_path
    ctl.qr_file = tmp_path / "private" / "q.png"
    ctl.browser = None
    ctl.profile_dir = tmp_path / "browser" / "profile"
    ctl.debug_port = 9222
    ctl.driver = None
    ctl.last_enter = None
    ctl.login_state = "unknown"
    ctl.login_reused = False
    ctl.qr_expired = False
    ctl.qr_refresh_clicked = False
    ctl.queue_position = None
    ctl.queue_waited_s = 0
    ctl.queue_requeues = 0
    ctl.queue_stalled = False
    ctl.queue_requeue_failures = 0
    ctl.requeue_limit = 2
    ctl.requeue_failure_limit = 2
    ctl.queue_session_expired = False
    ctl.progress_callback = None
    ctl._launched = False
    ctl._login_miss = 0
    ctl._login_block = None
    ctl._dialog_root = None
    ctl._detail_handle = None
    ctl._log = lambda msg: None
    return ctl


@pytest.mark.parametrize("name", ATTRS)
def test_c50_attribute_is_readable_and_writable(name: str, tmp_path: Path) -> None:
    """每个既有属性都可读可写（不得被搬进别的对象而丢掉门面）。"""
    ctl = _bare_controller(tmp_path)
    assert hasattr(ctl, name), f"属性 {name} 在门面上不可读写"


@pytest.mark.parametrize("name", ["driver", "last_enter", "_dialog_root", "_detail_handle"])
def test_c50_write_then_read_back_same_object(name: str, tmp_path: Path) -> None:
    """写入直达：读回必须是同一对象（委托壳不得吞掉赋值或改写身份）。"""
    ctl = _bare_controller(tmp_path)
    sentinel = object()
    setattr(ctl, name, sentinel)
    assert getattr(ctl, name) is sentinel, f"{name} 写后读回不是同一对象"


@pytest.mark.parametrize("name,value", [("login_state", "signed_out"), ("login_reused", True),
                                        ("qr_expired", True), ("qr_refresh_clicked", True),
                                        ("queue_position", 3), ("queue_stalled", True)])
def test_c50_scalar_roundtrip(name: str, value: object, tmp_path: Path) -> None:
    ctl = _bare_controller(tmp_path)
    setattr(ctl, name, value)
    assert getattr(ctl, name) == value


def test_c50_private_login_block_visible_via_property(tmp_path: Path) -> None:
    """私有名直写与 property 同源：写 `_login_block` 必须从 `login_block` 读回。"""
    ctl = _bare_controller(tmp_path)
    ctl._login_block = "security_check"
    assert ctl.login_block == "security_check"


def test_c50_login_block_setter_invalidates_once_when_non_empty(tmp_path: Path) -> None:
    """非空即作废旧码，且恰好一次。"""
    ctl = _bare_controller(tmp_path)
    calls: list[int] = []
    ctl.invalidate_qr = lambda: calls.append(1)  # 实例级替换，避免真实删文件

    ctl.login_block = "security_check"
    assert calls == [1], f"非空时应恰好调用 1 次 invalidate_qr，实际 {len(calls)} 次"
    assert ctl.login_block == "security_check"


def test_c50_login_block_setter_does_not_invalidate_when_none(tmp_path: Path) -> None:
    """置 None 不触发作废。"""
    ctl = _bare_controller(tmp_path)
    calls: list[int] = []
    ctl.invalidate_qr = lambda: calls.append(1)

    ctl.login_block = None
    assert calls == [], "置 None 不应调用 invalidate_qr"
    assert ctl.login_block is None


# ---------------------------------------------------------------------------
# C51：executor 每轮状态重置
# ---------------------------------------------------------------------------

_RESET_FIELDS = (
    ("_login_done", False),
    ("login_failure", "login_timeout"),
    ("_qr_saved", False),
    ("_qr_saved_at", None),
    ("qr_expired", False),
    ("qr_refresh_clicked", False),
    ("login_reused", False),
)


class _StubCtl:
    """只提供 ensure_start_login 需要的闸门动作，全部立即失败（不触网/不点浏览器）。"""

    login_block = None

    def driver_alive(self) -> bool:
        return True

    def login_ok(self) -> bool:
        return False

    def ensure_login_dialog(self) -> bool:
        return False

    def close_login_dialog(self) -> bool:
        return False


def test_c51_ensure_start_login_resets_executor_state_each_round(tmp_path: Path) -> None:
    """连续两轮：第二轮开始时各重置字段回到初值（不得残留上一轮状态）。"""
    from engine.task.executor import StartCloudExecutor

    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = _StubCtl()  # type: ignore[assignment]
    ex._ensure_controller = lambda: _StubCtl()  # type: ignore[method-assign]

    assert ex.ensure_start_login(scan_timeout=0) is False

    # 弄脏，模拟上一轮残留
    ex._login_done = True
    ex.login_failure = "stale_reason"
    ex._qr_saved = True
    ex._qr_saved_at = 12345.0
    ex.qr_expired = True
    ex.qr_refresh_clicked = True
    ex.login_reused = True

    assert ex.ensure_start_login(scan_timeout=0) is False
    for name, expected in _RESET_FIELDS:
        actual = getattr(ex, name)
        assert actual == expected, f"第二轮未重置 {name}: {actual!r} != {expected!r}"


def test_c51_reset_fields_are_the_contract_set() -> None:
    """契约集合本身被钉住：字段增减必须显式修改本用例（并配负控）。"""
    import ast

    src = Path(__file__).resolve().parents[1] / "app" / "engine" / "task" / "executor.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "ensure_start_login")
    assigned = set()
    for n in ast.walk(func):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) \
                and n.value.id == "self" and isinstance(n.ctx, ast.Store):
            assigned.add(n.attr)
    expected = {name for name, _ in _RESET_FIELDS}
    assert assigned == expected, (
        f"executor.ensure_start_login 重置字段集合漂移："
        f"缺失 {sorted(expected - assigned)} / 多出 {sorted(assigned - expected)}")

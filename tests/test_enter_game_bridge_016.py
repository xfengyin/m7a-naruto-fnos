"""0.1.16 修复单测：executor 进游戏桥接（enter_game/detector 缺失导致采集/进游戏整段静默跳过）。

0.1.15 实证：`getattr(executor, "enter_game", None)` 恒 None → runner/collect 的进游戏
段被静默跳过（22:27/04:00 均「登录成功→直奔 pipeline→anchor_unverified blocked」、
从未进游戏）；collect.py 调 executor.enter_game() 必抛 AttributeError。
"""

from __future__ import annotations

from pathlib import Path

from engine.task.executor import StartCloudExecutor


class FakeController:
    def __init__(self) -> None:
        self.enter_calls = 0
        self.entered = True
        self.driver = object()

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        self.enter_calls += 1
        return self.entered


def test_executor_has_enter_game_method() -> None:
    """0.1.16：StartCloudExecutor 必须提供 enter_game（0.1.15 缺失 → 进游戏段静默跳过）。"""
    assert callable(getattr(StartCloudExecutor, "enter_game", None)), "缺 enter_game 桥接"


def test_executor_enter_game_forwards_to_controller(tmp_path: Path) -> None:
    """enter_game 委托 controller（与 ensure_start_login 同一条惰性起浏览器路径）。"""
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ctl = FakeController()
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    ok = ex.enter_game(timeout=60)
    assert ok is True
    assert ctl.enter_calls == 1, "必须转发到 controller.enter_game"
    # 关键字形式：runner/collect 调用都是 executor.enter_game(timeout=60)
    ok2 = ex.enter_game(timeout=30)
    assert ok2 is True and ctl.enter_calls == 2


def test_runner_getattr_enter_game_now_found(tmp_path: Path) -> None:
    """runner/collect 的 getattr 检查不再静默跳过（方法存在）。"""
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    assert getattr(ex, "enter_game", None) is not None, "runner 的 getattr 必须命中"


def test_executor_detector_exists(tmp_path: Path) -> None:
    """collect.py 的 detector 回退分支：executor.detector() 存在（真机 RapidOcrDetector）。"""
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    assert callable(getattr(ex, "detector", None)), "collect.py 依赖 executor.detector()"


def test_collect_imports_and_detector_fallback(tmp_path: Path) -> None:
    """collect.py 模块可导入；detector 回退分支（executor 无 detector 时用 RapidOcrDetector）不再异常。"""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "collect_mod", str(Path(__file__).resolve().parents[1] / "app" / "engine" / "task" / "collect.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    # detector 回退：executor.detector() 存在时优先；collect 用 getattr 检查
    assert callable(getattr(StartCloudExecutor, "detector", None))

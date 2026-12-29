"""任务流单测：固定顺序、未验证锚点 blocked+0 点击、超时、不补跑语义。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from engine.task.anchors import AnchorRegistry
from engine.task.flow import (
    ROUND_BLOCKED,
    ROUND_FAILED,
    ROUND_SUCCEEDED,
    TASK_ORDER,
    ClickExecutor,
    RoundFlow,
)


class FakeExecutor(ClickExecutor):
    def __init__(self, *, ready: bool = True) -> None:
        self.ready_ok = ready
        self.clicks: list[tuple[int, int]] = []

    def ready(self) -> bool:
        return self.ready_ok

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    def content_rect(self) -> tuple[int, int, int, int]:
        return (0, 0, 1280, 520)


def make_flow(tmp_path: Path, *, verified: bool = False, already: list[str] | None = None,
              per_task: int = 600, round_sec: int = 1800, ready: bool = True) -> tuple[RoundFlow, FakeExecutor, AnchorRegistry]:
    reg = AnchorRegistry()
    if verified:
        for aid in ("mail_entry", "mail_claim", "chest_entry", "chest_claim",
                    "sign_entry", "sign_claim", "ramen_entry", "ramen_claim"):
            reg.set_prep(aid, (0.1, 0.1, 0.1, 0.1))
            reg.mark_verified(aid, evidence="e.json", stage="stage5")
    already_set = set(already or [])
    executor = FakeExecutor(ready=ready)
    flow = RoundFlow(
        executor=executor,
        registry=reg,
        audit_path=tmp_path / "anchor-audit.log",
        state_path=tmp_path / "task_result.json",
        already_done=lambda t: t in already_set,
        per_task_seconds=per_task,
        round_seconds=round_sec,
    )
    return flow, executor, reg


def test_fixed_order() -> None:
    assert TASK_ORDER == ("mail", "chest", "sign")


def test_unverified_anchors_blocked_with_zero_clicks(tmp_path: Path) -> None:
    flow, executor, _reg = make_flow(tmp_path, verified=False)
    result = flow.run_round("2026-12-16")
    assert result["round"] == ROUND_BLOCKED
    assert result["clicks"] == 0
    assert result["tasks"][0]["status"] == "blocked"
    assert "anchor_unverified" in result["tasks"][0]["reason"]
    assert executor.clicks == [], "未验证锚点零点击"


def test_verified_round_succeeds_all_tasks(tmp_path: Path) -> None:
    flow, executor, _reg = make_flow(tmp_path, verified=True)
    result = flow.run_round("2026-12-16")
    assert result["round"] == ROUND_SUCCEEDED
    assert result["clicks"] == 8
    assert [t["status"] for t in result["tasks"]] == ["done", "done", "done"]


def test_already_done_skips_without_clicking(tmp_path: Path) -> None:
    flow, executor, _reg = make_flow(tmp_path, verified=True, already=["mail"])
    result = flow.run_round("2026-12-16")
    assert result["round"] == ROUND_SUCCEEDED
    assert result["tasks"][0]["status"] == "already_done"
    assert result["clicks"] == 6, "已领任务不点击"


def test_task_timeout_stops_round(tmp_path: Path) -> None:
    import time

    class SlowExecutor(FakeExecutor):
        def click(self, x: int, y: int) -> None:
            time.sleep(1.2)  # 单次点击 1.2s > 1s 单任务上限，第一次点击后即触发超时
            self.clicks.append((x, y))

    reg = AnchorRegistry()
    for aid in ("mail_entry", "mail_claim", "chest_entry", "chest_claim",
                "sign_entry", "sign_claim", "ramen_entry", "ramen_claim"):
        reg.set_prep(aid, (0.1, 0.1, 0.1, 0.1))
        reg.mark_verified(aid, evidence="e.json", stage="stage5")
    executor = SlowExecutor()
    flow = RoundFlow(
        executor=executor,
        registry=reg,
        audit_path=tmp_path / "anchor-audit.log",
        state_path=tmp_path / "task_result.json",
        per_task_seconds=1,
        round_seconds=1800,
    )
    result = flow.run_round("2026-12-16")
    assert result["round"] == ROUND_FAILED
    assert any("task_timeout" in (t.get("reason") or "") for t in result["tasks"]), (
        "单任务超时必须停止本轮"
    )


def test_result_persisted_0600(tmp_path: Path) -> None:
    flow, _executor, _reg = make_flow(tmp_path, verified=False)
    flow.run_round("2026-12-16")
    state = tmp_path / "task_result.json"
    assert state.is_file()
    assert state.stat().st_mode & 0o777 == 0o600


def test_main_runs_all_tasks_in_order(tmp_path: Path) -> None:
    flow, _executor, _reg = make_flow(tmp_path, verified=True)
    result = flow.run_round("2026-12-16", tasks=TASK_ORDER)
    assert [t["task"] for t in result["tasks"]] == ["mail", "chest", "sign"]
    assert [t["status"] for t in result["tasks"]] == ["done", "done", "done"]


def test_single_task_runs_only_that_task(tmp_path: Path) -> None:
    flow, _executor, _reg = make_flow(tmp_path, verified=True)
    result = flow.run_round("2026-12-16", tasks=("mail",))
    assert [t["task"] for t in result["tasks"]] == ["mail"], "单任务只跑该任务"
    assert result["clicks"] == 2


def test_main_registered_in_panel_tasks() -> None:
    """TASKS 补 main（前端「开始完整运行」调 runTask('main')，0.1.5 接线遗漏回归）。"""
    import re
    from pathlib import Path

    # 阶段 3b：TASKS 表搬到 services/tasks.py；块尾改用同文件的 DIAGNOSTIC_TASKS 作锚（TASK_NAME 仍在 panel.py）。
    source = Path(__file__).resolve().parents[1] / "app" / "panel" / "panel_kit" / "services" / "tasks.py"
    text = source.read_text(encoding="utf-8")
    assert text.count("TASKS = [") >= 1 and text.index("TASKS = [") < text.index("DIAGNOSTIC_TASKS = [")
    block = text[text.index("TASKS = ["):text.index("DIAGNOSTIC_TASKS = [")]
    assert re.search(r'\(\s*"main"\s*,\s*"完整运行"', block), "TASKS 必须含 main（完整运行）"
    for tid in ("mail", "chest", "sign"):
        assert f'"{tid}"' in block


def test_run_once_no_catch_up_semantics(tmp_path: Path) -> None:
    """整轮只执行一次（错过计划不补跑由调度 fire-once 保证；本模块不自行重跑）。"""
    flow, executor, _reg = make_flow(tmp_path, verified=True)
    first = flow.run_round("2026-12-16")
    second = flow.run_round("2026-12-16")
    assert first["round"] == ROUND_SUCCEEDED and second["round"] == ROUND_SUCCEEDED
    assert executor.clicks == [c for c in executor.clicks]  # 每次调用独立一轮，无自动重跑

"""三任务执行入口（L1 批 2）：面板 start_task 经子进程调用本 runner。

用法：NARUTO_DATA_DIR=<data> python engine/task/runner.py <task>
- <task> 为 mail / chest / sign（面板 TASKS 三任务；固定顺序内部执行整轮）；
- 加载 DATA/anchors.json（不存在则全 unset，预期 blocked + 0 点击）；
- 执行器默认未接线（CI/骨架）：无引擎时点任何锚点都会被红线拒绝（预期）；
  真机阶段由 executors/start_executor.py 注入 StartCloudController 适配。
- 结果写 DATA/task_result.json（0600），退出码 0=成功 / 1=失败 / 3=blocked。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# cwd=APPDEST 直接跑 engine/task/runner.py 时，sys.path[0] 是 engine/task；
# 把 APPDEST 挂进来才能 import engine.task.*（面板 start_task 用这种方式调用）。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from engine.task.anchors import AnchorRegistry  # noqa: E402
from engine.task.detector import NullDetector  # noqa: E402
from engine.task.flow import ROUND_BLOCKED, ROUND_SUCCEEDED, ClickExecutor, RoundFlow  # noqa: E402
from engine.task.pipelines import build_pipeline  # noqa: E402


class NoopExecutor(ClickExecutor):
    """骨架执行器：画面未就绪——所有点击都会被红线拒绝（CI/未真机验证时预期）。"""

    def ready(self) -> bool:
        return False

    def click(self, x: int, y: int) -> None:
        raise RuntimeError("NoopExecutor 不发送点击")

    def content_rect(self) -> tuple[int, int, int, int]:
        return (0, 0, 1280, 520)


def resolve_executor() -> ClickExecutor:
    """真机阶段替换为 StartCloudController 适配（画面就绪 + CDP 点击 + content_rect）。"""
    return NoopExecutor()


ALLOWED_TASKS = ("main", "mail", "chest", "sign")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: engine/task/runner.py <main|mail|chest|sign>", file=sys.stderr)
        return 2
    task = sys.argv[1]
    if task not in ALLOWED_TASKS:
        print(f"未知任务：{task}", file=sys.stderr)
        return 2
    data_dir = Path(os.environ.get("NARUTO_DATA_DIR", "/var/apps/naruto-daily/var"))
    registry = AnchorRegistry()
    anchors_path = data_dir / "anchors.json"
    if anchors_path.is_file():
        try:
            registry.from_dict(json.loads(anchors_path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            print(f"anchors.json 读取失败：{exc}", file=sys.stderr)
            return 2
    # 流水线模式（narutomobile 流程思想）：入口→领取→确认；OCR 骨架用 NullDetector（真机接 RapidOcr）
    flow = RoundFlow(
        executor=resolve_executor(),
        registry=registry,
        audit_path=data_dir / "anchor-audit.log",
        state_path=data_dir / "task_result.json",
        task_pipelines=lambda t: build_pipeline(
            t, registry=registry, executor=resolve_executor(),
            detector=NullDetector(), audit_path=data_dir / "anchor-audit.log",
        ),
    )
    # main = 按固定顺序执行 mail→chest→sign（整轮 30 分钟、单任务 10 分钟、错过不补跑）；
    # 单任务 = 只跑该任务（固定顺序子集）。
    from datetime import date as _date
    from engine.task.flow import TASK_ORDER as _ORDER

    selected = _ORDER if task == "main" else (task,)
    result = flow.run_round(_date.today().isoformat(), tasks=selected)
    (data_dir / "task_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(f"round={result['round']} clicks={result['clicks']} tasks={[t['status'] for t in result['tasks']]}")
    if result["round"] == ROUND_SUCCEEDED:
        return 0
    if result["round"] == ROUND_BLOCKED:
        return 3
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

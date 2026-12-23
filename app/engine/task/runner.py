"""三任务执行入口（0.1.7）：面板 start_task 经子进程调用本 runner。

用法：NARUTO_DATA_DIR=<data> python engine/task/runner.py <main|mail|chest|sign>
- <task> 为 main（固定顺序三任务）/ mail / chest / sign；
- 加载 DATA/anchors.json（不存在则全 unset，预期 blocked + 0 点击红线）；
- `NARUTO_EXECUTOR=1` 启用真实执行器（浏览器自起 + CDP + 登录闸出码，面板 /api/qrcode.png
  可出图、/api/live 出帧）；缺省走占位执行器（CI/未接线时 blocked + 0 点击，红线安全）；
- Detector：真实执行器接 RapidOcrDetector（rapidocr-onnxruntime 自带模型、帧裁剪 ROI）；
  NullDetector 仅占位/CI；
- RUNS surfacing：结果写 logs/runs/active.json + <run_id>.json（面板 /api/run 可读真实状态）。
- 退出码：0 成功 / 1 失败 / 2 参数或证据错误 / 3 blocked。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date as _date
from pathlib import Path

# cwd=APPDEST 直接跑 engine/task/runner.py 时，sys.path[0] 是 engine/task；
# 把 APPDEST 挂进来才能 import engine.task.*（面板 start_task 用这种方式调用）。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from engine.task.anchors import AnchorRegistry  # noqa: E402
from engine.task.detector import NullDetector, RapidOcrDetector  # noqa: E402
from engine.task.executor import resolve_executor, start_failure  # noqa: E402
from engine.task.flow import ROUND_BLOCKED, ROUND_SUCCEEDED, RoundFlow  # noqa: E402
from engine.task.pipelines import build_pipeline  # noqa: E402

ALLOWED_TASKS = ("main", "login", "game", "mail", "chest", "sign")


def _run_id() -> str:
    import time as _time

    return _date.today().strftime("%Y%m%d") + "-" + _time.strftime("%H%M%S")


def surface_run(data_dir: Path, result: dict) -> None:
    """RUNS surfacing：写 active.json + <run_id>.json（面板 /api/run 读真实状态）。"""
    runs = data_dir / "logs" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run_id = _run_id()
    state = {
        "succeeded": "succeeded", "blocked": "blocked", "failed": "failed",
    }.get(result.get("round"), "failed")
    record = {
        "id": run_id,
        "date": result.get("date"),
        "state": state,
        "round": result.get("round"),
        "clicks": result.get("clicks", 0),
        "tasks": result.get("tasks", []),
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
    }
    (runs / "active.json").write_text(
        json.dumps({"id": run_id, "state": state}, ensure_ascii=False), encoding="utf-8"
    )
    (runs / f"{run_id}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
    )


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
    qr_file = data_dir / "private" / "qrcode_login.png"
    executor = resolve_executor(data_dir=data_dir, qr_file=qr_file)
    # 真实执行器（NARUTO_EXECUTOR=1）：先过登录闸出码等扫码（人工），会话就绪再跑任务
    if getattr(executor, "ensure_start_login", None) is not None:
        print('[runner] 登录闸：检查 START 会话')
        if not executor.ensure_start_login():
            phase, failure = start_failure(executor, login=True)
            result = {
                "date": _date.today().isoformat(),
                "round": ROUND_BLOCKED,
                "clicks": 0,
                "tasks": [{"task": task, "status": "blocked", "phase": phase, "reason": failure}],
            }
            surface_run(data_dir, result)
            print(f'BLOCKED: 登录闸未放行 phase={phase} reason={failure}')
            return 3
        print("[login] START 页面登录标志复核通过，准备检查启动按钮")
        if task == "login":
            print("[login] 仅登录任务完成，不启动游戏/不执行任务")
            result = {
                "date": _date.today().isoformat(),
                "round": ROUND_SUCCEEDED,
                "clicks": 0,
                "tasks": [{"task": "login", "status": "succeeded"}],
            }
            surface_run(data_dir, result)
            return 0
        # 0.1.17：登录后先进游戏——真实点击「启动游戏」→ 等 /game/ 窗口（timeout）→
        # 等画面就绪（ready_timeout，排队可数十分钟）；画面就绪后再跑任务流水线
        # （锚点点击依赖游戏画面帧坐标）。失败原因可区分（last_enter：queue_timeout=排队未轮到）。
        if getattr(executor, "enter_game", None) is not None:
            if not executor.enter_game(timeout=60, ready_timeout=1800):
                phase, failure = start_failure(executor)
                print(f'BLOCKED: 进游戏失败 phase={phase} reason={failure}')
                result = {
                    "date": _date.today().isoformat(),
                    "round": ROUND_BLOCKED,
                    "clicks": 0,
                    "tasks": [{"task": task, "status": "blocked", "phase": phase, "reason": failure}],
                }
                surface_run(data_dir, result)
                return 3
            # 返回后立即进流水线（游戏长时间不操作会被踢出，真机实测）
            print('[runner] 已进入游戏画面 phase=ready reason=canvas_ready')
            if task == "game":
                from engine.game_login import evidence_status  # noqa: PLC0415

                ready, reason = evidence_status(data_dir)
                if not ready:
                    print(f'BLOCKED: 游戏内登录门 fail-closed reason={reason}')
                    result = {
                        "date": _date.today().isoformat(),
                        "round": ROUND_BLOCKED,
                        "clicks": 0,
                        "tasks": [{"task": "game", "status": "blocked",
                                   "phase": "game_login", "reason": reason}],
                    }
                    surface_run(data_dir, result)
                    return 3
                print('BLOCKED: 游戏内登录门证据已存在但自动点击运行器尚未接入 reason=game_login_runtime_unavailable')
                result = {
                    "date": _date.today().isoformat(),
                    "round": ROUND_BLOCKED,
                    "clicks": 0,
                    "tasks": [{"task": "game", "status": "blocked",
                               "phase": "game_login", "reason": "game_login_runtime_unavailable"}],
                }
                surface_run(data_dir, result)
                return 3
            # MFA 任务层门禁：两道登录门 + 稳定主界面确认前不得启动任务流水线。
            from engine.mfa_gate import can_start_mfa  # noqa: PLC0415

            main_state = {}
            try:
                raw = json.loads((data_dir / "game_login_state.json").read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    main_state = raw
            except (OSError, ValueError):
                main_state = {}
            allowed, gate_reason = can_start_mfa(
                start_login_ok=True,
                game_login_ok=main_state.get("authenticated") is True,
                main_screen_stable=main_state.get("main_screen_confirmed_by") == "ocr_stable",
                security=False,
                screen="main_screen",
                task=task,
            )
            if not allowed:
                print(f'BLOCKED: MFA 任务层未放行 reason={gate_reason}')
                result = {
                    "date": _date.today().isoformat(),
                    "round": ROUND_BLOCKED,
                    "clicks": 0,
                    "tasks": [{"task": task, "status": "blocked",
                               "phase": "mfa_gate", "reason": gate_reason}],
                }
                surface_run(data_dir, result)
                return 3
    detector = RapidOcrDetector(frame_provider=executor.frame_provider()) if (
        os.environ.get("NARUTO_EXECUTOR") == "1" and hasattr(executor, "frame_provider")
    ) else NullDetector()
    flow = RoundFlow(
        executor=executor,
        registry=registry,
        audit_path=data_dir / "anchor-audit.log",
        state_path=data_dir / "task_result.json",
        task_pipelines=lambda t: build_pipeline(
            t, registry=registry, executor=executor,
            detector=detector, audit_path=data_dir / "anchor-audit.log",
        ),
    )
    from engine.task.flow import TASK_ORDER as _ORDER

    selected = _ORDER if task == "main" else (task,)
    result = flow.run_round(_date.today().isoformat(), tasks=selected)
    (data_dir / "task_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    surface_run(data_dir, result)
    # 0.1.15：blocked 原因直出 task.log（面板日志可见，不再只 `round=blocked`）
    for tr in result.get("tasks", []):
        if tr.get("status") == "blocked":
            reason = tr.get("reason") or "blocked"
            print("BLOCKED: %s" % reason)
    print(f"round={result['round']} clicks={result['clicks']} tasks={[t['status'] for t in result['tasks']]}")
    if result["round"] == ROUND_SUCCEEDED:
        return 0
    if result["round"] == ROUND_BLOCKED:
        return 3
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

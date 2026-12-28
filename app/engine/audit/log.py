"""审计输出层（阶段 1：stdout 日志行格式 + 运行记录写入收口）。

- 纯计算：format_log_line / run_state / build_run_record
- 副作用：write_run_snapshot（runs 目录创建 + active.json + <run_id>.json 两次写）

按清单 #7：不重算 _run_id（%Y%m%d-%H%M%S）与 _now_iso（%Y-%m-%dT%H:%M:%S%z），
run_id 与时间戳仍由 engine.task.runner 计算；本模块只收口写入与格式化。
"""
from __future__ import annotations

import json
from pathlib import Path

# 运行记录固定键（顺序与基线 surface_run 的 record 构造一致）。
RECORD_KEYS: tuple[str, ...] = (
    "id",
    "date",
    "state",
    "round",
    "clicks",
    "login_mode",
    "probe_path",
    "frame_geometry",
    "tasks",
    "started_at",
    "finished_at",
)

# 阶段/进度字段（只放枚举/整数；按 result 里是否存在决定是否落盘）。
OPTIONAL_KEYS: tuple[str, ...] = (
    "phase", "stage", "substage", "qr_issued", "qr_count",
    "qr_expired", "qr_refresh_clicked",
    "queue_position", "queue_waited_s", "queue_requeues", "queue_stalled",
    "queue_requeue_failures", "queue_session_expired",
)

ROUND_STATES: dict[str, str] = {
    "succeeded": "succeeded", "blocked": "blocked", "failed": "failed",
    "running": "running",
}


def format_log_line(msg: str, now_text: str) -> str:
    """stdout 日志行（与 "[%s] %s" % (time.strftime("%H:%M:%S"), msg) 逐字节相同）。"""
    return "[%s] %s" % (now_text, msg)


def run_state(round_value: object) -> str:
    """轮次 → 运行记录 state（未知轮次按 failed 收口）。"""
    return ROUND_STATES.get(round_value, "failed")


def build_run_record(run_id: str, result: dict) -> dict:
    """运行记录对象（11 个固定键 + 13 个可选键；键序与基线一致）。"""
    record = {
        "id": run_id,
        "date": result.get("date"),
        "state": run_state(result.get("round")),
        "round": result.get("round"),
        "clicks": result.get("clicks", 0),
        "login_mode": result.get("login_mode"),
        "probe_path": result.get("probe_path"),
        "frame_geometry": result.get("frame_geometry"),
        "tasks": result.get("tasks", []),
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
    }
    for key in OPTIONAL_KEYS:
        if key in result:
            record[key] = result[key]
    return record


def write_run_snapshot(runs: Path, state: str, record: dict) -> None:
    """写 active.json + <run_id>.json（先 active 后记录，顺序与基线一致）。"""
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "active.json").write_text(
        json.dumps({"id": record["id"], "state": state}, ensure_ascii=False), encoding="utf-8"
    )
    (runs / f"{record['id']}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
    )

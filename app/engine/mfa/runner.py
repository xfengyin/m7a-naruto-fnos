"""MFA 三任务执行层：mail / chest(liveness_award) / sign(activity) 离线回放与真机入口。

接口约定（架构师 MFA-2 方案 §6）::

    run_tasks(task, *, frame_source, click_sink, log_dir, geometry=None,
              per_task_ms=600_000, round_ms=1_800_000, security_probe=None) -> dict

返回::

    {"round": "succeeded|failed|blocked", "clicks": 12,
     "tasks": [{"task": "mail", "status": "done|already_done|blocked|failed",
                "reason": null, "clicks": 1}]}

- `main` 固定顺序 `mail → chest → sign`；单任务只跑对应一个；
- `done` / `already_done`：到达成功终止节点（StopTask）才判定；本轮点击数为 0 记
  `already_done`，≥1 记 `done`；未到终止节点而停手/超时 → `blocked`/`failed`，
  不把「没报错」当成功；
- 首个 blocked/failed 立即停手，后续任务不跑；
- 命中安全词（security_probe）立即停手：`mfa_task_security_check`，不重试、不存图；
- 不启动 Android 应用（StartApp/StopApp 一律拒绝并记事件），不写整页截图。
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from .actions import RetryFailed, StopTaskList
from .controller import (
    DisabledClickSink,
    DisabledSwipeSink,
    RecordingClickSink,
    RecordingSwipeSink,
    StartCloudCustomController,
)
from .geometry import FrameGeometry
from .sources import ImageSequenceSource

RESOURCE_DIR = Path(__file__).resolve().parent / "resource" / "base"
TASK_ENTRIES = {"mail": "mail", "chest": "liveness_award", "sign": "activity"}
TASK_ORDER = ("mail", "chest", "sign")
SUCCESS_TERMINALS = frozenset({"mail_done", "check_main_screen_and_stop"})
FAILURE_TERMINALS = frozenset({"back_main_screen_failed", "retry_failed"})
# 「领取动作节点」：命中任一才算本轮确实领过奖励（done），否则到达成功终止节点记
# already_done。导航类点击（chest 的 liveness_award_undone、sign 的 activity_entry、
# mouthly_sign_tab 等）不计入，避免「奖励早领完但仍点击进门」被误报成 done。
CLAIM_NODES = frozenset({
    "get_mail_award",
    "get_liveness_award", "get_liveness_award_box_1", "get_liveness_award_box_2",
    "get_liveness_award_box_3", "get_liveness_award_box_4",
    "weekly_liveness_award_undone", "confirm_weekly_liveness_award",
    "mouthly_signature", "mouthly_retroactive_signature",
    "has_ramen", "get_ramen", "activity_to_ramen",
})
ALLOWED_CUSTOM_ACTIONS = frozenset({"StopTaskList", "RetryFailed"})
FORBIDDEN_NODES = frozenset({"start_up", "start_up_check_is_android"})


class MfaError(RuntimeError):
    """固定枚举原因；面板按 NEXT_ACTION 渲染下一步引导。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _prepare_log_dir(log_dir: Path) -> Path:
    target = Path(log_dir)
    target.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target, 0o700)
    except OSError:
        pass
    return target


def build_resource(log_dir: Path) -> tuple[Any, dict[str, Any]]:
    """加载三任务资源闭包并安装安全自定义动作；任何异常给出固定原因。"""
    try:
        from maa.resource import Resource
        from maa.tasker import Tasker
    except ImportError as exc:
        raise MfaError("mfa_runtime_unavailable") from exc

    log_path = _prepare_log_dir(log_dir)
    for setter, arg in ((Tasker.set_log_dir, str(log_path)),
                        (Tasker.set_save_draw, False),
                        (Tasker.set_save_on_error, False),
                        (Tasker.set_debug_mode, False)):
        try:
            ok = setter(arg)
        except Exception as exc:  # noqa: BLE001
            raise MfaError("mfa_runtime_unavailable") from exc
        if not ok:
            raise MfaError("mfa_runtime_unavailable")

    resource = Resource()
    stop_action = StopTaskList()
    retry_action = RetryFailed()
    if not resource.register_custom_action("StopTaskList", stop_action):
        raise MfaError("mfa_assets_missing")
    if not resource.register_custom_action("RetryFailed", retry_action):
        raise MfaError("mfa_assets_missing")
    job = resource.post_bundle(RESOURCE_DIR)
    job.wait()
    if not job.succeeded or not resource.loaded:
        raise MfaError("mfa_assets_missing")

    nodes = set(resource.node_list)
    for entry in TASK_ENTRIES.values():
        if entry not in nodes:
            raise MfaError("mfa_assets_missing")
    if nodes & FORBIDDEN_NODES:
        raise MfaError("mfa_assets_missing")

    overrides = {}
    for name in ("shut_qq", "shut_social_media"):
        if name in nodes:
            overrides[name] = {"action": "StopTask"}
    if overrides and not resource.override_pipeline(overrides):
        raise MfaError("mfa_assets_missing")

    for name in nodes:
        data = resource.get_node_data(name) or {}
        action = data.get("action")
        if action in ("StartApp", "StopApp") or (
                isinstance(action, dict) and action.get("type") in ("StartApp", "StopApp")):
            raise MfaError("mfa_assets_missing")
        if data.get("package"):
            raise MfaError("mfa_assets_missing")
        custom = data.get("custom_action")
        if isinstance(custom, str) and custom not in ALLOWED_CUSTOM_ACTIONS:
            raise MfaError("mfa_assets_missing")
        if isinstance(action, dict):
            nested = action.get("custom_action")
            if isinstance(nested, str) and nested not in ALLOWED_CUSTOM_ACTIONS:
                raise MfaError("mfa_assets_missing")

    return resource, {"StopTaskList": stop_action, "RetryFailed": retry_action}


def _node_names(tasker: Any, detail: Any) -> list[str]:
    names: list[str] = []
    if detail is None:
        return names
    for node_id in list(getattr(detail, "node_id_list", []) or []):
        try:
            node = tasker.get_node_detail(int(node_id))
        except Exception:  # noqa: BLE001
            node = None
        if node is not None and node.name not in names:
            names.append(node.name)
    return names


def _classify(nodes: list[str]) -> tuple[str, str | None]:
    """失败标记优先；成功终止节点 + 是否命中领取动作节点判 done/already_done。"""
    if any(name in FAILURE_TERMINALS for name in nodes):
        return "failed", "mfa_task_pipeline_failed"
    if any(name in SUCCESS_TERMINALS for name in nodes):
        claimed = any(name in CLAIM_NODES for name in nodes)
        return ("done" if claimed else "already_done"), None
    return "failed", "mfa_task_pipeline_failed"


def _make_node_sink():
    """用 ContextEventSink 收集命中节点名。

    StopTask 终局时 Maa 的 TaskDetail.node_id_list 可能为空，必须靠事件回调才能
    可靠判定是否到达成功终止节点；无 maafw 的纯单测环境返回 None 并回退 detail。
    """
    try:
        from maa.context import ContextEventSink
        from maa.event_sink import NotificationType
    except ImportError:
        return None

    class _NodeSink(ContextEventSink):
        def __init__(self) -> None:
            self.names: list[str] = []

        def on_node_recognition(self, context, noti_type, detail) -> None:  # noqa: ANN001
            if noti_type != NotificationType.Succeeded:
                return
            name = getattr(detail, "name", None)
            if isinstance(name, str) and name not in self.names:
                self.names.append(name)

    return _NodeSink()


def _run_tasks_impl(
    task: str,
    *,
    frame_source: Any,
    click_sink: Any,
    log_dir: Path,
    swipe_sink: Any = None,
    geometry: FrameGeometry | None = None,
    per_task_ms: int = 600_000,
    round_ms: int = 1_800_000,
    security_probe: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """按固定顺序执行三任务（或单个任务）；首错停手。"""
    if task == "main":
        selected = list(TASK_ORDER)
    elif task in TASK_ENTRIES:
        selected = [task]
    else:
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": task, "status": "blocked",
                           "reason": "mfa_task_pipeline_failed", "clicks": 0}]}

    if geometry is None:
        geometry = getattr(frame_source, "geometry", None)
    if not isinstance(geometry, FrameGeometry):
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": selected[0], "status": "blocked",
                           "reason": "mfa_geometry_unverified", "clicks": 0}]}

    try:
        from maa.tasker import Tasker
    except ImportError:
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": selected[0], "status": "blocked",
                           "reason": "mfa_runtime_unavailable", "clicks": 0}]}

    try:
        resource, _actions = build_resource(log_dir)
    except MfaError as exc:
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": selected[0], "status": "blocked",
                           "reason": exc.reason, "clicks": 0}]}

    controller = StartCloudCustomController(
        geometry=geometry, frame_source=frame_source,
        click_sink=click_sink,
        # 滑动 sink 必须由调用方注入真机/离线实现；缺省仍是 DisabledSwipeSink（安全）。
        swipe_sink=swipe_sink if swipe_sink is not None else DisabledSwipeSink(),
    )
    if not controller.set_screenshot_use_raw_size(True):
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": selected[0], "status": "blocked",
                           "reason": "mfa_runtime_unavailable", "clicks": 0}]}
    controller.post_connection().wait()
    if not controller.connected():
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": selected[0], "status": "blocked",
                           "reason": "mfa_runtime_unavailable", "clicks": 0}]}

    tasker = Tasker()
    if not tasker.bind(resource, controller) or not tasker.inited:
        return {"round": "blocked", "clicks": 0,
                "tasks": [{"task": selected[0], "status": "blocked",
                           "reason": "mfa_runtime_unavailable", "clicks": 0}]}

    sink = _make_node_sink()
    sink_id = tasker.add_context_sink(sink) if sink is not None else None
    results: list[dict[str, Any]] = []
    total_clicks = 0
    round_deadline = time.monotonic() + max(0, int(round_ms)) / 1000.0
    try:
        for name in selected:
            if sink is not None:
                sink.names.clear()
            if security_probe is not None:
                try:
                    hit = bool(security_probe())
                except Exception:  # noqa: BLE001 - fail-closed：探针异常即停手
                    results.append({"task": name, "status": "blocked",
                                    "reason": "mfa_task_security_probe_failed", "clicks": 0})
                    return {"round": "blocked", "clicks": total_clicks, "tasks": results}
                if hit:
                    results.append({"task": name, "status": "blocked",
                                    "reason": "mfa_task_security_check", "clicks": 0})
                    return {"round": "blocked", "clicks": total_clicks, "tasks": results}
            before = controller.click_count
            event_mark = len(controller.events)
            job = tasker.post_task(TASK_ENTRIES[name])
            deadline = min(time.monotonic() + max(0, int(per_task_ms)) / 1000.0, round_deadline)
            stopped_reason = None
            while not job.done and time.monotonic() < deadline:
                if security_probe is not None:
                    try:
                        if security_probe():
                            stopped_reason = "mfa_task_security_check"
                            break
                    except Exception:  # noqa: BLE001 - fail-closed
                        stopped_reason = "mfa_task_security_probe_failed"
                        break
                if "swipe_blocked" in controller.events[event_mark:]:
                    stopped_reason = "mfa_swipe_sink_unavailable"
                    break
                time.sleep(0.05)
            if stopped_reason is None and "swipe_blocked" in controller.events[event_mark:]:
                # pipeline 需要 Swipe 但 sink 被禁用：明确阻断，不静默失败/等超时。
                stopped_reason = "mfa_swipe_sink_unavailable"
            if stopped_reason is not None:
                tasker.post_stop().wait()
                spent = controller.click_count - before
                total_clicks += spent
                results.append({"task": name, "status": "blocked",
                                "reason": stopped_reason, "clicks": spent})
                return {"round": "blocked", "clicks": total_clicks, "tasks": results}
            timed_out = not job.done
            if timed_out:
                # 必须先 post_stop().wait() 再 job.get()：对未完成任务直接 get() 会让
                # maafw 5.15 在收尾时段错误（实测 rc=139）；正常结束则不需 stop。
                tasker.post_stop().wait()
            detail = job.get()
            nodes = _node_names(tasker, detail)
            if sink is not None:
                for hit in sink.names:
                    if hit not in nodes:
                        nodes.append(hit)
            clicks = controller.click_count - before
            total_clicks += clicks
            if timed_out:
                results.append({"task": name, "status": "blocked",
                                "reason": "mfa_task_timeout", "clicks": clicks})
                return {"round": "blocked", "clicks": total_clicks, "tasks": results}
            status, reason = _classify(nodes)
            results.append({"task": name, "status": status, "reason": reason, "clicks": clicks})
            if status in ("blocked", "failed"):
                return {"round": "blocked" if status == "blocked" else "failed",
                        "clicks": total_clicks, "tasks": results}
        return {"round": "succeeded", "clicks": total_clicks, "tasks": results}
    finally:
        if sink_id is not None:
            tasker.remove_context_sink(sink_id)


def run_tasks(
    task: str,
    *,
    frame_source: Any,
    click_sink: Any,
    log_dir: Path,
    swipe_sink: Any = None,
    geometry: FrameGeometry | None = None,
    per_task_ms: int = 600_000,
    round_ms: int = 1_800_000,
    security_probe: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """MFA 三任务执行入口；统一补 phase 与 started_at/finished_at 审计字段。"""
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    result = _run_tasks_impl(
        task, frame_source=frame_source, click_sink=click_sink, log_dir=log_dir,
        swipe_sink=swipe_sink, geometry=geometry, per_task_ms=per_task_ms,
        round_ms=round_ms, security_probe=security_probe,
    )
    result.setdefault("started_at", started_at)
    result.setdefault("finished_at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    for item in result.get("tasks", []):
        if isinstance(item, dict):
            item.setdefault("phase", "mfa_task")
    return result


def run_mail_replay(
    *,
    geometry: FrameGeometry,
    frame_source: Any,
    log_dir: Path,
    enable_recorded_clicks: bool = False,
    timeout_ms: int = 60000,
) -> dict[str, Any]:
    """兼容旧调用：离线回放 mail entry（仅记录坐标，不发真实事件）。"""
    if enable_recorded_clicks:
        click_sink: Any = RecordingClickSink(geometry.source_width, geometry.source_height)
    else:
        click_sink = DisabledClickSink()
    result = run_tasks(
        "mail", geometry=geometry, frame_source=frame_source, click_sink=click_sink,
        log_dir=log_dir, per_task_ms=timeout_ms,
    )
    clicks = getattr(click_sink, "points", [])
    return {
        "entry": "mail",
        "round": result["round"],
        "tasks": result["tasks"],
        "clicks": result["clicks"],
        "recorded_clicks": list(clicks),
        "timed_out": any(t.get("reason") == "mfa_task_timeout" for t in result["tasks"]),
        "nodes": list(getattr(frame_source, "nodes", []) or []),
    }


def _parse_size(value: str) -> tuple[int, int]:
    parts = value.lower().replace("×", "x").replace(",", "x").split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("尺寸格式应为 WxH")
    return int(parts[0]), int(parts[1])


def _parse_rect(value: str) -> tuple[int, int, int, int]:
    parts = value.replace("x", ",").split(",")
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("矩形格式应为 x,y,w,h")
    return tuple(int(p) for p in parts)  # type: ignore[return-value]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MFA 三任务离线回放（无 CDP 点击）")
    parser.add_argument("--task", default="mail", choices=("mail", "chest", "sign", "main"))
    parser.add_argument("--frames-dir", required=True, help="private/0700 下的离线帧目录")
    parser.add_argument("--raw-size", required=True, type=_parse_size, help="原始截图尺寸 WxH")
    parser.add_argument("--content-rect", type=_parse_rect, help="实测 16:9 内容区 x,y,w,h")
    parser.add_argument("--element-rect", type=_parse_rect, help="video 元素显示矩形 x,y,w,h")
    parser.add_argument("--video-size", type=_parse_size, help="videoWidth x videoHeight")
    parser.add_argument("--log-dir", required=True, help="MFA 日志目录（应在 private/0700）")
    parser.add_argument("--allow-recorded-clicks", action="store_true",
                        help="离线回放中仅记录点击坐标，不发送 CDP 事件")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    args = parser.parse_args(argv)
    if args.content_rect and (args.element_rect or args.video_size):
        parser.error("--content-rect 与 --element-rect/--video-size 只能二选一")
    if args.content_rect:
        geometry = FrameGeometry.from_mapping(args.raw_size, args.content_rect)
    elif args.element_rect and args.video_size:
        geometry = FrameGeometry.from_video_element(
            args.raw_size, args.element_rect, args.video_size)
    else:
        parser.error("必须提供 --content-rect，或同时提供 --element-rect 与 --video-size")
    source = ImageSequenceSource.from_directory(Path(args.frames_dir))
    if args.allow_recorded_clicks:
        click_sink: Any = RecordingClickSink(geometry.source_width, geometry.source_height)
    else:
        click_sink = DisabledClickSink()
    result = run_tasks(
        args.task, geometry=geometry, frame_source=source, click_sink=click_sink,
        log_dir=Path(args.log_dir), per_task_ms=args.timeout_ms,
    )
    safe = dict(result)
    safe["geometry"] = geometry.to_dict()
    safe["frames"] = source.frame_count
    print(json.dumps(safe, ensure_ascii=False, indent=2))
    return 0 if result["round"] == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())

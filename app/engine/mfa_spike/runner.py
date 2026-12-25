"""MFA-1 离线回放入口：只跑 mail entry，不接 CDP、不发真实点击。"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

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
ALLOWED_ENTRY = "mail"


class SpikeError(RuntimeError):
    pass


def _prepare_log_dir(log_dir: Path) -> Path:
    target = Path(log_dir)
    target.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target, 0o700)
    except OSError:
        pass
    return target


def build_resource(log_dir: Path) -> tuple[Any, dict[str, Any]]:
    """加载裁剪后的 mail 资源闭包并安装安全自定义动作。"""
    try:
        from maa.resource import Resource
        from maa.tasker import Tasker
    except ImportError as exc:
        raise SpikeError("maafw 未安装；请在 CI MFA job 或运行环境安装 maafw==5.15.0") from exc

    log_path = _prepare_log_dir(log_dir)
    if not Tasker.set_log_dir(str(log_path)):
        raise SpikeError("无法设置 MFA 日志目录")
    if not Tasker.set_save_draw(False):
        raise SpikeError("无法关闭 MFA 识别图落盘")
    if not Tasker.set_save_on_error(False):
        raise SpikeError("无法关闭 MFA 错误截图落盘")
    if not Tasker.set_debug_mode(False):
        raise SpikeError("无法关闭 MFA 调试模式")

    resource = Resource()
    stop_action = StopTaskList()
    retry_action = RetryFailed()
    if not resource.register_custom_action("StopTaskList", stop_action):
        raise SpikeError("注册 StopTaskList 失败")
    if not resource.register_custom_action("RetryFailed", retry_action):
        raise SpikeError("注册 RetryFailed 失败")
    job = resource.post_bundle(RESOURCE_DIR)
    job.wait()
    if not job.succeeded or not resource.loaded:
        raise SpikeError("MFA mail 资源闭包加载失败")

    nodes = set(resource.node_list)
    if ALLOWED_ENTRY not in nodes:
        raise SpikeError("MFA 资源缺少 mail entry")
    unexpected = nodes & {"liveness_award", "activity", "start_up", "start_up_check_is_android"}
    if unexpected:
        raise SpikeError("MFA 资源不是 mail-only 闭包")

    overrides = {}
    for name in ("shut_qq", "shut_social_media"):
        if name in nodes:
            overrides[name] = {"action": "StopTask"}
    if overrides and not resource.override_pipeline(overrides):
        raise SpikeError("安全覆盖 pipeline 失败")

    for name in nodes:
        data = resource.get_node_data(name) or {}
        action = data.get("action")
        if action in ("StartApp", "StopApp") or (
                isinstance(action, dict) and action.get("type") in ("StartApp", "StopApp")):
            raise SpikeError("检测到被禁止的 Android StartApp/StopApp 动作")
        package = data.get("package")
        if package:
            raise SpikeError("检测到 Android package 动作")

    return resource, {"StopTaskList": stop_action, "RetryFailed": retry_action}


def run_mail_replay(
    *,
    geometry: FrameGeometry,
    frame_source: Any,
    log_dir: Path,
    enable_recorded_clicks: bool = False,
    timeout_ms: int = 60000,
) -> dict[str, Any]:
    """在离线帧序列上运行 MFA mail entry；不启动浏览器、不发 CDP。"""
    try:
        from maa.tasker import Tasker
    except ImportError as exc:
        raise SpikeError("maafw 未安装；请在 CI MFA job 或运行环境安装 maafw==5.15.0") from exc

    resource, actions = build_resource(log_dir)
    if enable_recorded_clicks:
        click_sink = RecordingClickSink(geometry.source_width, geometry.source_height)
        swipe_sink = RecordingSwipeSink(geometry.source_width, geometry.source_height)
    else:
        click_sink = DisabledClickSink()
        swipe_sink = DisabledSwipeSink()
    controller = StartCloudCustomController(
        geometry=geometry, frame_source=frame_source,
        click_sink=click_sink, swipe_sink=swipe_sink,
    )
    if not controller.set_screenshot_use_raw_size(True):
        raise SpikeError("无法关闭 MFA 截图缩放（必须保持 1280x720 原始坐标）")
    controller.post_connection().wait()
    if not controller.connected():
        raise SpikeError("CustomController 连接失败")

    tasker = Tasker()
    if not tasker.bind(resource, controller) or not tasker.inited:
        raise SpikeError("MaaFramework Tasker 初始化失败")
    task_job = tasker.post_task(ALLOWED_ENTRY)
    deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000.0
    while not task_job.done and time.monotonic() < deadline:
        time.sleep(0.05)
    timed_out = not task_job.done
    if timed_out:
        tasker.post_stop().wait()
    detail = task_job.get()
    node_names: list[str] = []
    if detail is not None:
        for node_id in list(getattr(detail, "node_id_list", []) or []):
            try:
                node = tasker.get_node_detail(int(node_id))
            except Exception:
                node = None
            if node is not None and node.name not in node_names:
                node_names.append(node.name)
    return {
        "entry": ALLOWED_ENTRY,
        "nodes": node_names,
        "clicks": controller.click_count,
        "screencaps": controller.screencap_count,
        "swipes": controller.swipe_count,
        "events": list(controller.events),
        "timed_out": timed_out,
        "status": str(getattr(detail, "status", "")) if detail is not None else None,
        "recorded_clicks": list(getattr(click_sink, "points", [])),
        "recorded_swipes": list(getattr(swipe_sink, "points", [])),
        "actions": {k: int(getattr(v, "calls", 0)) for k, v in actions.items()},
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
    parser = argparse.ArgumentParser(description="MFA-1 mail offline replay (no CDP clicks)")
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
    result = run_mail_replay(
        geometry=geometry, frame_source=source, log_dir=Path(args.log_dir),
        enable_recorded_clicks=args.allow_recorded_clicks,
        timeout_ms=args.timeout_ms,
    )
    safe = {k: v for k, v in result.items() if k not in ("recorded_clicks", "recorded_swipes")}
    safe["geometry"] = geometry.to_dict()
    safe["frames"] = source.frame_count
    print(json.dumps(safe, ensure_ascii=False, indent=2))
    return 0 if (not result["timed_out"] and result["nodes"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())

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
import time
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


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _load_json(path: Path) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_game_state(data_dir: Path, state: dict) -> None:
    """原子写本机游戏登录确认（0600）；只在主界面稳定确认后的成功路径调用。"""
    path = Path(data_dir) / "game_login_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _authorized_platform() -> tuple[bool, str | None]:
    """读取面板持久化的一次性授权：仅授权平台与偏好一致且未撤销才放行。"""
    data_dir = Path(os.environ.get("NARUTO_DATA_DIR") or ".")
    auth = _load_json(Path(data_dir) / "game_login_auth.json")
    platform = auth.get("preferred_platform")
    if (auth.get("click_authorized") is not True
            or not platform
            or auth.get("authorized_platform") != platform):
        return False, None
    return True, platform


def _build_game_login_driver(evidence: dict):
    """生产驱动：CDP 传输 + 真机 OCR；任一依赖缺失返回 None（fail-closed）。"""
    try:
        from engine.game_login import GameLoginDriver  # noqa: PLC0415
        from engine.game_login_cdp import CdpTransport  # noqa: PLC0415
        from engine.task.detector import RapidOcrDetector  # noqa: PLC0415
    except Exception:
        return None
    transport = CdpTransport()

    def frame():
        return transport.screenshot()

    return GameLoginDriver(evidence, transport=transport,
                           ocr=RapidOcrDetector(frame_provider=frame))


def surface_run(data_dir: Path, result: dict, *, run_id: str | None = None) -> None:
    """RUNS surfacing：写 active.json + <run_id>.json（面板 /api/run 读真实状态）。

    0.1.28：run_id 改为**整轮共享**（传入 run_id 时就地更新同一条记录），
    出码/排队阶段的中间态也写进同一条 <run_id>.json（不新增文件、不反复改写
    active.json），这样「发了码→用户扫没扫→排队到第几位」在运行记录里可追溯。
    新增字段只放整数与枚举，绝不含二维码内容/URL/token。
    """
    runs = data_dir / "logs" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run_id = run_id or _run_id()
    state = {
        "succeeded": "succeeded", "blocked": "blocked", "failed": "failed",
        "running": "running",
    }.get(result.get("round"), "failed")
    record = {
        "id": run_id,
        "date": result.get("date"),
        "state": state,
        "round": result.get("round"),
        "clicks": result.get("clicks", 0),
        "login_mode": result.get("login_mode"),
        "probe_path": result.get("probe_path"),
        "frame_geometry": result.get("frame_geometry"),
        "tasks": result.get("tasks", []),
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
    }
    # 0.1.28：阶段与进度字段（只放枚举/整数）。
    for key in ("phase", "stage", "substage", "qr_issued", "qr_count",
                "qr_expired", "qr_refresh_clicked",
                "queue_position", "queue_waited_s", "queue_requeues", "queue_stalled",
                "queue_requeue_failures", "queue_session_expired"):
        if key in result:
            record[key] = result[key]
    (runs / "active.json").write_text(
        json.dumps({"id": run_id, "state": state}, ensure_ascii=False), encoding="utf-8"
    )
    (runs / f"{run_id}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _run_mfa_task_layer(data_dir: Path, task: str) -> dict:
    """MFA 三任务执行层：门禁放行后由 runner 调用；任何失败给固定原因，不降级旧锚点。"""
    def blocked(reason: str) -> dict:
        return {"round": ROUND_BLOCKED, "clicks": 0,
                "tasks": [{"task": task, "status": "blocked",
                           "phase": "mfa_execute", "reason": reason}]}

    try:
        from engine.mfa import live  # noqa: PLC0415
        from engine.mfa.runner import run_tasks  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return blocked("mfa_runtime_unavailable")
    try:
        transport = live.create_transport()
    except Exception:  # noqa: BLE001
        return blocked("mfa_runtime_unavailable")
    try:
        geometry, dpr, fit = live.resolve_geometry(data_dir, transport)
    except live.GeometryUnavailable:
        return blocked("mfa_geometry_unverified")
    except Exception:  # noqa: BLE001
        return blocked("mfa_geometry_unverified")
    log_dir = data_dir / "private" / ("mfa-log-" + _run_id())
    try:
        result = run_tasks(
            task,
            geometry=geometry,
            frame_source=live.CdpFrameSource(transport),
            click_sink=live.CdpClickSink(transport, dpr=dpr),
            swipe_sink=live.CdpSwipeSink(transport, dpr=dpr),
            log_dir=log_dir,
            security_probe=live.SecurityProbe(transport),
        )
    except Exception:  # noqa: BLE001
        return blocked("mfa_task_pipeline_failed")
    result["frame_geometry"] = {**geometry.to_dict(), "dpr": dpr, "fit": fit}
    return result


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: engine/task/runner.py <main|mail|chest|sign>", file=sys.stderr)
        return 2
    task = sys.argv[1]
    if task not in ALLOWED_TASKS:
        print(f"未知任务：{task}", file=sys.stderr)
        return 2
    # 可选模式标志（默认全关，不带标志时走原有 fail-closed 自动点击路径）：
    #   --probe-game-login  零点击取证：只截一帧落 DATA/private/，不点任何东西
    #   --manual-login      半自动登录：平台/协议/扫码由用户本人完成，程序只做稳定帧判定
    flags = set(sys.argv[2:])
    # 0.1.26：login_mode 按实际启动模式记录（probe/manual/auto），登录闸拦截等早期路径也要对。
    login_mode = ("probe" if "--probe-game-login" in flags
                  else "manual" if "--manual-login" in flags else "auto")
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
    # 0.1.28：run_id 整轮共享（出码/排队阶段的中间态就地更新同一条记录）。
    run_id = _run_id()
    qr_count = 0

    def progress_snapshot() -> dict:
        """出码/排队阶段的中间态快照（只放枚举/整数，无码内容/URL/token）。"""
        ctl = getattr(executor, "_controller", None)
        snap: dict = {
            "phase": "qr",
            "stage": "start_login",
            "substage": "qr_waiting_scan",
            "qr_issued": bool(getattr(executor, "_qr_saved", False)),
            "qr_count": qr_count,
            "qr_expired": bool(getattr(executor, "qr_expired", False)),
            "qr_refresh_clicked": bool(getattr(executor, "qr_refresh_clicked", False)),
            "login_mode": login_mode,
            "clicks": 0,
            "date": _date.today().isoformat(),
        }
        if getattr(ctl, "qr_expired", False):
            snap["substage"] = "qr_expired"
        return snap

    def on_qr_progress() -> None:
        """出码阶段回调：就地更新同一条运行记录（不新增文件、不写 reason）。"""
        nonlocal qr_count
        if getattr(executor, "_qr_saved", False) and not getattr(executor, "_qr_progress_counted", False):
            qr_count += 1
            executor._qr_progress_counted = True
        snap = progress_snapshot()
        snap["qr_count"] = qr_count
        surface_run(data_dir, {**snap, "round": "running"}, run_id=run_id)

    def on_queue_progress() -> None:
        """排队阶段回调：就地更新同一条运行记录（带位次/等待时长/重排次数）。"""
        ctl = getattr(executor, "_controller", None)
        snap = progress_snapshot()
        snap["phase"] = "queue"
        snap["stage"] = "game_window"
        snap["substage"] = "queue_waiting"
        snap["queue_position"] = getattr(ctl, "queue_position", None)
        snap["queue_waited_s"] = int(getattr(ctl, "queue_waited_s", 0) or 0)
        snap["queue_requeues"] = int(getattr(ctl, "queue_requeues", 0) or 0)
        snap["queue_stalled"] = bool(getattr(ctl, "queue_stalled", False))
        # 0.1.29：回页失败计数（独立于点启动配额）。
        snap["queue_requeue_failures"] = int(getattr(ctl, "queue_requeue_failures", 0) or 0)
        snap["queue_session_expired"] = bool(getattr(ctl, "queue_session_expired", False))
        surface_run(data_dir, {**snap, "round": "running"}, run_id=run_id)

    # 真实执行器（NARUTO_EXECUTOR=1）：先过登录闸出码等扫码（人工），会话就绪再跑任务
    if getattr(executor, "ensure_start_login", None) is not None:
        print('[runner] 登录闸：检查 START 会话')
        setattr(executor, 'progress_callback', on_qr_progress)
        if not executor.ensure_start_login():
            phase, failure = start_failure(executor, login=True)
            result = {
                "date": _date.today().isoformat(),
                "round": ROUND_BLOCKED,
                "clicks": 0,
                "login_mode": login_mode,
                "tasks": [{"task": task, "status": "blocked", "phase": phase, "reason": failure}],
                # 0.1.28：出码阶段字段（含过期观测），供运行记录追溯。
                "phase": "qr",
                "stage": "start_login",
                "substage": "qr_blocked",
                "qr_issued": bool(getattr(executor, "_qr_saved", False)),
                "qr_count": qr_count,
                "qr_expired": bool(getattr(executor, "qr_expired", False)),
                "qr_refresh_clicked": bool(getattr(executor, "qr_refresh_clicked", False)),
            }
            surface_run(data_dir, result, run_id=run_id)
            print(f'BLOCKED: 登录闸未放行 phase={phase} reason={failure}')
            return 3
        print("[login] START 页面登录标志复核通过，准备检查启动按钮")
        if task == "login":
            print("[login] 仅登录任务完成，不启动游戏/不执行任务")
            result = {
                "date": _date.today().isoformat(),
                "round": ROUND_SUCCEEDED,
                "clicks": 0,
                "login_mode": login_mode,
                "tasks": [{"task": "login", "status": "succeeded"}],
            }
            surface_run(data_dir, result, run_id=run_id)
            return 0
        # 0.1.17：登录后先进游戏——真实点击「启动游戏」→ 等 /game/ 窗口（timeout）→
        # 等画面就绪（ready_timeout，排队可数十分钟）；画面就绪后再跑任务流水线
        # （锚点点击依赖游戏画面帧坐标）。失败原因可区分（last_enter：queue_timeout=排队未轮到）。
        if getattr(executor, "enter_game", None) is not None:
            ctl = getattr(executor, '_controller', None)
            if ctl is not None:
                setattr(ctl, 'progress_callback', on_queue_progress)
                setattr(ctl, 'requeue_limit', 2)
            if not executor.enter_game(timeout=60, ready_timeout=3600):
                phase, failure = start_failure(executor)
                print(f'BLOCKED: 进游戏失败 phase={phase} reason={failure}')
                result = {
                    "date": _date.today().isoformat(),
                    "round": ROUND_BLOCKED,
                    "clicks": 0,
                    "login_mode": login_mode,
                    "tasks": [{"task": task, "status": "blocked", "phase": phase, "reason": failure}],
                    # 0.1.28：排队进度进运行记录（只放整数/枚举）。
                    "phase": "queue",
                    "stage": "game_window",
                    "substage": "queue_failed",
                    "queue_position": getattr(ctl, "queue_position", None),
                    "queue_waited_s": int(getattr(ctl, "queue_waited_s", 0) or 0),
                    "queue_requeues": int(getattr(ctl, "queue_requeues", 0) or 0),
                    "queue_stalled": bool(getattr(ctl, "queue_stalled", False)),
                    "queue_requeue_failures": int(getattr(ctl, "queue_requeue_failures", 0) or 0),
                    "queue_session_expired": bool(getattr(ctl, "queue_session_expired", False)),
                }
                surface_run(data_dir, result, run_id=run_id)
                return 3
            # 返回后立即进流水线（游戏长时间不操作会被踢出，真机实测）
            print('[runner] 已进入游戏画面 phase=ready reason=canvas_ready')
            if task == "game":
                from engine.game_login import (  # noqa: PLC0415
                    GameLoginRuntime, ManualLoginRuntime, evidence_status, load_evidence,
                    probe_game_login,
                )

                # 模式一：零点击取证（默认关，必须显式 --probe-game-login）。
                # 只截一帧落 DATA/private/，clicks 恒为 0；安全词/未知画面不保存、不重试。
                if "--probe-game-login" in flags:
                    probe_driver = _build_game_login_driver({})
                    outcome = (probe_game_login(data_dir, probe_driver)
                               if probe_driver is not None
                               else {"ok": False, "reason": "game_login_driver_unavailable",
                                     "clicks": 0, "saved": False})
                    probed = outcome.get("ok") is True
                    print('[game_probe] reason=%s clicks=0 saved=%s'
                          % (outcome.get("reason"), outcome.get("saved")))
                    result = {
                        "date": _date.today().isoformat(),
                        "round": ROUND_SUCCEEDED if probed else ROUND_BLOCKED,
                        "clicks": 0,
                        "login_mode": "probe",
                        "probe_path": outcome.get("path"),
                        "tasks": [{"task": "game",
                                   "status": "succeeded" if probed else "blocked",
                                   "phase": "game_login_probe",
                                   "reason": outcome.get("reason")}],
                    }
                    surface_run(data_dir, result, run_id=run_id)
                    return 0 if probed else 3
                # 模式二：半自动登录（默认关，必须显式 --manual-login）。
                # 平台/协议/扫码全部由用户本人在实时画面完成；程序零点击，
                # 只做多特征 OCR + 连续稳定帧判定，达标才写 authenticated。
                if "--manual-login" in flags:
                    manual_driver = _build_game_login_driver({})
                    outcome = ({"ok": False, "reason": "game_login_driver_unavailable",
                                "clicks": [], "probe_path": None}
                               if manual_driver is None
                               else ManualLoginRuntime(manual_driver,
                                                       data_dir=data_dir).run())
                    if outcome.get("ok"):
                        _write_game_state(data_dir, {
                            "authenticated": True,
                            "main_screen_confirmed_by": "ocr_stable",
                            "checked_at": _now_iso(),
                            "evidence_version": None,
                            "evidence_sha256": None,
                            "mode": "manual_login",
                            "next_entry_requires_reverify": False,
                            "reason": None,
                        })
                        print('[game_login] 半自动登录：主界面连续稳定帧确认，'
                              '写入 authenticated=true（用户本人操作，程序零点击）')
                        surface_run(data_dir, {
                            "date": _date.today().isoformat(),
                            "round": ROUND_SUCCEEDED,
                            "clicks": 0,
                            "login_mode": "manual",
                            "probe_path": outcome.get("probe_path"),
                            "tasks": [{"task": "game", "status": "succeeded"}],
                        }, run_id=run_id)
                        return 0
                    manual_reason = outcome.get("reason") or "game_login_state_unknown"
                    print(f'BLOCKED: 半自动登录未确认主界面 reason={manual_reason} clicks=0')
                    result = {
                        "date": _date.today().isoformat(),
                        "round": ROUND_BLOCKED,
                        "clicks": 0,
                        "login_mode": "manual",
                        "probe_path": outcome.get("probe_path"),
                        "tasks": [{"task": "game", "status": "blocked",
                                   "phase": "game_login_manual", "reason": manual_reason}],
                    }
                    surface_run(data_dir, result, run_id=run_id)
                    return 3
                ready, reason = evidence_status(data_dir)
                result = None
                if ready:
                    evidence = load_evidence(data_dir)
                    authorized, platform = _authorized_platform()
                    if not authorized:
                        reason = "game_login_not_authorized"
                    else:
                        driver = _build_game_login_driver(evidence)
                        if driver is None:
                            reason = "game_login_driver_unavailable"
                        else:
                            outcome = GameLoginRuntime(
                                evidence, driver, platform=platform, authorized=True,
                            ).run()
                            if outcome.get("ok"):
                                _write_game_state(data_dir, {
                                    "authenticated": True,
                                    "main_screen_confirmed_by": "ocr_stable",
                                    "checked_at": _now_iso(),
                                    "evidence_version": evidence.get("version"),
                                    "evidence_sha256": evidence.get("sha256"),
                                    "next_entry_requires_reverify": False,
                                    "reason": None,
                                })
                                print('[game_login] 主界面连续稳定帧确认，写入 authenticated=true')
                                clicked = outcome.get("clicks") or []
                                surface_run(data_dir, {
                                    "date": _date.today().isoformat(),
                                    "round": ROUND_SUCCEEDED,
                                    "clicks": len(clicked) if isinstance(clicked, list) else 0,
                                    "login_mode": "auto",
                                    "tasks": [{"task": "game", "status": "succeeded"}],
                                }, run_id=run_id)
                                return 0
                            reason = outcome.get("reason") or "game_login_state_unknown"
                if reason != "game_login_evidence_unavailable" or not ready:
                    print(f'BLOCKED: 游戏内登录门未通过 reason={reason}')
                result = {
                    "date": _date.today().isoformat(),
                    "round": ROUND_BLOCKED,
                    "clicks": 0,
                    "login_mode": "auto",
                    "tasks": [{"task": "game", "status": "blocked",
                               "phase": "game_login", "reason": reason}],
                }
                surface_run(data_dir, result, run_id=run_id)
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
                    "login_mode": "auto",
                    "tasks": [{"task": task, "status": "blocked",
                               "phase": "mfa_gate", "reason": gate_reason}],
                }
                surface_run(data_dir, result, run_id=run_id)
                return 3
            # 门禁放行：默认走 MFA 三任务执行层；NARUTO_TASK_ENGINE=legacy 才回退旧 RoundFlow。
            if os.environ.get("NARUTO_TASK_ENGINE", "").strip().lower() != "legacy":
                result = _run_mfa_task_layer(data_dir, task)
                result["date"] = _date.today().isoformat()
                result["login_mode"] = "auto"
                (data_dir / "task_result.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
                surface_run(data_dir, result, run_id=run_id)
                for tr in result.get("tasks", []):
                    if tr.get("status") == "blocked":
                        print("BLOCKED: %s" % (tr.get("reason") or "blocked"))
                print(f"round={result['round']} clicks={result['clicks']} "
                      f"tasks={[t['status'] for t in result['tasks']]}")
                if result["round"] == ROUND_SUCCEEDED:
                    return 0
                if result["round"] == ROUND_BLOCKED:
                    return 3
                return 1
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
    # 自动路径（main/mail/chest/sign）的运行记录同样必须带 login_mode，供审计对账。
    result["login_mode"] = "auto"
    (data_dir / "task_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    surface_run(data_dir, result, run_id=run_id)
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

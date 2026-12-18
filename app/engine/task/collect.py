"""锚点真机采集 CLI（0.1.15，L2 采集端）：连已登录 START 会话 → 进游戏 → 采集锚点证据。

stage5 回填链路缺失的采集端：backfill.py 只有「读 session + candidates → 回填 verified」，
没有生成 session 帧证据的入口。本工具补上：复用真实执行器（登录闸幂等、已登录不扫码），
进入游戏画面后，对每个锚点按契约采集 ≥10 帧（含 ≥3 次冷启动），OCR 命中关键词框写入
detections，生成 session.json（帧 sha256 校验）+ candidates.json（归一化 ROI），
供 `backfill.py --apply` 回填 verified（门禁/红线不变：≥8/10、≤2px、sha256 拒伪）。

用法（真机，NARUTO_EXECUTOR=1，面板同 env）：
    NARUTO_DATA_DIR=<data> NARUTO_EXECUTOR=1 \
    python engine/task/collect.py --anchor mail_entry \
        --session <data>/private/anchors-session/mail_entry \
        [--frames 12] [--cold-starts 3] [--confirm]

采集交互：每个冷启动轮次，提示用户把画面导航到目标页（进任务页/打开领取弹窗），
确认后连续截帧；OCR 命中锚点关键词的帧记 detections。帧只写 session 目录（0600/0700，
红线：码值/URL/token 不落盘）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from engine.task.anchors import ANCHOR_IDS  # noqa: E402
from engine.task.executor import resolve_executor  # noqa: E402

# 锚点 -> OCR 关键词候选（真机 UI 文本校准后定稿；多关键词取最先命中）。
ANCHOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "mail_entry": ("邮箱", "邮件"),
    "mail_claim": ("领取", "一键领取", "领取全部"),
    "chest_entry": ("活跃宝箱", "宝箱", "活跃"),
    "chest_claim": ("领取", "一键领取"),
    "sign_entry": ("月签到", "签到"),
    "sign_claim": ("签到", "领取"),
    "ramen_entry": ("一乐拉面", "拉面"),
    "ramen_claim": ("领取", "吃面", "拉面"),
}

MIN_FRAMES = 10
MIN_HIT_RATE = 0.8
MAX_DEVIATION_PX = 2
REQUIRED_COLD_STARTS = 3


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wait_user(confirm: bool, prompt: str) -> None:
    """一次一步：每轮等用户确认画面已就位（-y 跳过等 8 秒自动继续）。"""
    print(prompt, flush=True)
    if confirm:
        try:
            input("> 画面就位后回车继续（q 放弃本轮）：")
        except EOFError:
            pass
    else:
        time.sleep(8)


def collect_anchor(
    *,
    anchor_id: str,
    session_dir: Path,
    executor: Any,
    detector: Any,
    frames: int,
    cold_starts: int,
    confirm: bool,
    round_prompts: tuple[str, ...] | None = None,
) -> int:
    """采集单锚点。round_prompts：每轮提示后缀（批次采集第 2/3 轮用「离开再进入目标页」，
    默认 None = 原「进入目标页」语义，collect.py 单锚点契约不变）。"""
    if anchor_id not in ANCHOR_IDS:
        print(f"COLLECT-REJECTED: 未定稿锚点 {anchor_id}", file=sys.stderr)
        return 2
    task_hint = {
        "mail": "邮箱",
        "chest": "活跃宝箱",
        "sign": "月签到/一乐拉面",
        "ramen": "一乐拉面",
    }
    hint = "该锚点"
    for task, name in task_hint.items():
        if anchor_id.startswith(task):
            hint = name
            break
    session_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(session_dir, 0o700)
    frames_dir = session_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    content_rect = executor.content_rect()
    ox, oy, ow, oh = content_rect
    print("[collect] 锚点=%s 提示=%s content_rect=%s" % (anchor_id, hint, content_rect))

    session_frames: list[dict[str, Any]] = []
    per_cold_hits: dict[int, list[tuple[int, int]]] = {}
    all_boxes: list[tuple[int, int, int, int]] = []
    for cold in range(1, cold_starts + 1):
        if round_prompts and cold - 1 < len(round_prompts):
            action = round_prompts[cold - 1]
        else:
            action = "进入"
        wait_user(confirm, "[collect] 第 %d/%d 轮：请在游戏画面里%s「%s」目标页，就位后确认（冷启动轮）" % (
            cold, cold_starts, action, hint))
        got = 0
        attempts = 0
        while got < frames and attempts < frames + 6:
            frame = executor.frame_provider()()
            attempts += 1
            if not frame:
                print("[collect] 取帧失败（第 %d 轮 第 %d 次），等待重试…" % (cold, attempts))
                time.sleep(2)
                continue
            name = "cold%d-f%02d.png" % (cold, got + 1)
            path = frames_dir / name
            path.write_bytes(frame)
            os.chmod(path, 0o600)
            box: list[int] | None = None
            items = detector.ocr_items(content_rect) if getattr(detector, "ocr_items", None) else []
            hit_item = next(
                ((text, b) for text, b in items if any(k in text for k in ANCHOR_KEYWORDS[anchor_id])),
                None,
            )
            if hit_item is not None:
                box = list(hit_item[1])
                all_boxes.append(hit_item[1])
                per_cold_hits.setdefault(cold, []).append(
                    (hit_item[1][0] + hit_item[1][2] // 2, hit_item[1][1] + hit_item[1][3] // 2))
            session_frames.append({
                "path": "frames/" + name,
                "sha256": sha256_bytes(frame),
                "cold_start": cold,
                "detections": {anchor_id: box} if box else {},
                "ocr_hit": hit_item[0] if hit_item else None,
            })
            got += 1
            print("[collect] 第 %d 轮 帧 %02d 已存 %s（OCR 命中=%s）" % (
                cold, got, name, hit_item[0] if hit_item else "无"))
            time.sleep(2)
    manifest = {
        "schema_version": 1,
        "anchor_id": anchor_id,
        "content_rect": list(content_rect),
        "frames": session_frames,
    }
    (session_dir / "session.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.chmod(session_dir / "session.json", 0o600)
    # candidates：命中框包围盒归一化 ROI（backfill 校验 0-1；无命中则整屏占位等真机校准）
    if all_boxes:
        left = min(b[0] for b in all_boxes)
        top = min(b[1] for b in all_boxes)
        right = max(b[0] + b[2] for b in all_boxes)
        bottom = max(b[1] + b[3] for b in all_boxes)
        roi = [left / ow, top / oh, (right - left) / ow, (bottom - top) / oh]
    else:
        roi = [0.0, 0.0, 1.0, 1.0]
    candidates = {anchor_id: [max(0.0, min(1.0, v)) for v in roi]}
    (session_dir / "candidates.json").write_text(
        json.dumps(candidates, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.chmod(session_dir / "candidates.json", 0o600)
    print("[collect] 完成：%d 帧 / %d 冷启动（%s）" % (
        len(session_frames), len(per_cold_hits), session_dir))
    return 0


def _acquire_collecting_lock(data_dir: Path) -> Path:
    """0.1.17 采集互斥：写 DATA/collecting.lock（含 pid），面板 /api/status 据此暴露
    collecting=true、start_task 据此拒绝运行任务（防误触「开始完整运行」顶掉采集浏览器）。"""
    lock = data_dir / "collecting.lock"
    lock.write_text(
        json.dumps({"pid": os.getpid(), "started_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                   ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(lock, 0o600)
    except OSError:
        pass
    return lock


def _release_collecting_lock(data_dir: Path) -> None:
    lock = data_dir / "collecting.lock"
    try:
        lock.unlink()
    except OSError:
        pass


def _reset_session_dir(session_dir: Path) -> None:
    """0.1.17：重跑自清该锚点 session 中间产物（保留目录结构），避免新旧轮帧混淆。"""
    if not session_dir.exists():
        return
    for name in ("session.json", "candidates.json"):
        p = session_dir / name
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass
    frames = session_dir / "frames"
    if frames.is_dir():
        for f in frames.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description="锚点真机采集（stage5 证据生成）")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--frames", type=int, default=MIN_FRAMES)
    parser.add_argument("--cold-starts", type=int, default=REQUIRED_COLD_STARTS)
    parser.add_argument("--confirm", action="store_true", help="每轮等用户回车确认（默认等 8 秒）")
    args = parser.parse_args()

    if args.frames < MIN_FRAMES or args.cold_starts < REQUIRED_COLD_STARTS:
        print("COLLECT-REJECTED: 帧/冷启动不得低于契约（%d 帧 / %d 冷启动）" % (
            MIN_FRAMES, REQUIRED_COLD_STARTS), file=sys.stderr)
        return 2

    data_dir = Path(os.environ.get("NARUTO_DATA_DIR", "/var/apps/naruto-daily/var"))
    qr_file = data_dir / "private" / "qrcode_login.png"
    if os.environ.get("NARUTO_EXECUTOR") != "1":
        print("COLLECT-REJECTED: 采集必须 NARUTO_EXECUTOR=1（真实浏览器）", file=sys.stderr)
        return 2
    lock = _acquire_collecting_lock(data_dir)
    print("[collect] 采集互斥已开（collecting.lock pid=%d，面板将拒绝运行任务）" % os.getpid())
    try:
        return _run_collect(data_dir, qr_file, args)
    finally:
        _release_collecting_lock(data_dir)
        print("[collect] 采集互斥已释放")


def _run_collect(data_dir: Path, qr_file: Path, args: argparse.Namespace) -> int:
    _reset_session_dir(args.session)
    executor = resolve_executor(data_dir=data_dir, qr_file=qr_file)
    print("[collect] 连接 START 会话（已登录不扫码）…")
    if not executor.ensure_start_login(scan_timeout=60):
        print("COLLECT-REJECTED: 登录闸未放行（会话未建立）", file=sys.stderr)
        return 3
    print("[collect] 登录成功，进入游戏…")
    # 0.1.17：真实点击「启动游戏」→ /game/ 窗口（timeout）→ 画面就绪
    # （ready_timeout，排队可数十分钟）；失败原因可区分（queue_timeout=排队未轮到）。
    if not executor.enter_game(timeout=60, ready_timeout=1800):
        _le = getattr(executor, "last_enter", None) or {}
        _reason = str(_le.get("reason") or "unknown")
        if _reason == "queue_timeout":
            _q = _le.get("queue")
            _pos = "（最后位次=%s）" % _q["position"] if isinstance(_q, dict) and _q.get("position") is not None else ""
            print("COLLECT-REJECTED: 进游戏失败：排队未轮到%s" % _pos, file=sys.stderr)
        else:
            print("COLLECT-REJECTED: 进游戏失败（%s）" % _reason, file=sys.stderr)
        return 3
    # content_rect 在切窗后重取（0.1.16 假成功时取到的是详情页 1280x720）
    print("[collect] 已进入游戏画面（切窗后 content_rect=%s）" % (executor.content_rect(),))
    detector = executor.detector() if hasattr(executor, "detector") else None
    if detector is None:
        from engine.task.detector import RapidOcrDetector  # noqa: PLC0415

        detector = RapidOcrDetector(frame_provider=executor.frame_provider())
    return collect_anchor(
        anchor_id=args.anchor, session_dir=args.session, executor=executor,
        detector=detector, frames=args.frames, cold_starts=args.cold_starts,
        confirm=args.confirm,
    )


if __name__ == "__main__":
    raise SystemExit(main())

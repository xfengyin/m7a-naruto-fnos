"""批次锚点采集编排（0.1.17，架构师裁定 / 产品经理拍板「抽样跨会话标配」）。

一次登录 + 一次进游戏（0.1.17 真 CDP 点击 /game/ 窗口 + 排队识别，只排一次队），
8 锚点按固定顺序各采 3 轮（=3 次独立进入目标页，第 2/3 轮提示「离开再进入」）；
抽样锚点（默认 mail_entry）在批次完成后第二次进游戏复采 ≥1 轮到 `<anchor>-xs/`
（跨会话稳定样本）。backfill 判据与代码零改动：目录结构与 collect.py 逐字节同构，
逐锚点 `backfill.py --session …/<anchor> --candidates …/<anchor>/candidates.json` dry-run/apply。

复用 collect.py 的 collect_anchor()/wait_user/_acquire_collecting_lock/_release_collecting_lock/
_reset_session_dir（import，不复制逻辑）；collect.py 保持单锚点复跑工具、A4 契约不变。

用法（真机，NARUTO_EXECUTOR=1）：
  NARUTO_DATA_DIR=<data> NARUTO_EXECUTOR=1 python engine/task/collect_batch.py \
    --session-root <data>/private/anchors-session \
    [--anchors a,b,c...] [--frames 10] [--cold-starts 3] [--confirm] [--resume] [--only a,b] \
    [--xs-anchor mail_entry|none]

红线：不做自动点击/保活/模拟输入（踢出只观察）；帧只写 session 目录 0600/0700；
证据 sha256 可复核；某锚点 OCR 全不中 → 记 FAILED 继续下一锚点，批次末尾打印清单。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from engine.task.anchors import ANCHOR_IDS  # noqa: E402
from engine.task.backfill import load_candidates, load_session, measure  # noqa: E402
from engine.task.collect import (  # noqa: E402
    _acquire_collecting_lock,
    _release_collecting_lock,
    _reset_session_dir,
    collect_anchor,
)
from engine.task.executor import resolve_executor  # noqa: E402

DEFAULT_ANCHORS = list(ANCHOR_IDS)
SESSION_SOFT_LIMIT_SECONDS = 90 * 60  # 采集会话软上限（含用户导航等待）
QUEUE_READY_TIMEOUT = 1800  # 进游戏排队上限（实测约 25 分钟）
KICKED_KEYWORDS = ("已退出游戏", "退出游戏", "连接已断开")
STATUS_FILE = "STATUS.json"


def _anchor_passed(session_dir: Path, anchor_id: str) -> bool:
    """backfill 判定该锚点是否已 PASS（--resume 跳过依据；判据零改动）。"""
    try:
        rect, frames = load_session(session_dir)
        candidates = load_candidates(session_dir / "candidates.json")
    except Exception:  # noqa: BLE001 - 目录缺失/帧不完整 → 未达标
        return False
    for m in measure(rect, frames, candidates):
        if m.anchor_id == anchor_id:
            return bool(m.accepted)
    return False


def _detect_kicked(executor: Any, detector: Any, content_rect: tuple[int, int, int, int]) -> bool:
    """纯观察踢出检测（不做任何自动操作）：
    帧连续为空 / 不在 /game/ 页 / OCR 命中「已退出游戏」任一 → True。"""
    empty = 0
    for _ in range(3):
        try:
            frame = executor.frame_provider()()
        except Exception:  # noqa: BLE001
            frame = None
        if not frame:
            empty += 1
        else:
            break
    if empty >= 3:
        return True
    ctl = getattr(executor, "_controller", None)
    if ctl is not None and hasattr(ctl, "_on_game_page"):
        try:
            if not ctl._on_game_page():
                return True
        except Exception:  # noqa: BLE001
            return True
    if detector is not None and getattr(detector, "ocr_items", None):
        try:
            items = detector.ocr_items(content_rect)
        except Exception:  # noqa: BLE001
            items = []
        if any(any(k in t for k in KICKED_KEYWORDS) for t, _b in items):
            return True
    return False


def _write_status(session_root: Path, state: str, anchor: str | None, extra: dict[str, Any] | None = None) -> None:
    payload = {"state": state, "anchor": anchor, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if extra:
        payload.update(extra)
    session_root.mkdir(parents=True, exist_ok=True)
    (session_root / STATUS_FILE).write_text(
        json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _entered_game(executor: Any) -> bool:
    """0.1.17 真 CDP 进游戏（登录闸幂等不重扫 → enter_game：点「启动游戏」/game/ 窗口 + 排队）。"""
    if not executor.ensure_start_login(scan_timeout=60):
        print("COLLECT-BATCH-REJECTED: 登录闸未放行（会话未建立）", file=sys.stderr)
        return False
    _le = getattr(executor, "enter_game", None)
    if _le is None:
        print("COLLECT-BATCH-REJECTED: executor 缺 enter_game 桥接", file=sys.stderr)
        return False
    if not executor.enter_game(timeout=60, ready_timeout=QUEUE_READY_TIMEOUT):
        le = getattr(executor, "last_enter", None) or {}
        reason = str(le.get("reason") or "unknown")
        print("COLLECT-BATCH-REJECTED: 进游戏失败（%s）" % reason, file=sys.stderr)
        return False
    print("[collect_batch] 已进入游戏画面（切窗后 content_rect=%s）" % (executor.content_rect(),))
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="批次锚点采集（单会话 8 锚点 × 3 轮 + 跨会话样本）")
    parser.add_argument("--session-root", type=Path, required=True)
    parser.add_argument("--anchors", default=",".join(DEFAULT_ANCHORS))
    parser.add_argument("--frames", type=int, default=10)
    parser.add_argument("--cold-starts", type=int, default=3)
    parser.add_argument("--confirm", action="store_true", help="每轮等用户回车确认（默认等 8 秒）")
    parser.add_argument("--resume", action="store_true", help="跳过已有且 backfill PASS 的锚点")
    parser.add_argument("--only", default=None, help="只采指定锚点（逗号分隔，配合 --resume 续跑）")
    parser.add_argument("--xs-anchor", default="mail_entry", help="跨会话抽样锚点（none 关闭）")
    args = parser.parse_args()

    anchors = [a.strip() for a in args.anchors.split(",") if a.strip()]
    if args.only:
        anchors = [a.strip() for a in args.only.split(",") if a.strip()]
    unknown = [a for a in anchors if a not in ANCHOR_IDS]
    if unknown:
        print("COLLECT-BATCH-REJECTED: 未定稿锚点 %s" % unknown, file=sys.stderr)
        return 2
    if args.frames < 10 or args.cold_starts < 3:
        print("COLLECT-BATCH-REJECTED: 帧/冷启动不得低于契约（10 帧 / 3 冷启动）", file=sys.stderr)
        return 2

    data_dir = Path(os.environ.get("NARUTO_DATA_DIR", "/var/apps/naruto-daily/var"))
    if os.environ.get("NARUTO_EXECUTOR") != "1":
        print("COLLECT-BATCH-REJECTED: 采集必须 NARUTO_EXECUTOR=1（真实浏览器）", file=sys.stderr)
        return 2
    lock = _acquire_collecting_lock(data_dir)
    print("[collect_batch] 采集互斥已开（collecting.lock pid=%d）" % os.getpid())
    session_root = args.session_root
    session_root.mkdir(parents=True, exist_ok=True)
    os.chmod(session_root, 0o700)
    _write_status(session_root, "running", None)

    round_prompts = ("进入", "离开后再进入", "再次离开后进入")
    failed: list[str] = []
    xs_done = False
    started = time.monotonic()
    try:
        executor = _make_executor(data_dir)
        if not _entered_game(executor):
            _write_status(session_root, "ENTER_FAILED", None)
            return 3
        detector = executor.detector() if hasattr(executor, "detector") else None
        if detector is None:
            from engine.task.detector import RapidOcrDetector  # noqa: PLC0415

            detector = RapidOcrDetector(frame_provider=executor.frame_provider())
        content_rect = executor.content_rect()
        for i, anchor in enumerate(anchors, 1):
            if time.monotonic() - started > SESSION_SOFT_LIMIT_SECONDS:
                print("[collect_batch] 会话软上限 90 分钟到，中断（--resume 续跑）")
                _write_status(session_root, "SOFT_LIMIT", anchor, {"remaining": anchors[i:]})
                return 0 if not failed else 1
            session_dir = session_root / anchor
            if args.resume and _anchor_passed(session_dir, anchor):
                print("[collect_batch] --resume：%s 已 PASS，跳过" % anchor)
                continue
            if _detect_kicked(executor, detector, content_rect):
                print("[collect_batch] 检测到踢出（帧空/离页/退出文案），写 STATUS 退出（重进后 --resume）")
                _write_status(session_root, "KICKED", anchor, {"remaining": anchors[i:]})
                return 0 if not failed else 1
            print("[collect_batch] 锚点 %d/%d：%s" % (i, len(anchors), anchor))
            _reset_session_dir(session_dir)
            rc = collect_anchor(
                anchor_id=anchor, session_dir=session_dir, executor=executor, detector=detector,
                frames=args.frames, cold_starts=args.cold_starts, confirm=args.confirm,
                round_prompts=round_prompts,
            )
            if rc != 0:
                failed.append(anchor)
                continue
            if _anchor_passed(session_dir, anchor):
                print("[collect_batch] %s backfill PASS" % anchor)
            else:
                print("[collect_batch] %s 采完但未达标（帧不足/命中率/冷启动/偏差）——记 FAILED，可 --only 重采" % anchor)
                failed.append(anchor)
        # 跨会话抽样（标配）：批次完成后第二次进游戏再排一次队
        xs = args.xs_anchor
        if xs and xs != "none" and xs in ANCHOR_IDS:
            print("[collect_batch] 跨会话抽样：%s（第二次进游戏，再排一次队）" % xs)
            if _entered_game(executor):
                _detector = detector  # 复用同实例 OCR
                xs_dir = session_root / (xs + "-xs")
                _reset_session_dir(xs_dir)
                collect_anchor(
                    anchor_id=xs, session_dir=xs_dir, executor=executor, detector=_detector,
                    frames=args.frames, cold_starts=1, confirm=args.confirm,
                    round_prompts=("进入",),
                )
                xs_done = True
            else:
                print("[collect_batch] 跨会话抽样进游戏失败（--resume 后 --only %s 重采）" % xs)
                failed.append(xs + "-xs")
        _write_status(session_root, "done" if not failed else "partial",
                      None, {"failed": failed, "xs_done": xs_done})
        if failed:
            print("[collect_batch] FAILED 清单: %s（校准 OCR 关键词后 --only 重采）" % ",".join(failed))
            return 1
        print("[collect_batch] 全部锚点 PASS（含跨会话样本 %s）" % (xs_done and xs or "无"))
        return 0
    finally:
        _release_collecting_lock(data_dir)
        print("[collect_batch] 采集互斥已释放")


def _make_executor(data_dir: Path):
    qr_file = data_dir / "private" / "qrcode_login.png"
    return resolve_executor(data_dir=data_dir, qr_file=qr_file)


if __name__ == "__main__":
    raise SystemExit(main())

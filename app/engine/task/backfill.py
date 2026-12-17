"""锚点回填工具（L1 批 2，沿用旧方案已定稿契约）：把真机采集证据变成 verified。

用法（默认 dry-run，不写盘）：
    NARUTO_DATA_DIR=<data> python engine/task/backfill.py \
        --session <dir> --candidates <candidates.json> \
        [--anchors anchors.json] [--evidence evidence/anchors.json] [--apply] [--json]

判定：每锚点 ≥10 帧、命中率 ≥8/10、≥3 次冷启动、跨冷启动每边偏差 ≤2px；
帧 sha256 重算不符即拒（伪造证据防线）；verified 只经 mark_verified(stage=stage5)。
退出码：0 达标 / 1 未达标 / 2 证据不可用。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.task.anchors import STAGE5, ANCHOR_IDS, AnchorRegistry

MIN_HIT_RATE = 0.8
MAX_DEVIATION_PX = 2
MIN_FRAMES = 10
REQUIRED_COLD_STARTS = 3

Roi = tuple[float, float, float, float]


@dataclass
class Measurement:
    anchor_id: str
    frames: int
    hits: int
    cold_starts: int
    deviation_px: int
    accepted: bool
    reason: str | None
    center: tuple[int, int] | None
    roi: Roi | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "anchor_id": self.anchor_id,
            "frames": self.frames,
            "hits": self.hits,
            "hit_rate": round(self.hits / self.frames, 4) if self.frames else 0.0,
            "cold_starts": self.cold_starts,
            "max_deviation_px": self.deviation_px,
            "accepted": self.accepted,
            "reason": self.reason,
            "center": list(self.center) if self.center else None,
            "roi": list(self.roi) if self.roi else None,
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_session(session_dir: Path) -> tuple[tuple[int, int, int, int], list[dict[str, Any]]]:
    manifest = session_dir / "session.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    rect = tuple(int(v) for v in raw["content_rect"])
    frames: list[dict[str, Any]] = []
    for item in raw["frames"]:
        actual = sha256_file(session_dir / item["path"])
        if actual != item["sha256"]:
            raise ValueError(f"帧 sha256 与记录不符（疑似伪造证据）：{item['path']}")
        frames.append(item)
    return rect, frames  # type: ignore[return-value]


def load_candidates(path: Path) -> dict[str, Roi]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, Roi] = {}
    for aid, value in raw.items():
        if aid not in ANCHOR_IDS:
            raise ValueError(f"未定稿锚点：{aid}")
        roi = tuple(float(v) for v in value)
        if len(roi) != 4 or any(not 0.0 <= v <= 1.0 for v in roi):
            raise ValueError(f"{aid} ROI 必须归一化 0-1")
        out[aid] = roi  # type: ignore[assignment]
    return out


def measure(rect: tuple[int, int, int, int], frames: list[dict[str, Any]], candidates: dict[str, Roi]) -> list[Measurement]:
    ox, oy, ow, oh = rect
    out: list[Measurement] = []
    for aid in ANCHOR_IDS:
        roi = candidates.get(aid)
        if roi is None:
            continue
        observed: list[tuple[int, tuple[int, int]]] = []
        for frame in frames:
            box = frame["detections"].get(aid)
            if box is None:
                continue
            x, y, w, h = (int(v) for v in box)
            observed.append((int(frame["cold_start"]), (x + w // 2, y + h // 2)))
        hits = [p for (_, p) in observed if _inside(p, roi, (ox, oy, ow, oh))]
        colds = sorted({cold for cold, _ in observed})
        means: dict[int, tuple[int, int]] = {}
        for cold in colds:
            pts = [p for c, p in observed if c == cold]
            means[cold] = (sum(p[0] for p in pts) // len(pts), sum(p[1] for p in pts) // len(pts))
        dev = 0
        if means:
            dev = max(max(p[0] for p in means.values()) - min(p[0] for p in means.values()),
                      max(p[1] for p in means.values()) - min(p[1] for p in means.values()))
        accepted, reason = True, None
        if len(observed) < MIN_FRAMES:
            accepted, reason = False, f"frames_insufficient: {len(observed)} < {MIN_FRAMES}"
        elif len(hits) / len(observed) < MIN_HIT_RATE:
            accepted, reason = False, f"hit_rate_low: {len(hits)}/{len(observed)} < {MIN_HIT_RATE}"
        elif len(colds) < REQUIRED_COLD_STARTS:
            accepted, reason = False, f"cold_starts_insufficient: {len(colds)} < {REQUIRED_COLD_STARTS}"
        elif dev > MAX_DEVIATION_PX:
            accepted, reason = False, f"deviation_too_large: {dev}px > {MAX_DEVIATION_PX}px"
        center = (sum(p[0] for p in hits) // len(hits), sum(p[1] for p in hits) // len(hits)) if hits else None
        out.append(Measurement(aid, len(observed), len(hits), len(colds), dev, accepted, reason, center, roi if accepted else None))
    return out


def _inside(point: tuple[int, int], roi: Roi, rect: tuple[int, int, int, int]) -> bool:
    x, y = point
    ox, oy, ow, oh = rect
    left = ox + roi[0] * ow
    top = oy + roi[1] * oh
    return left <= x <= ox + (roi[0] + roi[2]) * ow and top <= y <= oy + (roi[1] + roi[3]) * oh


def main() -> int:
    parser = argparse.ArgumentParser(description="锚点回填（默认 dry-run）")
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--anchors", type=Path, default=None)
    parser.add_argument("--evidence", type=Path, default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        rect, frames = load_session(args.session)
        candidates = load_candidates(args.candidates)
        measurements = measure(rect, frames, candidates)
    except Exception as exc:
        print(f"BACKFILL-REJECTED: {exc}", file=sys.stderr)
        return 2

    accepted = [m for m in measurements if m.accepted]
    if args.json:
        print(json.dumps([m.as_dict() for m in measurements], ensure_ascii=False))
        return 0
    for m in measurements:
        tag = "PASS" if m.accepted else "REJECTED"
        detail = m.reason or f"{m.hits}/{m.frames} hits, dev {m.deviation_px}px"
        print(f"{tag} {m.anchor_id}: {detail}")
    if not args.apply:
        print(f"BACKFILL: accepted={len(accepted)} rejected={len(measurements)-len(accepted)} apply=False")
        print("DRY-RUN: 未写盘")
        return 0 if accepted else 1
    if not accepted:
        print("BACKFILL-REJECTED: 没有任何锚点达标，未写盘", file=sys.stderr)
        return 1
    registry = AnchorRegistry()
    if args.anchors and args.anchors.is_file():
        registry.from_dict(json.loads(args.anchors.read_text(encoding="utf-8")))
    evidence = args.evidence or (args.session / "evidence" / "anchors.json")
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps({"schema_version": 1, "anchors": [m.as_dict() for m in measurements]}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    applied = []
    for m in measurements:
        if m.accepted and m.roi is not None:
            registry.set_prep(m.anchor_id, m.roi)
            registry.mark_verified(m.anchor_id, evidence=str(evidence), stage=STAGE5)
            applied.append(m.anchor_id)
    if args.anchors:
        args.anchors.parent.mkdir(parents=True, exist_ok=True)
        args.anchors.write_text(json.dumps(registry.to_dict(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"APPLIED: {','.join(applied)} evidence={evidence}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

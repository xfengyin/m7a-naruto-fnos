"""二维码矩形纯判定（阶段 1 从 start_cloud.py 抽取；纯模块：无时钟、无 driver、无文件）。

- parse_rect：原 StartCloudController._qr_rect 逐字搬入（'pending' → None；非法 → ValueError；否则原值返回）
- rect_center：原 _launch_point 的 (x + w // 2, y + h // 2)
- offset_into_frame：原 _qr_clip_attempt 的越界判定 + 帧内偏移（越界返回 None）
- valid_rect_list：原 _evaluate_rect 的 rect 形态判定
"""
from __future__ import annotations

from typing import Any


def parse_rect(value: Any) -> list[float | int] | None:
    if value == 'pending':
        return None
    if (not isinstance(value, list) or len(value) != 4 or
            not all(type(n) in (float, int) and 0 <= n < 65536 for n in value)
            or not 80 <= value[2] <= 320 or abs(value[2] - value[3]) > 1):
        raise ValueError
    return value


def rect_center(rect: list[int]) -> tuple[int, int]:
    x, y, w, h = rect
    return (x + w // 2, y + h // 2)


def offset_into_frame(rect: list[int], dx: int, dy: int, fw: int, fh: int) -> tuple[int, int, int, int] | None:
    x, y, w, h = rect
    if not (0 <= x <= fw - w and 0 <= y <= fh - h):
        return None
    return (x + dx, y + dy, w, h)


def valid_rect_list(value: object) -> list[int] | None:
    if (isinstance(value, list) and len(value) == 4 and all(type(v) is int for v in value)
            and min(value[2:]) > 0):
        return value
    return None

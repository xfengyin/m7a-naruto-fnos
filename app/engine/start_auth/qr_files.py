"""二维码文件归属（private/0700）：有效标记与旧码作废。

由 app/engine/start_cloud.py 的模块级函数逐字搬入（阶段 2a PR-2a-1）。
start_cloud.py 仍 re-export 这三个名字，既有 `from engine.start_cloud import ...` 不变。
"""
from __future__ import annotations

from pathlib import Path

from engine.start_auth import session_state

QR_VALID_SUFFIX = ".valid"


def qr_valid_marker(qr_file: Path) -> Path:
    """与码图同目录的有效标记（private/0700）；面板仅凭它确认当前码可用于扫码。"""
    return session_state.qr_valid_marker(qr_file, QR_VALID_SUFFIX)


def invalidate_qr_file(qr_file: Path) -> bool:
    """旧码立即失效：先删有效标记，再删图片；返回是否确认失效。"""
    marker = qr_valid_marker(qr_file)
    ok = True
    try:
        marker.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
        try:
            marker.write_bytes(b"")
        except OSError:
            pass
    try:
        Path(qr_file).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
    try:
        if marker.exists() or marker.is_symlink() or Path(qr_file).exists() or Path(qr_file).is_symlink():
            ok = False
    except OSError:
        ok = False
    return ok

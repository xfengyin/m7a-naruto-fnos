"""面板扫码图状态判定（阶段 3a 从 panel.py 逐字搬出）。

`QR_FILE` / `QR_VALID` 留在 panel.py（`invalidate_qr` 也用），经 `host.` 晚绑定读取；
测试 patch `panel.QR_FILE` 后本函数立即读到新值。模块级零 I/O。
"""
from __future__ import annotations

import json
import stat

from panel_kit import host


def qr_display_path():
    """仅当码图与有效标记一致、文件正常时才允许面板提供扫码。

    失效/异常/状态不明一律按不存在处理：非普通文件（含符号链接）、标记缺失或
    内容不可解析、尺寸或 mtime 不一致、PNG 头不合法都拒绝。
    """
    try:
        info = host.QR_FILE.lstat()
        if not stat.S_ISREG(info.st_mode) or not 8 < info.st_size <= 4 * 1024 * 1024:
            return None
        mark = host.QR_VALID.lstat()
        if not stat.S_ISREG(mark.st_mode) or not 0 < mark.st_size <= 256:
            return None
        meta = json.loads(host.QR_VALID.read_text(encoding="utf-8"))
        if (not isinstance(meta, dict) or type(meta.get("size")) is not int
                or type(meta.get("mtime_ns")) is not int
                or meta["size"] != info.st_size or meta["mtime_ns"] != info.st_mtime_ns):
            return None
        with open(host.QR_FILE, "rb") as handle:
            if handle.read(8) != b"\x89PNG\r\n\x1a\n":
                return None
        return host.QR_FILE
    except (OSError, ValueError, TypeError):
        return None

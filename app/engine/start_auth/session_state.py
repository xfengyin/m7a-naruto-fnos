"""会话快照纯函数与 cookie 持久化（阶段 1 从 start_cloud.py 抽取；纯模块 + 文件副作用）。

- 纯计算：marker_payload / session_status / build_session_snapshot
- 路径计算：qr_valid_marker
- 副作用：save_cookies / load_cookies（权限位 0700/0600、异常吞法逐字保留）

写入 start_session_state.json 的磁盘动作（mkdir / tmp.write_text / chmod / os.replace）
按清单 #6 留在 start_cloud.py 的 _record_session_state 内；本模块不碰该文件。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SESSION_STATUS_MAPPING: dict[Any, str] = {
    True: 'logged_in',
    False: 'signed_out',
    'authorizing': 'authorizing',
    'security_check': 'blocked',
    'login_unconfirmed': 'checking',
    'blocked_by_overlay': 'blocked',
}


def qr_valid_marker(qr_file: Path, suffix: str = ".valid") -> Path:
    """与码图同目录的有效标记（private/0700）；面板仅凭它确认当前码可用于扫码。"""
    qr = Path(qr_file)
    return qr.with_name(qr.name + suffix)


def marker_payload(size: int, mtime_ns: int) -> str:
    """有效标记文件内容（键序 size, mtime_ns；json.dumps 默认 separators）。"""
    return json.dumps({'size': size, 'mtime_ns': mtime_ns})


def session_status(state: object, login_block: str | None) -> str:
    """会话状态枚举（mapping 六值；未知态按 login_block 落 'blocked' 或 'unknown'）。"""
    key = state if isinstance(state, (str, bool)) else None
    return SESSION_STATUS_MAPPING.get(key, 'blocked' if login_block else 'unknown')


def build_session_snapshot(status: str, login_block: str | None, reused: object,
                           checked_at: str) -> dict[str, Any]:
    """会话快照四键（status, reused, reason, checked_at）。"""
    return {
        'status': status,
        # 只有本轮真实探测到「进闸即已登录」才为真；未登录/阻断一律 False。
        'reused': bool(reused) and status == 'logged_in',
        'reason': login_block,
        'checked_at': checked_at,
    }


def save_cookies(driver: Any, profile_dir: Path) -> bool:
    """把浏览器 cookie 落盘到 profile_dir/start-cookies.json（0700 目录 / 0600 文件）。"""
    if not driver:
        return False
    try:
        raw = json.dumps(driver.get_cookies(), ensure_ascii=False)
        profile_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(profile_dir, 0o700)
        (profile_dir / "start-cookies.json").write_text(raw, encoding="utf-8")
        os.chmod(profile_dir / "start-cookies.json", 0o600)
        return True
    except Exception:  # noqa: BLE001
        return False


def load_cookies(driver: Any, profile_dir: Path) -> bool:
    """把 profile_dir/start-cookies.json 的 cookie 逐个塞回浏览器（无效项跳过）。"""
    if not driver:
        return False
    path = profile_dir / "start-cookies.json"
    if not path.is_file():
        return False
    try:
        for cookie in json.loads(path.read_text(encoding="utf-8")):
            try:
                driver.add_cookie(cookie)
            except Exception:  # noqa: BLE001 - 无效 cookie 跳过
                pass
        return True
    except Exception:  # noqa: BLE001
        return False

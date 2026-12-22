"""第二道游戏内登录门的纯状态/证据辅助；无证据时 fail-closed。"""

from __future__ import annotations

import json
from pathlib import Path

PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")
PLATFORM_LABELS = {
    "ios_wechat": ("ios", "微信"),
    "android_wechat": ("安卓", "微信"),
    "ios_qq": ("ios", "qq"),
    "android_qq": ("安卓", "qq"),
}
SECURITY_WORDS = ("安全验证", "人机", "滑块", "验证码", "实名", "人脸识别", "异常登录")
MAIN_FEATURES = ("邮箱", "宝箱", "签到")


class GameLoginBlocked(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def load_evidence(data_dir: Path) -> dict | None:
    path = Path(data_dir) / "game_login_evidence.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("verified") is not True:
        return None
    if not isinstance(data.get("platform_options"), dict) or not isinstance(data.get("agreement"), dict):
        return None
    if not set(PLATFORMS).issubset(set(data["platform_options"])):
        return None
    return data


def evidence_status(data_dir: Path) -> tuple[bool, str]:
    if load_evidence(data_dir) is None:
        return False, "game_login_evidence_unavailable"
    return True, "evidence_ready"


def classify_screen(texts: list[str]) -> str:
    """只用固定关键词/特征计数分类，不保存或输出 OCR 原文。"""
    joined = " ".join(str(t) for t in texts).lower()
    if any(word.lower() in joined for word in SECURITY_WORDS):
        return "security_check"
    if sum(1 for word in MAIN_FEATURES if word in joined) >= 2:
        return "main_screen"
    if "协议" in joined and sum(1 for word in ("微信", "qq") if word in joined) >= 2:
        return "game_login_screen"
    return "unknown"


class StableScreenTracker:
    """连续稳定帧判定：单帧不推进，状态变化/安全验证立即重置。"""

    def __init__(self, *, required_frames: int = 3, min_seconds: float = 1.5) -> None:
        self.required_frames = required_frames
        self.min_seconds = min_seconds
        self.target = ""
        self.count = 0
        self.first_at: float | None = None

    def feed(self, state: str, now: float) -> bool:
        if state not in ("main_screen", "game_login_screen"):
            self.reset()
            return False
        if state != self.target:
            self.target = state
            self.count = 0
            self.first_at = None
        if self.first_at is None:
            self.first_at = now
        self.count += 1
        return self.count >= self.required_frames and (now - self.first_at) >= self.min_seconds

    def reset(self) -> None:
        self.target = ""
        self.count = 0
        self.first_at = None

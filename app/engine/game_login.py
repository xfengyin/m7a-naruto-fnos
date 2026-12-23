"""第二道游戏内登录门的纯状态/证据辅助；无证据时 fail-closed。"""

from __future__ import annotations

import json
import time
from pathlib import Path

PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")
EVIDENCE_VERSION = "game-login-evidence-v1"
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
    return _validate_evidence(data)


def _valid_rel(value) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(type(v) in (int, float) and 0.0 <= float(v) <= 1.0 for v in value))


def _validate_evidence(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    if data.get("verified") is not True or data.get("version") != EVIDENCE_VERSION:
        return None
    options = data.get("platform_options")
    agreement = data.get("agreement")
    if not isinstance(options, dict) or not isinstance(agreement, dict):
        return None
    if not set(PLATFORMS).issubset(set(options)):
        return None
    for platform in PLATFORMS:
        item = options.get(platform)
        if not isinstance(item, dict) or not _valid_rel(item.get("click_rel")):
            return None
        if not isinstance(item.get("selected_check"), str) or not item["selected_check"].strip():
            return None
    if not _valid_rel(agreement.get("click_rel")):
        return None
    if not isinstance(agreement.get("checked_check"), str) or not agreement["checked_check"].strip():
        return None
    if not isinstance(data.get("qr"), dict) or not str(data["qr"].get("visible_check") or "").strip():
        return None
    main = data.get("main_screen")
    if not isinstance(main, dict):
        return None
    features = main.get("features")
    if not isinstance(features, list) or len(features) < 2:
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


class GameLoginRuntime:
    """在已校验证据与驱动观测上执行第二道门；任何不确定立即停手。

    driver.observe() 返回固定字段：screen（game_login_screen/main_screen/unknown/
    security_check）、platform_selected、agreement_checked、qr_visible。真实视觉
    适配器由独立取证校准后注入；本类不读取/输出 OCR 原文或二维码。
    """

    def __init__(self, evidence: dict, driver, *, platform: str, authorized: bool,
                 clock=time.monotonic, sleep=time.sleep, scan_timeout: float = 1800.0,
                 poll_interval: float = 0.5, max_steps: int = 2000) -> None:
        self.evidence = evidence
        self.driver = driver
        self.platform = platform
        self.authorized = authorized is True
        self.clock = clock
        self.sleep = sleep
        self.scan_timeout = scan_timeout
        self.poll_interval = poll_interval
        self.max_steps = max_steps
        self.clicks: list[str] = []
        self.main = StableScreenTracker(required_frames=3, min_seconds=1.5)

    def _failed(self, reason: str) -> dict:
        return {"ok": False, "stage": "game_login", "reason": reason, "clicks": list(self.clicks)}

    def _observe(self) -> dict | None:
        try:
            obs = self.driver.observe()
        except Exception:
            return None
        return obs if isinstance(obs, dict) else None

    def _screen(self, obs: dict) -> str:
        screen = obs.get("screen")
        return screen if screen in ("game_login_screen", "main_screen", "security_check") else "unknown"

    def run(self) -> dict:
        if not self.authorized:
            return self._failed("game_login_not_authorized")
        if self.platform not in PLATFORMS or self.platform not in self.evidence["platform_options"]:
            return self._failed("game_login_platform_unverified")
        target = self.evidence["platform_options"][self.platform]
        agreement = self.evidence["agreement"]
        login_seen = 0
        platform_clicked = False
        agreement_clicked = False
        qr_seen_at = None
        deadline = self.clock() + self.scan_timeout
        for _ in range(self.max_steps):
            now = self.clock()
            if now > deadline:
                return self._failed("game_login_scan_timeout")
            obs = self._observe()
            if obs is None:
                return self._failed("game_login_probe_failed")
            screen = self._screen(obs)
            if screen == "security_check":
                return self._failed("security_check")
            if screen == "main_screen":
                if self.main.feed("main_screen", now):
                    return {"ok": True, "stage": "task_ready",
                            "reason": "game_main_screen_stable", "clicks": list(self.clicks)}
                self.sleep(self.poll_interval)
                continue
            self.main.reset()
            if screen != "game_login_screen":
                self.sleep(self.poll_interval)
                continue
            login_seen += 1
            if login_seen < 2:
                self.sleep(self.poll_interval)
                continue
            if obs.get("platform_selected") != self.platform:
                if platform_clicked:
                    return self._failed("platform_selection_unconfirmed")
                platform_clicked = True
                self.driver.click_rel(*target["click_rel"])
                self.clicks.append("platform:" + self.platform)
                self.sleep(self.poll_interval)
                continue
            if obs.get("agreement_checked") is not True:
                if agreement_clicked:
                    return self._failed("agreement_unchecked")
                agreement_clicked = True
                self.driver.click_rel(*agreement["click_rel"])
                self.clicks.append("agreement")
                self.sleep(self.poll_interval)
                continue
            if obs.get("qr_visible") is not True:
                if qr_seen_at is None:
                    qr_seen_at = now
                self.sleep(self.poll_interval)
                continue
            # 二维码只在实时画面等待，不读取/保存/解码；继续等用户扫码后的主界面
            self.sleep(self.poll_interval)
        return self._failed("game_login_state_unknown")

"""第二道游戏内登录门的纯状态/证据辅助；无证据时 fail-closed。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

PLATFORMS = ("ios_wechat", "android_wechat", "ios_qq", "android_qq")
EVIDENCE_VERSION = "game-login-evidence-v1"
PROBE_PREFIX = "game_login_probe_"
PROBE_DIR_NAME = "private"
SCREEN_STATES = ("platform_select", "qr_wait", "main_screen", "game_login_screen",
                 "security_check", "unknown")
LOGIN_SCREENS = ("platform_select", "game_login_screen")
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
        if not _valid_rel(item.get("selected_check_rel")):
            return None
    if not _valid_rel(agreement.get("click_rel")):
        return None
    if not isinstance(agreement.get("checked_check"), str) or not agreement["checked_check"].strip():
        return None
    if not _valid_rel(agreement.get("checked_check_rel")):
        return None
    if not isinstance(data.get("qr"), dict) or not str(data["qr"].get("visible_check") or "").strip():
        return None
    if not _valid_rel(data["qr"].get("visible_check_rel")):
        return None
    main = data.get("main_screen")
    if not isinstance(main, dict):
        return None
    features = main.get("features")
    if not isinstance(features, list) or len(features) < 2:
        return None
    checks = data.get("pixel_checks")
    if not isinstance(checks, dict) or not checks:
        return None
    # 运行时按 "%.4f,%.4f" 精确查表；证据必须覆盖每个实际采样点，否则会静默恒为 None。
    required = [options[name]["selected_check_rel"] for name in PLATFORMS]
    required.append(agreement["checked_check_rel"])
    required.append(data["qr"]["visible_check_rel"])
    for rel in required:
        if not isinstance(checks.get(_check_key(rel)), dict):
            return None
    if not str(data.get("source") or "").strip() or not str(data.get("sha256") or "").strip():
        return None
    return data


def _check_key(rel) -> str:
    return "%.4f,%.4f" % (float(rel[0]), float(rel[1]))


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

    driver.observe() 返回固定字段：screen（platform_select/qr_wait/main_screen/
    game_login_screen/unknown/security_check）、platform_selected、agreement_checked、
    qr_visible。真实视觉适配器由独立取证校准后注入；本类不读取/输出 OCR 原文或二维码。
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
        if screen in SCREEN_STATES:
            return screen
        return "unknown"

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
            if screen not in LOGIN_SCREENS:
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


class GameLoginDriver:
    """生产驱动适配器：CDP 截图 + OCR/区域判定 + CDP 真实点击。

    传输层（transport）与识别层（ocr）都可注入，便于 CI 用假帧/假 CDP 验证；
    生产使用 CdpTransport + RapidOcrDetector。只输出固定枚举，不落盘、不解码二维码。
    """

    def __init__(self, evidence: dict, *, transport, ocr, clock=time.monotonic) -> None:
        self.evidence = evidence
        self.transport = transport
        self.ocr = ocr
        self.clock = clock
        # 供零点击取证复用：observe() 只截一帧，调用方直接取这一帧，不再二次取帧。
        self.last_frame = None
        self.last_rect = None

    # ---- 观测 ----
    def observe(self) -> dict:
        frame = self.transport.screenshot()
        self.last_frame = frame
        self.last_rect = None
        if not frame:
            return {"screen": "unknown"}
        rect = self.transport.video_rect()
        if not rect or rect[2] <= 0 or rect[3] <= 0:
            return {"screen": "unknown"}
        self.last_rect = rect
        x, y, w, h = rect
        try:
            items = self.ocr.ocr_items((x, y, w, h))
        except Exception:
            return {"screen": "unknown"}
        texts = [str(text) for text, _box in items]
        joined = " ".join(texts).lower()
        if any(word.lower() in joined for word in SECURITY_WORDS):
            return {"screen": "security_check"}
        main_hits = sum(1 for word in MAIN_FEATURES if word in joined)
        if main_hits >= 2:
            return {"screen": "main_screen", "qr_visible": False}
        # 单帧采样：本轮所有像素判定都复用这一帧与同一矩形，避免拼出跨帧矛盾状态。
        sampler = self._sampler(frame, rect)
        platform_selected = self._selected_platform(sampler)
        agreement_checked = self._agreement_checked(sampler)
        qr_visible = self._qr_visible(sampler)
        if qr_visible:
            return {"screen": "qr_wait", "platform_selected": platform_selected,
                    "agreement_checked": agreement_checked, "qr_visible": True}
        if platform_selected is not None:
            return {"screen": "platform_select", "platform_selected": platform_selected,
                    "agreement_checked": agreement_checked, "qr_visible": False}
        if sum(1 for word in ("微信", "qq") if word in joined) >= 2:
            return {"screen": "platform_select", "platform_selected": None,
                    "agreement_checked": agreement_checked, "qr_visible": False}
        return {"screen": "unknown"}

    def _sampler(self, frame, rect):
        """返回「同一帧」采样函数：传输层支持单帧判定时优先用它，否则回退单点接口。"""
        probe = getattr(self.transport, "hit_check_frame", None)
        if callable(probe):
            return lambda x_rel, y_rel: probe(self.evidence, x_rel, y_rel, frame, rect)

        def fallback(x_rel: float, y_rel: float):
            try:
                return self.transport.hit_check(self.evidence, x_rel, y_rel)
            except Exception:
                return None

        return fallback

    def _selected_platform(self, sampler) -> str | None:
        # 半自动登录模式没有 verified 证据（evidence=None），此时一律不判定选中态。
        options = (self.evidence or {}).get("platform_options") or {}
        selected = []
        for name, item in options.items():
            rel = item.get("selected_check_rel")
            if not rel:
                continue
            if sampler(*rel) is True:
                selected.append(name)
        return selected[0] if len(selected) == 1 else None

    def _agreement_checked(self, sampler) -> bool:
        agreement = (self.evidence or {}).get("agreement") or {}
        rel = agreement.get("checked_check_rel")
        return bool(rel) and sampler(*rel) is True

    def _qr_visible(self, sampler) -> bool:
        qr = (self.evidence or {}).get("qr") or {}
        rel = qr.get("visible_check_rel")
        return bool(rel) and sampler(*rel) is True

    # ---- 动作 ----
    def click_rel(self, x_rel: float, y_rel: float) -> bool:
        rect = self.transport.video_rect()
        if not rect:
            return False
        x, y, w, h = rect
        px = int(x + x_rel * w)
        py = int(y + y_rel * h)
        return bool(self.transport.click(px, py))


class ManualLoginRuntime:
    """半自动登录：平台选择/协议勾选/扫码全部由用户本人在实时画面上完成。

    程序零点击（clicks 恒为空），只做多特征 OCR 主界面判定 + 连续稳定帧；
    未达标（登录页/二维码页/加载过渡/遮挡/未知画面/安全验证）一律不确认、不推进。
    """

    def __init__(self, driver, *, data_dir=None, clock=time.monotonic, sleep=time.sleep,
                 scan_timeout: float = 1800.0, poll_interval: float = 0.5,
                 max_steps: int = 2000) -> None:
        self.driver = driver
        self.data_dir = data_dir
        self.clock = clock
        self.sleep = sleep
        self.scan_timeout = scan_timeout
        self.poll_interval = poll_interval
        self.max_steps = max_steps
        self.main = StableScreenTracker(required_frames=3, min_seconds=1.5)
        self.probe_path = None
        self._probe_saved = False

    def _save_login_frame(self) -> None:
        """顺带取证：本模式内只存一次登录页帧；失败不影响登录判定，不重试。"""
        if self._probe_saved or not self.data_dir:
            return
        frame = getattr(self.driver, "last_frame", None)
        if not frame:
            return
        try:
            self.probe_path = str(save_probe_frame(Path(self.data_dir), frame))
            self._probe_saved = True
        except OSError:
            self.probe_path = None

    def _observe(self) -> dict | None:
        try:
            obs = self.driver.observe()
        except Exception:
            return None
        return obs if isinstance(obs, dict) else None

    def run(self) -> dict:
        deadline = self.clock() + self.scan_timeout
        for _ in range(self.max_steps):
            now = self.clock()
            obs = self._observe()
            if obs is None:
                return {"ok": False, "reason": "game_login_probe_failed", "clicks": [],
                        "probe_path": self.probe_path}
            screen = obs.get("screen")
            if screen == "security_check":
                self.main.reset()
                return {"ok": False, "reason": "security_check", "clicks": [],
                        "probe_path": self.probe_path}
            if screen in ("platform_select", "game_login_screen"):
                # 顺带取证：只在这一屏存一次；二维码可见（qr_wait）时绝不落盘。
                self._save_login_frame()
            if screen == "main_screen":
                if self.main.feed("main_screen", now):
                    return {"ok": True, "stage": "task_ready",
                            "reason": "game_main_screen_stable", "clicks": [],
                            "probe_path": self.probe_path}
            else:
                self.main.reset()
            if now > deadline:
                return {"ok": False, "reason": "game_login_scan_timeout", "clicks": [],
                        "probe_path": self.probe_path}
            self.sleep(self.poll_interval)
        return {"ok": False, "reason": "game_login_state_unknown", "clicks": [],
                "probe_path": self.probe_path}


def save_probe_frame(data_dir: Path, frame: bytes, *, stamp: str | None = None) -> Path:
    """零点击取证的唯一落盘点：DATA/private/ 下 0600 单帧 PNG，不进证据目录。"""
    directory = Path(data_dir) / PROBE_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    name = PROBE_PREFIX + (stamp or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())) + ".png"
    target = directory / name
    tmp = target.with_name(target.name + ".tmp")
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "wb") as stream:
        stream.write(frame)
    os.replace(tmp, target)
    os.chmod(target, 0o600)
    return target


def probe_game_login(data_dir: Path, driver, *, clock=time.monotonic) -> dict:
    """零点击取证：只截一帧并落 private/；安全词命中或未知画面不保存、不重试。"""
    obs = driver.observe() if driver is not None else None
    if not isinstance(obs, dict):
        return {"ok": False, "reason": "game_login_probe_failed", "clicks": 0, "saved": False}
    screen = obs.get("screen")
    if screen == "security_check":
        return {"ok": False, "reason": "security_check", "clicks": 0, "saved": False}
    if screen == "qr_wait":
        # 实时画面里可能已出现游戏登录二维码：绝不落盘（红线），也不重试。
        return {"ok": False, "reason": "game_login_qr_visible", "clicks": 0, "saved": False}
    if screen not in ("platform_select", "game_login_screen"):
        return {"ok": False, "reason": "game_login_screen_unknown", "clicks": 0, "saved": False}
    frame = getattr(driver, "last_frame", None)
    if not frame:
        return {"ok": False, "reason": "game_login_probe_failed", "clicks": 0, "saved": False}
    target = save_probe_frame(data_dir, frame)
    return {"ok": True, "reason": "probe_frame_saved", "clicks": 0, "saved": True,
            "screen": screen, "path": str(target)}

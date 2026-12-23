"""0.1.20 游戏登录生产适配器：假 CDP/假 OCR 单测，不连真机、不真点。"""

from __future__ import annotations

import copy
import json

from engine.game_login import (
    EVIDENCE_VERSION,
    PLATFORMS,
    GameLoginDriver,
    GameLoginRuntime,
    load_evidence,
)
from engine.game_login_cdp import _rel_to_pixel


def _evidence() -> dict:
    return {
        "verified": True,
        "version": EVIDENCE_VERSION,
        "source": "qa-controlled-capture",
        "sha256": "0" * 64,
        "platform_options": {
            name: {"click_rel": [0.1 * (i + 1), 0.75],
                   "selected_check": "selected-" + name,
                   "selected_check_rel": [0.1 * (i + 1), 0.70]}
            for i, name in enumerate(PLATFORMS)
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked",
                      "checked_check_rel": [0.16, 0.86]},
        "qr": {"visible_check": "qr-visible", "visible_check_rel": [0.5, 0.4]},
        "main_screen": {"features": ["邮箱", "宝箱", "签到"]},
        # 必须覆盖运行时全部采样点：四平台 selected_check_rel、协议 checked_check_rel、二维码。
        "pixel_checks": {
            "0.1000,0.7000": {"rgb": [255, 255, 255], "tolerance": 10},
            "0.2000,0.7000": {"rgb": [255, 255, 255], "tolerance": 10},
            "0.3000,0.7000": {"rgb": [255, 255, 255], "tolerance": 10},
            "0.4000,0.7000": {"rgb": [255, 255, 255], "tolerance": 10},
            "0.1600,0.8600": {"rgb": [0, 0, 0], "tolerance": 10},
            "0.5000,0.4000": {"rgb": [255, 255, 255], "tolerance": 10},
        },
    }


class _Transport:
    def __init__(self) -> None:
        self.state = {"selected": None, "checked": False, "qr": False}
        self.clicks: list[tuple[int, int]] = []
        self.frame = b"frame"
        self.rect = [0, 0, 1280, 577]
        self.shots = 0

    def screenshot(self):
        self.shots += 1
        return self.frame

    def video_rect(self):
        return self.rect

    def click(self, x, y):
        self.clicks.append((x, y))
        if (x, y) == self._px(0.1, 0.75):
            self.state["selected"] = PLATFORMS[0]
        elif (x, y) == self._px(0.16, 0.86):
            self.state["checked"] = True
            self.state["qr"] = True
        return True

    def _px(self, x_rel, y_rel):
        return (int(x_rel * self.rect[2]), int(y_rel * self.rect[3]))

    def hit_check(self, evidence, x_rel, y_rel):
        if (round(x_rel, 2), round(y_rel, 2)) == (0.70, 0.75) or \
                (round(x_rel, 4), round(y_rel, 4)) == (0.1000, 0.7000):
            return self.state["selected"] == PLATFORMS[0]
        if (round(x_rel, 2), round(y_rel, 2)) == (0.16, 0.86):
            return self.state["checked"]
        if (round(x_rel, 2), round(y_rel, 2)) == (0.50, 0.40):
            return self.state["qr"]
        return None

    def hit_check_frame(self, evidence, x_rel, y_rel, frame, rect):
        """单帧接口：假实现只判定状态，不做真实像素解码。"""
        return self.hit_check(evidence, x_rel, y_rel)


class _Ocr:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts

    def ocr_items(self, rect):
        return [(t, (0, 0, 1, 1)) for t in self.texts]


def test_driver_observe_requires_frame_and_rect() -> None:
    transport = _Transport()
    driver = GameLoginDriver(_evidence(), transport=transport, ocr=_Ocr([]))
    transport.frame = b""
    assert driver.observe() == {"screen": "unknown"}
    transport.frame = b"frame"
    transport.rect = None
    assert driver.observe() == {"screen": "unknown"}


def test_driver_observe_security_and_main_screen() -> None:
    transport = _Transport()
    assert GameLoginDriver(_evidence(), transport=transport,
                           ocr=_Ocr(["请完成安全验证"])).observe()["screen"] == "security_check"
    obs = GameLoginDriver(_evidence(), transport=transport,
                          ocr=_Ocr(["邮箱", "宝箱", "签到"])).observe()
    assert obs["screen"] == "main_screen"
    assert GameLoginDriver(_evidence(), transport=transport,
                           ocr=_Ocr(["邮箱"])).observe()["screen"] == "unknown"


def test_driver_click_rel_maps_into_video_rect() -> None:
    transport = _Transport()
    driver = GameLoginDriver(_evidence(), transport=transport, ocr=_Ocr([]))
    assert driver.click_rel(0.5, 0.5) is True
    assert transport.clicks == [(640, 288)]
    transport.rect = None
    assert driver.click_rel(0.5, 0.5) is False


def test_driver_end_to_end_select_agreement_qr() -> None:
    transport = _Transport()
    texts = ["iOS 微信", "安卓 微信", "iOS QQ", "安卓 QQ"]
    driver = GameLoginDriver(_evidence(), transport=transport, ocr=_Ocr(texts))
    obs = driver.observe()
    assert obs["screen"] == "platform_select" and obs["platform_selected"] is None
    assert driver.click_rel(0.1, 0.75) is True
    assert driver.observe()["platform_selected"] == PLATFORMS[0]
    assert driver.click_rel(0.16, 0.86) is True
    obs = driver.observe()
    assert obs["agreement_checked"] is True and obs["qr_visible"] is True
    assert obs["screen"] == "qr_wait"
    # 单帧采样：一轮 observe 只截一帧，三个判定共用同一帧，不会拼出跨帧矛盾状态。
    transport.shots = 0
    driver.observe()
    assert transport.shots == 1


def test_rel_to_pixel_uses_rect_origin_not_image_size() -> None:
    """视频区带偏移且不等于截图尺寸时，采样点必须落在矩形内（旧公式会读到矩形外）。"""
    rect = [700, 400, 320, 160]
    image_w, image_h = 1280, 577
    px, py = _rel_to_pixel(rect, 0.5, 0.5)
    assert (px, py) == (860, 480)
    x0, y0, w, h = rect
    # 旧实现按相对坐标乘截图尺寸取样，这个点落在视频矩形之外。
    old_px, old_py = int(0.5 * image_w), int(0.5 * image_h)
    assert (old_px, old_py) == (640, 288)
    assert not (x0 <= old_px <= x0 + w and y0 <= old_py <= y0 + h)
    # 采样映射必须与真实点击映射完全一致：点到的像素就是采样的像素。
    transport = _Transport()
    transport.rect = rect
    driver = GameLoginDriver(_evidence(), transport=transport, ocr=_Ocr([]))
    assert driver.click_rel(0.5, 0.5) is True
    assert transport.clicks[-1] == (px, py)


def test_runtime_with_real_driver_path(tmp_path) -> None:
    transport = _Transport()
    evidence = _evidence()
    (tmp_path / "game_login_evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    loaded = load_evidence(tmp_path)
    assert loaded is not None

    class Clock:
        now = 0.0

        def __call__(self):
            return self.now

        def sleep(self, s):
            self.now += s

    clock = Clock()
    texts = ["iOS 微信", "安卓 QQ", "协议"]
    driver = GameLoginDriver(loaded, transport=transport, ocr=_Ocr(texts))
    result = GameLoginRuntime(loaded, driver, platform=PLATFORMS[0], authorized=True,
                              clock=clock, sleep=clock.sleep, max_steps=40).run()
    assert result["ok"] is False
    assert len(transport.clicks) <= 2


def test_evidence_requires_pixel_checks_source_and_sha(tmp_path) -> None:
    for drop in ("pixel_checks", "source", "sha256"):
        bad = copy.deepcopy(_evidence())
        bad.pop(drop)
        (tmp_path / "game_login_evidence.json").write_text(json.dumps(bad), encoding="utf-8")
        assert load_evidence(tmp_path) is None, drop
    bad = copy.deepcopy(_evidence())
    bad["platform_options"][PLATFORMS[0]].pop("selected_check_rel")
    (tmp_path / "game_login_evidence.json").write_text(json.dumps(bad), encoding="utf-8")
    assert load_evidence(tmp_path) is None

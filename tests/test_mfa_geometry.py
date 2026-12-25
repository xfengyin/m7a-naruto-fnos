from __future__ import annotations

import pytest

from engine.mfa.geometry import FrameGeometry, GeometryError


def test_1280x633_full_frame_is_rejected_without_crop() -> None:
    """1280x633 ≈ 2.02:1，不能直接拉伸成 MFA 的 16:9。"""
    with pytest.raises(GeometryError):
        FrameGeometry.from_mapping((1280, 633), (0, 0, 1280, 633))


def test_contain_mapping_from_1280x633_video_element() -> None:
    geo = FrameGeometry.from_video_element(
        (1280, 633), (0, 0, 1280, 633), (1920, 1080), fit="contain")
    assert geo.crop_box() == (78, 0, 1125, 633)
    assert (geo.target_width, geo.target_height) == (1280, 720)
    assert geo.map_target_to_source(0, 0) == (78, 0)
    assert geo.map_target_to_source(640, 360) == (641, 317)
    assert geo.map_target_to_source(1279, 719) == (1202, 632)


def test_video_same_aspect_as_container_still_rejected_if_not_16_9() -> None:
    with pytest.raises(GeometryError):
        FrameGeometry.from_video_element(
            (1280, 633), (0, 0, 1280, 633), (1280, 633))


def test_explicit_full_1280x720_mapping_is_identity() -> None:
    geo = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    assert geo.map_target_to_source(0, 0) == (0, 0)
    assert geo.map_target_to_source(640, 360) == (640, 360)
    assert geo.map_target_to_source(1279, 719) == (1279, 719)
    assert geo.map_target_to_source(100, 100) == (100, 100)


@pytest.mark.parametrize("rect", [
    (-1, 0, 100, 100), (0, 0, 0, 100), (1200, 0, 100, 100),
    (0, 600, 100, 200), (0, 0, 1280, 700),
])
def test_invalid_content_rect_rejected(rect: tuple[int, int, int, int]) -> None:
    with pytest.raises(GeometryError):
        FrameGeometry.from_mapping((1280, 720), rect)


def test_out_of_bounds_target_click_rejected() -> None:
    geo = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    for point in ((-1, 0), (1280, 0), (0, 720), (640, 720)):
        with pytest.raises(GeometryError):
            geo.map_target_to_source(*point)


def test_geometry_dict_roundtrip_and_target_aspect_validation() -> None:
    geo = FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720))
    restored = FrameGeometry.from_dict(geo.to_dict())
    assert restored == geo
    with pytest.raises(GeometryError):
        FrameGeometry.from_mapping((1280, 720), (0, 0, 1280, 720), target_size=(1000, 720))


# ---- CDP 探针：contain 才放行，fill/cover/未知一律 mfa_geometry_unverified ----

from engine.mfa import live  # noqa: E402


class _ProbeTransport:
    def __init__(self, probe):
        self.probe = probe
        self.clicks = []

    def _call(self, method, params):
        return {"result": {"value": self.probe}}

    def screenshot(self):
        return b"png-bytes"

    def click(self, x, y):
        self.clicks.append((x, y))
        return True


def _probe(**overrides):
    base = {"videoWidth": 1920, "videoHeight": 1080,
            "rect": [0, 0, 1280, 577], "fit": "contain", "dpr": 1}
    base.update(overrides)
    return base


def test_probe_view_contain_1280x577_gives_1026x577_at_x127(monkeypatch) -> None:
    monkeypatch.setattr(live, "_png_size", lambda png: (1280, 577))
    geo, dpr = live.probe_view(_ProbeTransport(_probe()))
    assert geo.crop_box() == (127, 0, 1026, 577)
    assert (geo.target_width, geo.target_height) == (1280, 720)
    assert dpr == 1.0


def test_probe_view_fill_or_cover_or_unknown_blocks(monkeypatch) -> None:
    monkeypatch.setattr(live, "_png_size", lambda png: (1280, 577))
    for bad in (_probe(fit="fill"), _probe(fit="cover"), _probe(fit="none"),
                _probe(videoWidth=0), _probe(videoHeight=None), _probe(rect=None),
                _probe(dpr=0), {"nope": 1}):
        with pytest.raises(live.GeometryUnavailable):
            live.probe_view(_ProbeTransport(bad))


def test_probe_view_dpr_scales_element_rect(monkeypatch) -> None:
    monkeypatch.setattr(live, "_png_size", lambda png: (1280, 577))
    probe = _probe(rect=[0, 0, 640, 288.5], dpr=2)
    geo, dpr = live.probe_view(_ProbeTransport(probe))
    assert dpr == 2.0
    assert geo.crop_box() == (127, 0, 1026, 577)


def test_probe_view_missing_screenshot_blocks(monkeypatch) -> None:
    monkeypatch.setattr(live, "_png_size", lambda png: (1280, 577))
    transport = _ProbeTransport(_probe())
    transport.screenshot = lambda: None
    with pytest.raises(live.GeometryUnavailable):
        live.probe_view(transport)


def test_cdp_click_sink_maps_raw_pixels_by_dpr() -> None:
    transport = _ProbeTransport(_probe())
    sink = live.CdpClickSink(transport, dpr=2.0)
    assert sink.click(200, 100) is True
    assert transport.clicks == [(100, 50)]
    assert sink.points == [(200, 100)]


# ---- 几何兜底（显式文件）与冲突阻断 ----

def _write_geometry(tmp_path, **overrides):
    import json
    data = {"verified": True, "source_size": [1280, 577],
            "content_rect": [127, 0, 1026, 577], "dpr": 1}
    data.update(overrides)
    (tmp_path / "game_login_geometry.json").write_text(json.dumps(data), encoding="utf-8")


def test_resolve_geometry_uses_explicit_file_when_probe_unavailable(tmp_path) -> None:
    _write_geometry(tmp_path)
    bad = _ProbeTransport({"nope": 1})
    geo, dpr, fit = live.resolve_geometry(tmp_path, bad)
    assert fit == "explicit" and dpr == 1.0
    assert geo.crop_box() == (127, 0, 1026, 577)


def test_resolve_geometry_prefers_probe_and_blocks_conflict(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(live, "_png_size", lambda png: (1280, 577))
    geo, dpr, fit = live.resolve_geometry(tmp_path, _ProbeTransport(_probe()))
    assert fit == "contain" and geo.crop_box() == (127, 0, 1026, 577)
    _write_geometry(tmp_path, content_rect=[0, 0, 1026, 577])  # 与探针矛盾
    with pytest.raises(live.GeometryUnavailable):
        live.resolve_geometry(tmp_path, _ProbeTransport(_probe()))


def test_explicit_geometry_requires_verified_flag(tmp_path) -> None:
    _write_geometry(tmp_path, verified=False)
    with pytest.raises(live.GeometryUnavailable):
        live.resolve_geometry(tmp_path, _ProbeTransport({"nope": 1}))
    _write_geometry(tmp_path, content_rect=[0, 0, 1000, 577])  # 非 16:9
    with pytest.raises(live.GeometryUnavailable):
        live.resolve_geometry(tmp_path, _ProbeTransport({"nope": 1}))


# ---- SecurityProbe fail-closed ----

class _FakeOcr:
    def __init__(self, texts):
        self.texts = texts

    def __call__(self, image):
        return ([[None, t, 0.99] for t in self.texts], None)


def test_security_probe_init_failure_raises() -> None:
    def boom():
        raise RuntimeError("no model")

    probe = live.SecurityProbe(_ProbeTransport(_probe()), interval=0, ocr_factory=boom)
    with pytest.raises(live.SecurityProbeError) as exc:
        probe()
    assert exc.value.reason == "security_probe_init_failed"


def test_security_probe_screenshot_missing_raises() -> None:
    transport = _ProbeTransport(_probe())
    transport.screenshot = lambda: None
    probe = live.SecurityProbe(transport, interval=0, ocr_factory=lambda: _FakeOcr([]))
    with pytest.raises(live.SecurityProbeError) as exc:
        probe()
    assert exc.value.reason == "security_probe_failed"


def test_security_probe_detects_word_from_ocr_result() -> None:
    Image = pytest.importorskip("PIL.Image")
    import io
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (0, 0, 0)).save(buf, format="PNG")
    transport = _ProbeTransport(_probe())
    transport.screenshot = lambda: buf.getvalue()
    probe = live.SecurityProbe(transport, interval=0,
                               ocr_factory=lambda: _FakeOcr(["请完成安全验证"]))
    assert probe() is True
    probe2 = live.SecurityProbe(transport, interval=0, ocr_factory=lambda: _FakeOcr(["主界面"]))
    assert probe2() is False

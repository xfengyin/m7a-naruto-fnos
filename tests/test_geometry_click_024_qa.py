"""0.1.24 画面几何与点击反变换负控（纯离线，不碰真机）。

判据（MFA-2 设计 §5 / 架构师评审 6e645fd）：
- 1280×577 截图 + video 1920×1080 + contain → 内容区 1026×577 @ x=127；
- fill / cover / 未知 → mfa_geometry_unverified（不得拉伸）；
- 目标坐标越界 → GeometryError；点击反变换往返误差 ≤1px；
- CdpClickSink 按 dpr 反变换后发 CDP 点击。
"""

from __future__ import annotations

import io

import pytest

from engine.mfa.geometry import FrameGeometry, GeometryError


def _contain_geometry() -> FrameGeometry:
    return FrameGeometry.from_video_element(
        source_size=(1280, 577),
        element_rect=(0, 0, 1280, 577),
        video_size=(1920, 1080),
        fit="contain",
    )


def test_contain_1280x577_yields_1026x577_at_x127() -> None:
    geo = _contain_geometry()
    assert (geo.content_x, geo.content_y, geo.content_width, geo.content_height) == (
        127, 0, 1026, 577
    )
    assert (geo.target_width, geo.target_height) == (1280, 720)
    assert geo.crop_box() == (127, 0, 1026, 577)


@pytest.mark.parametrize("fit", ["fill", "cover", "none", "", "unknown"])
def test_non_contain_fit_is_rejected(fit: str) -> None:
    with pytest.raises(GeometryError):
        FrameGeometry.from_video_element(
            source_size=(1280, 577),
            element_rect=(0, 0, 1280, 577),
            video_size=(1920, 1080),
            fit=fit,
        )


def test_raw_577_frame_as_content_is_rejected_not_stretched() -> None:
    """把 1280×577 整帧当 16:9 内容（2.218:1）必须拒绝，不得拉伸。"""
    with pytest.raises(GeometryError) as exc:
        FrameGeometry.from_mapping((1280, 577), (0, 0, 1280, 577))
    assert "16:9" in str(exc.value)


def test_target_click_maps_into_content_and_roundtrips() -> None:
    geo = _contain_geometry()
    # 目标中心 (640,360) → 源截图中心 (640, ~288)
    sx, sy = geo.map_target_to_source(640, 360)
    assert 127 <= sx < 127 + 1026
    assert 0 <= sy < 577
    assert abs(sx - 640) <= 1
    # 反算回目标坐标：误差 ≤1px
    back_x = (sx - geo.content_x) * geo.target_width / geo.content_width
    back_y = (sy - geo.content_y) * geo.target_height / geo.content_height
    assert abs(back_x - 640) <= 1.0 and abs(back_y - 360) <= 1.0


def test_corners_map_inside_content_rect() -> None:
    geo = _contain_geometry()
    for tx, ty in ((0, 0), (1279, 0), (0, 719), (1279, 719), (640, 360)):
        sx, sy = geo.map_target_to_source(tx, ty)
        assert geo.content_x <= sx <= geo.content_x + geo.content_width - 1
        assert geo.content_y <= sy <= geo.content_y + geo.content_height - 1


@pytest.mark.parametrize("tx,ty", [(-1, 0), (0, -1), (1280, 0), (0, 720), (5000, 5000)])
def test_out_of_bounds_target_click_rejected(tx: int, ty: int) -> None:
    geo = _contain_geometry()
    with pytest.raises(GeometryError):
        geo.map_target_to_source(tx, ty)


def test_geometry_dict_roundtrip_preserves_values() -> None:
    geo = _contain_geometry()
    data = geo.to_dict()
    again = FrameGeometry.from_dict(data)
    assert again.crop_box() == geo.crop_box()
    assert again.to_dict() == data


def test_cdp_click_sink_applies_dpr_inverse() -> None:
    from engine.mfa.live import CdpClickSink

    class _Transport:
        def __init__(self) -> None:
            self.calls: list[tuple[int, int]] = []

        def click(self, x: int, y: int) -> bool:
            self.calls.append((x, y))
            return True

    t = _Transport()
    sink = CdpClickSink(t, dpr=2.0)
    assert sink.click(640, 360) is True
    assert t.calls == [(320, 180)]
    assert sink.points == [(640, 360)]


class _ProbeTransport:
    def __init__(self, *, fit: str = "contain", video=(1920, 1080),
                 rect=(0, 0, 1280, 577), dpr: float = 1.0, shot: bytes | None = None) -> None:
        self._value = {
            "videoWidth": video[0], "videoHeight": video[1],
            "rect": list(rect), "fit": fit, "dpr": dpr,
        }
        self._shot = shot

    def _call(self, method, params):
        return {"result": {"value": dict(self._value)}}

    def screenshot(self):
        return self._shot


def _png(width: int, height: int) -> bytes:
    Image = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    Image.new("RGB", (width, height)).save(buf, format="PNG")
    return buf.getvalue()


def test_probe_view_contain_returns_expected_geometry() -> None:
    from engine.mfa.live import probe_view

    geo, dpr = probe_view(_ProbeTransport(shot=_png(1280, 577)))
    assert dpr == 1.0
    assert geo.crop_box() == (127, 0, 1026, 577)


def test_probe_view_fill_blocks_with_geometry_unavailable() -> None:
    from engine.mfa.live import GeometryUnavailable, probe_view

    with pytest.raises(GeometryUnavailable) as exc:
        probe_view(_ProbeTransport(fit="fill", shot=_png(1280, 577)))
    assert exc.value.reason == "mfa_geometry_unverified"


def test_probe_view_missing_video_size_blocks() -> None:
    from engine.mfa.live import GeometryUnavailable, probe_view

    with pytest.raises(GeometryUnavailable):
        probe_view(_ProbeTransport(video=(0, 0), shot=_png(1280, 577)))

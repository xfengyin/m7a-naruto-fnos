from __future__ import annotations

import pytest

from engine.mfa_spike.geometry import FrameGeometry, GeometryError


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

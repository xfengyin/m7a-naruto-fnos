"""MFA 真机接线：CDP 几何探针、帧来源与点击 sink。

只在门禁放行后由任务层使用；不自动登录、不点击登录页/协议、不读取或输出 OCR 原文。
画面几何必须由 CDP 运行时探针确认（object-fit: contain 且 16:9 自洽），
fill/cover/未知一律返回 mfa_geometry_unverified 阻断，禁止拉伸。
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

from .geometry import FrameGeometry, GeometryError


class GeometryUnavailable(RuntimeError):
    """画面几何无法由探针确认；reason 固定为 mfa_geometry_unverified。"""

    reason = "mfa_geometry_unverified"


_PROBE_JS = (
    "(()=>{const v=document.querySelector('video');if(!v)return null;"
    "const r=v.getBoundingClientRect();const s=getComputedStyle(v);"
    "return {videoWidth:v.videoWidth,videoHeight:v.videoHeight,"
    "rect:[r.x,r.y,r.width,r.height],fit:s.objectFit,"
    "dpr:(window.devicePixelRatio||1)};})()"
)


def _call_probe(transport):
    call = getattr(transport, "_call", None)
    if not callable(call):
        raise GeometryUnavailable("transport 不支持 Runtime.evaluate 探针")
    result = call("Runtime.evaluate", {"expression": _PROBE_JS, "returnByValue": True})
    value = ((result or {}).get("result") or {}).get("value")
    if not isinstance(value, dict):
        raise GeometryUnavailable("video 探针无返回值")
    return value


def _png_size(png: bytes) -> tuple[int, int]:
    try:
        from PIL import Image  # noqa: PLC0415
    except ImportError as exc:
        raise GeometryUnavailable("缺少 Pillow，无法读取截图尺寸") from exc
    try:
        with Image.open(io.BytesIO(png)) as image:
            return int(image.width), int(image.height)
    except Exception as exc:  # noqa: BLE001
        raise GeometryUnavailable("截图解码失败") from exc


def create_transport():
    """生产 CDP 传输：只连本机带 --naruto-daily-engine 标记的引擎浏览器 /game/ 页。"""
    from engine.game_login_cdp import CdpTransport  # noqa: PLC0415

    return CdpTransport()


def probe_view(transport) -> tuple[FrameGeometry, float]:
    """CDP 探测并返回 (FrameGeometry, dpr)；无法确认一律抛 GeometryUnavailable。"""
    probe = _call_probe(transport)
    video_w = probe.get("videoWidth")
    video_h = probe.get("videoHeight")
    rect = probe.get("rect")
    fit = probe.get("fit")
    dpr = probe.get("dpr")
    if not (isinstance(video_w, int) and isinstance(video_h, int)
            and video_w > 0 and video_h > 0):
        raise GeometryUnavailable("videoWidth/videoHeight 缺失")
    if not (isinstance(rect, list) and len(rect) == 4
            and all(isinstance(v, (int, float)) for v in rect)):
        raise GeometryUnavailable("video 元素矩形缺失")
    if fit != "contain":
        # fill / cover / 其他：内容区与 16:9 不一致，禁止拉伸。
        raise GeometryUnavailable("object-fit 不是 contain: %r" % (fit,))
    if not (isinstance(dpr, (int, float)) and dpr > 0):
        raise GeometryUnavailable("devicePixelRatio 无效")
    screenshot = transport.screenshot()
    if not screenshot:
        raise GeometryUnavailable("截图缺失")
    source_w, source_h = _png_size(screenshot)
    element = [int(round(float(v) * float(dpr))) for v in rect]
    try:
        geometry = FrameGeometry.from_video_element(
            source_size=(source_w, source_h),
            element_rect=(element[0], element[1], element[2], element[3]),
            video_size=(video_w, video_h),
            fit="contain",
        )
    except GeometryError as exc:
        raise GeometryUnavailable(str(exc)) from exc
    return geometry, float(dpr)


def probe_geometry(transport) -> FrameGeometry:
    """只要几何时使用；见 probe_view。"""
    geometry, _dpr = probe_view(transport)
    return geometry


GEOMETRY_FILE = "game_login_geometry.json"


def load_explicit_geometry(data_dir) -> tuple[FrameGeometry, float] | None:
    """读取经人工确认的显式几何（方案 §5 兜底）；未确认/字段非法一律忽略（None）。"""
    path = Path(data_dir) / GEOMETRY_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("verified") is not True:
        return None
    rect = data.get("content_rect")
    size = data.get("source_size")
    dpr = data.get("dpr", 1)
    if not (isinstance(size, list) and len(size) == 2
            and all(type(v) is int and v > 0 for v in size)):
        return None
    if not (isinstance(rect, list) and len(rect) == 4
            and all(type(v) is int for v in rect)):
        return None
    if not (isinstance(dpr, (int, float)) and dpr > 0):
        return None
    try:
        geometry = FrameGeometry.from_mapping((size[0], size[1]), tuple(rect))
    except GeometryError:
        return None
    return geometry, float(dpr)


def resolve_geometry(data_dir, transport) -> tuple[FrameGeometry, float, str]:
    """几何判定：CDP 探针优先；探针不可用时才用显式几何文件兜底。

    探针成功且显式文件同时存在但内容区不一致 → 视为矛盾，直接阻断（不猜）。
    返回 (geometry, dpr, fit)，fit ∈ {"contain", "explicit"}。
    """
    explicit = load_explicit_geometry(data_dir)
    try:
        geometry, dpr = probe_view(transport)
    except GeometryUnavailable:
        if explicit is None:
            raise
        return explicit[0], explicit[1], "explicit"
    if explicit is not None:
        probe_box = (geometry.source_width, geometry.source_height, *geometry.crop_box())
        explicit_box = (explicit[0].source_width, explicit[0].source_height,
                        *explicit[0].crop_box())
        if probe_box != explicit_box:
            raise GeometryUnavailable("探针几何与显式几何文件矛盾")
    return geometry, dpr, "contain"


class CdpFrameSource:
    """MFA 帧来源：每次从当前 /game/ 页面截一帧 PNG，解码为 BGR ndarray。"""

    def __init__(self, transport) -> None:
        self.transport = transport

    def capture(self):
        png = self.transport.screenshot()
        if not png:
            raise RuntimeError("cdp_screenshot_failed")
        import numpy as np  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415

        with Image.open(io.BytesIO(png)) as image:
            rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        return np.ascontiguousarray(rgb[:, :, ::-1])


class CdpClickSink:
    """MFA 点击 sink：把 raw 截图坐标按 dpr 换算为视口 CSS 坐标后发 CDP 鼠标事件。"""

    def __init__(self, transport, *, dpr: float = 1.0) -> None:
        self.transport = transport
        self.dpr = float(dpr) if dpr and dpr > 0 else 1.0
        self.points: list[tuple[int, int]] = []

    def click(self, x: int, y: int) -> bool:
        css_x = int(round(x / self.dpr))
        css_y = int(round(y / self.dpr))
        ok = bool(self.transport.click(css_x, css_y))
        if ok:
            self.points.append((int(x), int(y)))
        return ok


class CdpSwipeSink:
    """MFA 滑动 sink：raw 截图坐标按 dpr → 视口 CSS 坐标，校验 video_rect 后发 CDP 滑动。

    raw 坐标由 `FrameGeometry.map_target_to_source` 反变换得到（与点击同一套映射）；
    CSS 坐标必须落在 video 元素矩形内，越界/缺矩形/传输失败返回 False（不发事件）。
    """

    def __init__(self, transport, *, dpr: float = 1.0) -> None:
        self.transport = transport
        self.dpr = float(dpr) if dpr and dpr > 0 else 1.0
        self.points: list[tuple[int, int, int, int, int]] = []

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        duration = int(duration)
        if duration < 0:
            return False
        css = (int(round(x1 / self.dpr)), int(round(y1 / self.dpr)),
               int(round(x2 / self.dpr)), int(round(y2 / self.dpr)))
        rect_fn = getattr(self.transport, "video_rect", None)
        rect = rect_fn() if callable(rect_fn) else None
        if not rect:
            return False
        x0, y0, w, h = rect
        for px, py in ((css[0], css[1]), (css[2], css[3])):
            if not (x0 <= px <= x0 + w and y0 <= py <= y0 + h):
                return False
        transport_swipe = getattr(self.transport, "swipe", None)
        if not callable(transport_swipe):
            return False
        ok = bool(transport_swipe(css[0], css[1], css[2], css[3], duration))
        if ok:
            self.points.append((int(x1), int(y1), int(x2), int(y2), duration))
        return ok


class LiveStartCloudController:
    """组合 CDP 帧源 + 点击/滑动 sink 的 MFA 控制器工厂。

    行为与 spike 的 StartCloudCustomController 完全一致（start_app/stop_app/
    touch_*/key_* 全部拒绝），只是在真机上把帧、点击与滑动接到当前 /game/ 页面。
    """

    def __new__(cls, *, geometry: FrameGeometry, transport, dpr: float = 1.0, **kwargs):
        from .controller import StartCloudCustomController  # noqa: PLC0415

        frame_source = kwargs.pop("frame_source", None) or CdpFrameSource(transport)
        click_sink = kwargs.pop("click_sink", None) or CdpClickSink(transport, dpr=dpr)
        swipe_sink = kwargs.pop("swipe_sink", None) or CdpSwipeSink(transport, dpr=dpr)
        return StartCloudCustomController(
            geometry=geometry,
            frame_source=frame_source,
            click_sink=click_sink,
            swipe_sink=swipe_sink,
            **kwargs,
        )


class SecurityProbeError(RuntimeError):
    """安全词探针无法完成（取帧/OCR 异常）；fail-closed：原因固定 security_probe_failed。"""

    def __init__(self, reason: str = "security_probe_failed") -> None:
        super().__init__(reason)
        self.reason = reason


class SecurityProbe:
    """低频安全词探针：只检查固定关键词是否出现在当前帧。

    fail-closed：取帧/OCR 任何异常都抛 SecurityProbeError（由 run_tasks 停手并记
    mfa_task_security_probe_failed），不会当作「没看到安全词」放行。
    不存帧、不存 OCR 原文；命中的只是固定枚举词。
    """

    def __init__(self, transport, *, interval: float = 2.0, ocr_factory=None) -> None:
        self.transport = transport
        self.interval = interval
        self._ocr_factory = ocr_factory
        self._last = -1e9
        self._ocr = None
        self._words: tuple[str, ...] = ()

    def _ensure(self) -> None:
        if self._ocr is not None:
            return
        try:
            from engine.game_login import SECURITY_WORDS  # noqa: PLC0415

            self._words = tuple(SECURITY_WORDS)
            if self._ocr_factory is not None:
                self._ocr = self._ocr_factory()
            else:
                from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415

                self._ocr = RapidOCR()
        except Exception as exc:  # noqa: BLE001
            raise SecurityProbeError("security_probe_init_failed") from exc

    def __call__(self) -> bool:
        now = time.monotonic()
        if now - self._last < self.interval:
            return False
        self._last = now
        self._ensure()
        try:
            png = self.transport.screenshot()
            if not png:
                raise RuntimeError("no_frame")
            from PIL import Image  # noqa: PLC0415

            with Image.open(io.BytesIO(png)) as image:
                result = self._ocr(image)
            texts: list[str] = []
            if isinstance(result, (list, tuple)) and result and result[0]:
                for item in result[0]:
                    try:
                        texts.append(str(item[1]))
                    except Exception:  # noqa: BLE001
                        continue
        except SecurityProbeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SecurityProbeError("security_probe_failed") from exc
        joined = " ".join(texts).lower()
        return any(word.lower() in joined for word in self._words)

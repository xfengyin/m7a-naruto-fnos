"""帧内识别器（OCR/模板）：真机 rapidocr-onnxruntime，CI 用 NullDetector。

Detector 契约：在 content_rect 换算后的 ROI（像素矩形）内做文本/模板判定。
真机实现需要当前帧字节（frame_provider 注入）；骨架阶段 NullDetector 恒不命中
（流水线 OCR 步不命中 → 走有序 next / 超时——配合锚点红线，未验证时入口点击即 blocked）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from engine.task.pipeline import Detector


class NullDetector:
    """CI/骨架：不识别任何文本/模板（恒不命中）。"""

    def ocr_texts(self, rect: tuple[int, int, int, int]) -> list[str]:
        return []

    def match_template(self, template: str, rect: tuple[int, int, int, int]) -> tuple[int, int] | None:
        return None


class RapidOcrDetector:
    """真机 OCR：rapidocr-onnxruntime 自带模型；帧由 frame_provider 提供（CDP 整帧 PNG）。

    模板匹配（REC_TEMPLATE）骨架预留：真机火影 UI 资产随阶段 4 实机校准落地。
    """

    def __init__(self, frame_provider: Callable[[], bytes | None], *, roi_padding: int = 0) -> None:
        self._frame_provider = frame_provider
        self._roi_padding = roi_padding
        self._ocr: Any = None

    def _ensure_ocr(self) -> Any:
        if self._ocr is None:
            from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415 - 真机环境已随 deps 装

            self._ocr = RapidOCR()
        return self._ocr

    def ocr_texts(self, rect: tuple[int, int, int, int]) -> list[str]:
        return [text for text, _box in self.ocr_items(rect)]

    def ocr_items(self, rect: tuple[int, int, int, int]) -> list[tuple[str, tuple[int, int, int, int]]]:
        """OCR 文本 + 像素框（相对整帧）。0.1.15：锚点采集需框坐标生成 detections/ROI。"""
        items: list[tuple[str, tuple[int, int, int, int]]] = []
        try:
            frame = self._frame_provider()
            if not frame:
                return []
            png = self._crop(frame, rect)
            result = self._ensure_ocr()(png)
        except Exception:  # noqa: BLE001 - 无模型/识别失败按不命中处理（不重试风暴）
            return []
        ox, oy, _ow, _oh = rect
        if isinstance(result, (list, tuple)) and result and result[0]:
            for item in result[0]:
                try:
                    text = str(item[1])
                    box = item[0]  # [x1,y1,x2,y2,...] 四点，取外接矩形
                    xs = [float(p[0]) for p in box]
                    ys = [float(p[1]) for p in box]
                    x, y = ox + int(min(xs)), oy + int(min(ys))
                    w, h = int(max(xs) - min(xs)), int(max(ys) - min(ys))
                    items.append((text, (x, y, w, h)))
                except Exception:  # noqa: BLE001
                    continue
        return items

    def match_template(self, template: str, rect: tuple[int, int, int, int]) -> tuple[int, int] | None:
        # 骨架预留：真机火影模板资产与 OpenCV 匹配在阶段 4 实机落地。
        return None

    def _crop(self, frame: bytes, rect: tuple[int, int, int, int]) -> Any:
        from io import BytesIO

        from PIL import Image  # noqa: PLC0415

        image = Image.open(BytesIO(frame))
        x, y, w, h = rect
        pad = self._roi_padding
        x = max(0, x - pad)
        y = max(0, y - pad)
        w = min(image.width - x, w + 2 * pad)
        h = min(image.height - y, h + 2 * pad)
        return image.crop((x, y, x + w, y + h))

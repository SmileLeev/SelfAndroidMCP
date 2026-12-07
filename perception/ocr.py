from __future__ import annotations

import io
from typing import Protocol

from pydantic import BaseModel

from core.image import crop_png


class PerceptionUnavailable(RuntimeError):
    pass


class OcrText(BaseModel):
    text: str
    confidence: float = 0.0
    bounds: list[int] | None = None


class OcrEngine(Protocol):
    def recognize(self, image: bytes) -> list[OcrText]: ...


class PaddleOcrEngine:
    """L2 本地 OCR，按需加载，避免无 OCR 环境启动失败。"""

    def __init__(self, lang: str = "ch") -> None:
        self.lang = lang
        self._engine = None

    def _load(self):
        if self._engine is not None:
            return self._engine
        try:
            from paddleocr import PaddleOCR
        except ImportError as exc:
            raise PerceptionUnavailable(
                "paddleocr 未安装，请参考 README 12.5 安装 OCR 依赖"
            ) from exc
        self._engine = PaddleOCR(use_angle_cls=True, lang=self.lang, show_log=False)
        return self._engine

    def recognize(self, image: bytes) -> list[OcrText]:
        try:
            import numpy as np
            from PIL import Image
        except ImportError as exc:
            raise PerceptionUnavailable("OCR 需要 numpy 与 Pillow 支持") from exc

        engine = self._load()
        array = np.array(Image.open(io.BytesIO(image)).convert("RGB"))
        raw = engine.ocr(array, cls=True) or []
        results: list[OcrText] = []
        for page in raw:
            for line in page or []:
                box, (text, confidence) = line[0], line[1]
                xs = [point[0] for point in box]
                ys = [point[1] for point in box]
                results.append(
                    OcrText(
                        text=text,
                        confidence=float(confidence),
                        bounds=[int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))],
                    )
                )
        return results


class OcrFallback:
    """OCR 兜底封装：不可用时返回原因，不阻断主流程。"""

    def __init__(self, engine: OcrEngine | None = None) -> None:
        self.engine = engine

    def extract(
        self,
        image: bytes,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[list[OcrText], str | None]:
        if self.engine is None:
            return [], "ocr engine not configured"
        if region is not None:
            image = crop_png(image, region) or image
        try:
            return self.engine.recognize(image), None
        except PerceptionUnavailable as exc:
            return [], str(exc)
        except Exception as exc:  # noqa: BLE001 - 兜底组件失败不应中断任务
            return [], f"ocr failed: {exc}"

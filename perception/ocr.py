from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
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


_MAC_VISION_SOURCE = r"""
import Foundation
import AppKit
import Vision

let args = CommandLine.arguments
guard args.count >= 2, let image = NSImage(contentsOfFile: args[1]),
      let tiff = image.tiffRepresentation,
      let bitmap = NSBitmapImageRep(data: tiff),
      let cgImage = bitmap.cgImage else {
    FileHandle.standardError.write("failed to load image\n".data(using: .utf8)!)
    exit(2)
}
let width = CGFloat(cgImage.width)
let height = CGFloat(cgImage.height)

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "en-US"]
request.usesLanguageCorrection = true
let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
do {
    try handler.perform([request])
} catch {
    FileHandle.standardError.write("vision failed: \(error)\n".data(using: .utf8)!)
    exit(3)
}

var items: [[String: Any]] = []
for observation in request.results ?? [] {
    guard let candidate = observation.topCandidates(1).first else { continue }
    let box = observation.boundingBox
    let x1 = Int(box.minX * width)
    let y1 = Int((1 - box.maxY) * height)
    let x2 = Int(box.maxX * width)
    let y2 = Int((1 - box.minY) * height)
    items.append([
        "text": candidate.string,
        "confidence": Double(candidate.confidence),
        "bounds": [x1, y1, x2, y2]
    ])
}
let data = try JSONSerialization.data(withJSONObject: items, options: [])
FileHandle.standardOutput.write(data)
"""


class MacVisionOcrEngine:
    """macOS 系统 Vision OCR：编译一次 Swift 辅助程序后复用，返回中文文本与像素坐标。"""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir or Path.home() / ".cache" / "shopping-agent"

    def _binary(self) -> Path:
        if sys.platform != "darwin":
            raise PerceptionUnavailable("macOS Vision OCR 仅在 macOS 可用")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        source = self.cache_dir / "vision_ocr.swift"
        binary = self.cache_dir / "vision_ocr"
        if not source.is_file() or source.read_text("utf-8") != _MAC_VISION_SOURCE:
            source.write_text(_MAC_VISION_SOURCE, "utf-8")
        if not binary.is_file() or binary.stat().st_mtime < source.stat().st_mtime:
            try:
                subprocess.run(
                    ["swiftc", "-O", str(source), "-o", str(binary)],
                    check=True,
                    capture_output=True,
                    timeout=180,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise PerceptionUnavailable(f"Vision OCR 编译失败: {exc}") from exc
        return binary

    def recognize(self, image: bytes) -> list[OcrText]:
        binary = self._binary()
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
            handle.write(image)
            path = handle.name
        try:
            completed = subprocess.run(
                [str(binary), path], capture_output=True, check=True, timeout=60
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PerceptionUnavailable(f"Vision OCR 执行失败: {exc}") from exc
        finally:
            Path(path).unlink(missing_ok=True)
        try:
            items = json.loads(completed.stdout or b"[]")
        except json.JSONDecodeError as exc:
            raise PerceptionUnavailable(f"Vision OCR 输出解析失败: {exc}") from exc
        return [
            OcrText(
                text=str(item.get("text", "")),
                confidence=float(item.get("confidence", 0.0)),
                bounds=[int(value) for value in item.get("bounds", [])] or None,
            )
            for item in items
        ]


def build_ocr_engine(lang: str = "ch", engine: str = "auto") -> OcrEngine:
    """按配置选择 OCR 引擎；auto 在 macOS 优先使用系统 Vision，避免额外模型下载。"""
    if engine == "paddle":
        return PaddleOcrEngine(lang)
    if engine == "macos_vision":
        return MacVisionOcrEngine()
    if engine != "auto":
        raise ValueError(f"unknown ocr engine: {engine}")
    if sys.platform == "darwin":
        return MacVisionOcrEngine()
    return PaddleOcrEngine(lang)

from __future__ import annotations

from typing import Protocol


class VisionUnavailable(RuntimeError):
    pass


class VisionClient(Protocol):
    def describe(self, image: bytes, prompt: str) -> str: ...


class DisabledVisionClient:
    """L4 视觉兜底默认关闭，仅在控件树与 OCR 均失败时按需注入实现。"""

    def describe(self, image: bytes, prompt: str) -> str:
        raise VisionUnavailable("vision model not configured, manual takeover required")

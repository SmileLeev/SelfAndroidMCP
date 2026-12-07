from __future__ import annotations

import pytest

from perception.ocr import OcrFallback
from perception.template_match import TemplateMatcher


def test_ocr_without_engine_returns_reason() -> None:
    texts, reason = OcrFallback().extract(b"image")

    assert texts == []
    assert reason == "ocr engine not configured"


def test_template_match_finds_patch() -> None:
    matcher = TemplateMatcher(threshold=0.9)
    if not matcher.available():
        pytest.skip("opencv not installed")

    import cv2
    import numpy as np

    rng = np.random.default_rng(42)
    screen = rng.integers(0, 256, (120, 160), dtype=np.uint8)
    template = screen[30:60, 40:80].copy()
    screen_png = cv2.imencode(".png", screen)[1].tobytes()
    template_png = cv2.imencode(".png", template)[1].tobytes()

    matches = matcher.match(screen_png, template_png)

    assert matches
    assert matches[0].x == 40
    assert matches[0].y == 30

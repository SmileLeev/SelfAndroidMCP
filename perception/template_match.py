from __future__ import annotations

from pydantic import BaseModel


class TemplateMatchResult(BaseModel):
    x: int
    y: int
    width: int
    height: int
    score: float
    label: str | None = None


class TemplateMatcher:
    """L3 图像匹配，用于固定图标、按钮和常见弹窗。"""

    def __init__(self, threshold: float = 0.8) -> None:
        self.threshold = threshold

    @staticmethod
    def available() -> bool:
        try:
            import cv2  # noqa: F401
            import numpy  # noqa: F401
        except ImportError:
            return False
        return True

    def match(self, screen_png: bytes, template_png: bytes) -> list[TemplateMatchResult]:
        if not self.available():
            return []
        import cv2
        import numpy as np

        screen = cv2.imdecode(np.frombuffer(screen_png, np.uint8), cv2.IMREAD_GRAYSCALE)
        template = cv2.imdecode(np.frombuffer(template_png, np.uint8), cv2.IMREAD_GRAYSCALE)
        if screen is None or template is None:
            return []
        if template.shape[0] > screen.shape[0] or template.shape[1] > screen.shape[1]:
            return []

        result = cv2.matchTemplate(screen, template, cv2.TM_CCOEFF_NORMED)
        height, width = template.shape[:2]
        matches: list[TemplateMatchResult] = []
        while True:
            _, max_score, _, max_loc = cv2.minMaxLoc(result)
            if max_score < self.threshold:
                break
            x, y = max_loc
            matches.append(
                TemplateMatchResult(x=x, y=y, width=width, height=height, score=float(max_score))
            )
            cv2.rectangle(result, (x, y), (x + width, y + height), 0.0, -1)
        return matches

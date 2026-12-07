from __future__ import annotations

import io


def crop_png(image: bytes, region: tuple[int, int, int, int]) -> bytes | None:
    """按 (left, top, right, bottom) 裁剪 PNG；区域无效或 Pillow 不可用时返回 None。"""
    left, top, right, bottom = region
    if right <= left or bottom <= top:
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(image)) as source:
            cropped = source.crop((left, top, right, bottom)).convert("RGB")
            buffer = io.BytesIO()
            cropped.save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception:  # noqa: BLE001 - 裁剪失败由调用方回退整图
        return None

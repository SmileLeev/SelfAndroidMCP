from __future__ import annotations

import io


def crop_png(
    image: bytes, region: tuple[int, int, int, int], scale: int = 1
) -> bytes | None:
    """按 (left, top, right, bottom) 裁剪 PNG；可放大后再返回，便于小字号 OCR。"""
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
            if scale > 1:
                width, height = cropped.size
                cropped = cropped.resize(
                    (width * scale, height * scale), Image.LANCZOS
                )
            buffer = io.BytesIO()
            cropped.save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception:  # noqa: BLE001 - 裁剪失败由调用方回退整图
        return None

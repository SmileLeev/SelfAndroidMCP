from __future__ import annotations

import math
from collections import defaultdict
from threading import Lock
from typing import Any


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def estimate_tokens(text: str) -> int:
    """CJK 字符按 1 Token、其余按 4 字符估算，仅用于本地趋势统计。"""
    if not text:
        return 0
    cjk = sum(1 for char in text if _is_cjk(char))
    return cjk + math.ceil((len(text) - cjk) / 4)


class TokenStats:
    """按工具累计估算输出 Token，供本地观测与回归对比，不代表真实计费。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self.calls = 0
        self.total_tokens = 0
        self.by_tool: dict[str, dict[str, int]] = defaultdict(
            lambda: {"calls": 0, "tokens": 0}
        )

    def record(self, tool: str, text: str) -> int:
        tokens = estimate_tokens(text)
        with self._lock:
            self.calls += 1
            self.total_tokens += tokens
            entry = self.by_tool[tool]
            entry["calls"] += 1
            entry["tokens"] += tokens
        return tokens

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "calls": self.calls,
                "total_tokens": self.total_tokens,
                "tools": {name: dict(values) for name, values in sorted(self.by_tool.items())},
            }

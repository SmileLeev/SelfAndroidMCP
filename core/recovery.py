from __future__ import annotations

import logging
import time
from collections.abc import Callable
from enum import Enum
from typing import TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")
logger = logging.getLogger(__name__)

MANUAL_KEYWORDS = ("验证码", "安全验证", "滑动验证", "人机验证")


class ErrorKind(str, Enum):
    ADB_DISCONNECT = "adb_disconnect"
    DEVICE_LOCKED = "device_locked"
    TIMEOUT = "timeout"
    NODE_MISSING = "node_missing"
    STALE_NODE = "stale_node"
    TREE_MISSING = "tree_missing"
    POPUP = "popup"
    MANUAL_REQUIRED = "manual_required"
    UNKNOWN = "unknown"


class RecoveryExhausted(RuntimeError):
    def __init__(self, kind: ErrorKind, attempts: int, error: Exception) -> None:
        super().__init__(f"recovery exhausted after {attempts} attempts ({kind.value}): {error}")
        self.kind = kind
        self.attempts = attempts
        self.error = error


class RetryPolicy(BaseModel):
    max_attempts: int = Field(default=3, ge=1, le=10)
    base_delay: float = Field(default=0.5, ge=0.0)
    backoff: float = Field(default=2.0, ge=1.0)
    max_delay: float = Field(default=5.0, ge=0.0)


def classify_error(error: Exception) -> ErrorKind:
    message = str(error).lower()
    if any(
        hint in message
        for hint in ("验证码", "captcha", "安全验证", "滑动验证", "人工接管", "manual")
    ):
        return ErrorKind.MANUAL_REQUIRED
    if "adb" in message or "device offline" in message or "no devices" in message:
        return ErrorKind.ADB_DISCONNECT
    if "locked" in message or "锁屏" in message:
        return ErrorKind.DEVICE_LOCKED
    if "timeout" in message or "timed out" in message or "超时" in message:
        return ErrorKind.TIMEOUT
    if "stale" in message or "过期" in message:
        return ErrorKind.STALE_NODE
    if "tree" in message or "hierarchy" in message or "控件树" in message:
        return ErrorKind.TREE_MISSING
    if "popup" in message or "弹窗" in message:
        return ErrorKind.POPUP
    if "not found" in message or "missing" in message or "不存在" in message:
        return ErrorKind.NODE_MISSING
    return ErrorKind.UNKNOWN


class RecoveryManager:
    """有限次重试与错误分类，避免无限重试导致任务挂死。"""

    def __init__(
        self,
        policy: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.policy = policy or RetryPolicy()
        self._sleep = sleep

    def run(
        self,
        func: Callable[[], T],
        *,
        policy: RetryPolicy | None = None,
        on_error: Callable[[Exception, ErrorKind, int], None] | None = None,
    ) -> T:
        active = policy or self.policy
        last_error: Exception | None = None
        for attempt in range(1, active.max_attempts + 1):
            try:
                return func()
            except Exception as exc:  # noqa: BLE001 - 统一按策略分类处理
                last_error = exc
                kind = classify_error(exc)
                logger.warning(
                    "attempt %s/%s failed (%s): %s",
                    attempt,
                    active.max_attempts,
                    kind.value,
                    exc,
                )
                if on_error is not None:
                    on_error(exc, kind, attempt)
                if kind is ErrorKind.MANUAL_REQUIRED or attempt >= active.max_attempts:
                    raise RecoveryExhausted(kind, attempt, exc) from exc
                delay = min(active.base_delay * (active.backoff ** (attempt - 1)), active.max_delay)
                if delay > 0:
                    self._sleep(delay)
        raise RecoveryExhausted(
            classify_error(last_error or RuntimeError("unknown")),
            active.max_attempts,
            last_error or RuntimeError("unknown"),
        )

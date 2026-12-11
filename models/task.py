from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from models.product import now_cn


class TaskStatus(str, Enum):
    IDLE = "idle"
    LAUNCHING = "launching"
    SEARCHING = "searching"
    COLLECTING = "collecting"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    PAUSED = "paused"
    RECOVERING = "recovering"
    MANUAL_REQUIRED = "manual_required"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskContext(BaseModel):
    """任务进度，支持异常后从上次状态恢复，避免从头检索。"""

    task_id: str = Field(default_factory=lambda: uuid4().hex)
    platform: str
    keyword: str
    filters: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    status: TaskStatus = TaskStatus.IDLE
    page: int = 0
    collected_ids: list[str] = Field(default_factory=list)
    purchase_verify_attempts: int = Field(default=0, ge=0)
    purchase_page_verify_attempts: int = Field(default=0, ge=0)
    error: str | None = None
    created_at: Any = Field(default_factory=now_cn)
    updated_at: Any = Field(default_factory=now_cn)

    def update_status(self, status: TaskStatus, error: str | None = None) -> None:
        self.status = status
        self.error = error
        self.updated_at = now_cn()

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

DataSource = Literal["accessibility", "ocr", "template", "vision", "manual", "dom", "api"]
EvidenceStatus = Literal["confirmed", "rejected", "unknown"]


class PurchaseRequirements(BaseModel):
    """显式启用采购条件，数量与包装换算使用同一计量单位。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    sku: dict[str, str] = Field(default_factory=dict)
    quantity: int = Field(default=1, gt=0)
    unit: str | None = Field(default=None, min_length=1)
    max_total: float | None = Field(default=None, ge=0)
    region: str | None = Field(default=None, min_length=1)
    condition: Literal["new", "used"] | None = None
    service_tags: list[str] = Field(default_factory=list)
    scan_limit: int = Field(default=50, gt=0)
    max_pages: int | None = Field(default=None, gt=0)
    timeout_seconds: float | None = Field(default=None, gt=0)
    evidence_max_age_seconds: int = Field(default=900, gt=0)


class PurchaseEvidence(BaseModel):
    status: EvidenceStatus = "unknown"
    source: DataSource | None = None
    checked_at: AwareDatetime | None = None
    reason: str | None = None

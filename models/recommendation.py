from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

DataSource = Literal["accessibility", "ocr", "template", "vision", "manual", "dom", "api"]
EvidenceStatus = Literal["confirmed", "rejected", "unknown"]
TitleTerm = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
SkuOptionPrefix = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=8, max_length=100),
]


def sku_option_matches(label: str, prefix: str) -> bool:
    observed = "".join(normalize("NFKC", label).casefold().split())
    expected = "".join(normalize("NFKC", prefix).casefold().split())
    return len(expected) >= 8 and observed.startswith(expected)


class PurchaseRequirements(BaseModel):
    """显式启用采购条件，数量与包装换算使用同一计量单位。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    sku: dict[str, str] = Field(default_factory=dict)
    sku_option_prefix: SkuOptionPrefix | None = None
    required_title_terms: list[TitleTerm] = Field(default_factory=list)
    quantity: int = Field(default=1, gt=0)
    unit: str | None = Field(default=None, min_length=1)
    max_total: float | None = Field(default=None, ge=0)
    region: str | None = Field(default=None, min_length=1)
    condition: Literal["new", "used"] | None = None
    service_tags: list[str] = Field(default_factory=list)
    preferred_service_tags: list[str] = Field(default_factory=list)
    scan_limit: int = Field(default=50, gt=0)
    max_pages: int | None = Field(default=None, gt=0)
    verify_per_page: int | None = Field(default=None, gt=0)
    timeout_seconds: float | None = Field(default=None, gt=0)
    evidence_max_age_seconds: int = Field(default=900, gt=0)


class PurchaseEvidence(BaseModel):
    status: EvidenceStatus = "unknown"
    source: DataSource | None = None
    checked_at: AwareDatetime | None = None
    observed: str | None = None
    reason: str | None = None


class PurchasePromotion(BaseModel):
    """当前 SKU 的独立优惠报价。组合优惠以已确认的一条报价提供。"""

    model_config = ConfigDict(allow_inf_nan=False)

    label: str = Field(min_length=1)
    kind: Literal["order_discount", "member_package_price"]
    amount: Decimal = Field(ge=0)
    minimum_subtotal: Decimal = Field(default=Decimal(0), ge=0)
    eligible: bool | None = None
    checked_at: AwareDatetime | None = None


class PurchasePriceBreakdown(BaseModel):
    packages: int
    quantity: float
    unit: str | None
    subtotal: float
    shipping: float
    base_total: float
    unit_price: float | None = None
    applied_promotion: str | None = None
    applied_discount: float = 0
    conditional_totals: dict[str, float] = Field(default_factory=dict)

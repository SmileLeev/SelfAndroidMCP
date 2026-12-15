from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_serializer, model_validator

from models.product import Product
from models.recommendation import PurchaseRequirements


class PriceResult(BaseModel):
    """价格验证结果，无法确认的字段保持 None 并记录原因。"""

    display_price: float | None = None
    sku_price: float | None = None
    coupon_price: float | None = None
    conditional_price: float | None = None
    member_price: float | None = None
    shipping: float | None = None
    final_price: float | None = None
    unit_price: float | None = None
    verified: bool = False
    notes: list[str] = Field(default_factory=list)


class ExcludedItem(BaseModel):
    product_ref: str | None = None
    title: str | None = None
    reason: str
    evidence_reasons: dict[str, str] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def _omit_missing_evidence(self, handler):
        data = handler(self)
        if not self.evidence_reasons:
            data.pop("evidence_reasons", None)
        return data


class PlatformStat(BaseModel):
    platform: str
    task_id: str | None = None
    collected: int = 0
    verified: int = 0
    excluded: int = 0
    pages: int = 0
    duplicates: int = 0
    status: str = "completed"
    error: str | None = None
    perception: dict[str, int] = Field(default_factory=dict)


class CompareResult(BaseModel):
    sorted_by: str
    products: list[Product] = Field(default_factory=list)
    platform_counts: dict[str, int] = Field(default_factory=dict)
    excluded: list[ExcludedItem] = Field(default_factory=list)


class SearchParams(BaseModel):
    platforms: list[str]
    keyword: str
    filters: dict[str, Any] = Field(default_factory=dict)
    purchase: PurchaseRequirements | None = None
    limit: int = 50
    scan_limit: int | None = None
    verify_sku: bool = True
    verify_limit: int = 10
    deduplicate: bool = True
    sort_by: str | None = "unit_price"

    @model_validator(mode="before")
    @classmethod
    def _flatten_options(cls, data: Any) -> Any:
        """兼容 README 9.3 的 options 嵌套写法。"""
        if isinstance(data, dict):
            data = dict(data)
            options = data.pop("options", None)
            if isinstance(options, dict):
                for key in (
                    "limit", "scan_limit", "verify_sku", "verify_limit",
                    "deduplicate", "sort_by",
                ):
                    if key in options and key not in data:
                        data[key] = options[key]
            if data.get("scan_limit") is None:
                data["scan_limit"] = data.get("limit", 50)
        return data


class PurchaseCandidate(BaseModel):
    product: Product
    missing: list[str] = Field(default_factory=list)
    stale: list[str] = Field(default_factory=list)
    checks: dict[str, str] = Field(default_factory=dict)
    verification_stage: str | None = None
    next_action: str | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_actions(self, handler):
        data = handler(self)
        for key in ("verification_stage", "next_action"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class PurchaseCoverage(BaseModel):
    scanned: int = 0
    pages: int = 0
    verify_attempts: int = 0
    stop_reason: str | None = None
    verify_budget_exhausted: bool = False


class PurchaseChoice(BaseModel):
    rank: int
    role: Literal["lowest_verified_price", "verified_alternative"]
    total: float
    platform: str | None = None
    product_id: str | None = None
    product_url: str | None = None
    title: str | None = None
    shop_name: str | None = None
    condition: Literal["new", "used"] | None = None
    delivery_region: str | None = None
    sku: dict[str, str] = Field(default_factory=dict)
    sku_option: str | None = None
    packages: int | None = None
    quantity: float | None = None
    unit: str | None = None
    requested_quantity: float | None = None
    over_supply: float | None = None
    unit_price: float | None = None
    shipping: float | None = None
    base_total: float | None = None
    applied_promotion: str | None = None
    applied_discount: float = 0
    conditional_totals: dict[str, float] = Field(default_factory=dict)
    checked_at: datetime | None = None
    matching_preferences: list[str] = Field(default_factory=list)
    # 用户明确要求的售后条件里，详情页已确认支持的部分。
    confirmed_services: list[str] = Field(default_factory=list)


class PurchaseResult(BaseModel):
    status: Literal["verified", "pending", "empty"]
    pending: list[PurchaseCandidate] = Field(default_factory=list)
    pending_omitted: int = 0
    choices_omitted: int = 0
    coverage: dict[str, PurchaseCoverage] = Field(default_factory=dict)
    choices: list[PurchaseChoice] = Field(default_factory=list)
    next_action: str | None = None
    # 因超预算被排除的候选里已核实的最低总价，用于给出可直接调整到的预算。
    budget_floor: float | None = None
    # 仅因库存不足被排除的候选里页面可购的数量（按 purchase.unit 换算）。
    stock_limit: float | None = None

    @model_serializer(mode="wrap")
    def _omit_missing_action(self, handler):
        data = handler(self)
        for key in ("next_action", "budget_floor", "stock_limit"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class SearchResult(BaseModel):
    keyword: str
    platforms: list[str]
    products: list[Product] = Field(default_factory=list)
    excluded: list[ExcludedItem] = Field(default_factory=list)
    stats: list[PlatformStat] = Field(default_factory=list)
    duration_ms: int = 0
    purchase: PurchaseResult | None = None

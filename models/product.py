from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_serializer

from models.recommendation import DataSource, PurchaseEvidence, PurchasePriceBreakdown


def now_cn() -> datetime:
    """返回带本地时区的当前时间，序列化示例为 +08:00。"""
    return datetime.now().astimezone()


class Product(BaseModel):
    """商品基础数据，字段缺省统一使用 None，禁止推测。"""

    platform: str
    product_id: str | None = None
    title: str
    brand: str | None = None
    shop_name: str | None = None
    display_price: float | None = None
    actual_price: float | None = None
    original_price: float | None = None
    sales: int | None = None
    sales_text: str | None = None
    shipping: float | None = None
    specifications: dict[str, Any] = Field(default_factory=dict)
    unit_price: float | None = None
    product_url: str | None = None
    price_verified: bool = False
    purchase_evidence: dict[str, PurchaseEvidence] = Field(default_factory=dict)
    purchase_price: PurchasePriceBreakdown | None = None
    data_source: DataSource = "accessibility"
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    collected_at: datetime = Field(default_factory=now_cn)
    # 控件树中的短 ID，用于后续点击；不参与模型输出
    source_ref: str | None = Field(default=None, exclude=True)

    @field_validator("display_price", "actual_price", "original_price", "unit_price", "shipping")
    @classmethod
    def _price_not_negative(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("price must be non-negative")
        return value

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if not self.purchase_evidence:
            data.pop("purchase_evidence", None)
        if self.purchase_price is None:
            data.pop("purchase_price", None)
        return data

    def to_public_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class ProductDetail(Product):
    """商品详情页数据，在基础模型上补充详情字段。"""

    description: str | None = None
    service_tags: list[str] = Field(default_factory=list)

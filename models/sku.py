from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from models.recommendation import PurchasePromotion


class Promotion(BaseModel):
    coupon: float | None = None
    conditional_discount: float | None = None
    member_price: float | None = None

    @field_validator("coupon", "conditional_discount", "member_price")
    @classmethod
    def _not_negative(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("promotion value must be non-negative")
        return value


class SKU(BaseModel):
    sku_id: str
    attributes: dict[str, str] = Field(default_factory=dict)
    quantity: int | None = None
    price: float | None = None
    available: bool | None = None
    stock_count: int | None = None
    selected: bool | None = None
    promotion: Promotion | None = None
    purchase_promotions: list[PurchasePromotion] = Field(default_factory=list, exclude=True)
    price_verified: bool = False

    @field_validator("price")
    @classmethod
    def _price_not_negative(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("price must be non-negative")
        return value

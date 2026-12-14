from __future__ import annotations

import unicodedata

from models.product import Product
from models.result import CompareResult, ExcludedItem


class Comparator:
    """跨平台商品比较与排序，空值统一排在末尾。"""

    def __init__(self) -> None:
        self._sort_keys = {
            "unit_price": lambda product: product.unit_price,
            "actual_price": lambda product: product.actual_price,
            "display_price": lambda product: product.display_price,
            "sales": lambda product: product.sales,
            "confidence": lambda product: product.confidence,
        }

    def compare(
        self,
        products: list[Product],
        sort_by: str = "unit_price",
        limit: int | None = None,
        excluded: list[ExcludedItem] | None = None,
    ) -> CompareResult:
        getter = self._sort_keys.get(sort_by)
        if getter is None:
            raise ValueError(f"unsupported sort_by: {sort_by}")

        def stable_key(product: Product) -> tuple[str, str, str, str]:
            title = "".join(
                unicodedata.normalize("NFKC", product.title).casefold().split()
            )
            return (
                product.platform,
                product.product_id or "",
                product.product_url or "",
                title,
            )

        price_sorts = {"unit_price", "actual_price", "display_price"}

        def sort_key(product: Product) -> tuple:
            value = getter(product)
            missing = value is None
            if sort_by in price_sorts:
                return (
                    missing,
                    not product.price_verified,
                    value or 0.0,
                    -(product.sales or 0),
                    -(product.confidence),
                    stable_key(product),
                )
            if sort_by == "sales":
                return (
                    missing,
                    -(value or 0),
                    -(product.confidence),
                    stable_key(product),
                )
            return (
                missing,
                -(value or 0),
                -(product.sales or 0),
                stable_key(product),
            )

        ordered = sorted(products, key=sort_key)
        if limit is not None:
            ordered = ordered[:limit]

        counts: dict[str, int] = {}
        for product in ordered:
            counts[product.platform] = counts.get(product.platform, 0) + 1

        return CompareResult(
            sorted_by=sort_by,
            products=ordered,
            platform_counts=counts,
            excluded=excluded or [],
        )

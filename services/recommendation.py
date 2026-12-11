from __future__ import annotations

import math
import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

from models.product import Product, ProductDetail
from models.recommendation import PurchaseEvidence, PurchaseRequirements
from models.result import ExcludedItem, PurchaseCandidate, PurchaseChoice, PurchaseResult
from models.sku import SKU
from services.price_calculator import calculate_purchase_total, price_purchase_offer
from services.product_parser import product_id_from_url
from services.purchase_quantity import package_in_request_units

_CHECKS = {
    "identity": "核对列表商品与详情商品的标识是否一致",
    "sku": "在详情页选择要求的规格并核对所选选项",
    "stock": "确认目标规格的可购数量满足采购量",
    "delivery": "确认目标收货地区可配送并查看运费",
    "link": "复核链接能否打开同一商品详情",
    "total": "核对所需件数、实际价格和运费",
    "quantity": "确认目标规格的单包容量和单位",
    "condition": "在详情页确认商品新旧状态",
    "promotion_eligibility": "确认账户资格和使用门槛后重新核价",
}


def _fresh(evidence: PurchaseEvidence, now: datetime, max_age: int) -> bool:
    return (
        evidence.checked_at is not None
        and 0 <= (now - evidence.checked_at).total_seconds() <= max_age
    )


def verification_priority(
    product: Product, request: PurchaseRequirements
) -> tuple[int, int, bool, float]:
    """列表线索决定查看顺序，商品资格仍须由详情证据确认。"""
    exact = 0
    hints = 0
    title = product.title.casefold()
    for key, value in request.sku.items():
        normalized = value.strip().casefold()
        if not normalized:
            continue
        observed = product.specifications.get(key)
        if isinstance(observed, str) and observed.strip().casefold() == normalized:
            exact += 1
        elif re.search(rf"(?<![a-z0-9]){re.escape(normalized)}(?![a-z0-9])", title):
            hints += 1
    price = product.display_price
    return (-exact, -hints, price is None, price if price is not None else math.inf)


def collect_purchase_evidence(
    product: Product, detail: ProductDetail, skus: list[SKU], request: PurchaseRequirements
) -> None:
    """只采用指定规格以及可追溯的详情证据。"""
    evidence = dict(detail.purchase_evidence)
    evidence.pop("total", None)
    evidence.pop("sku", None)
    evidence.pop("stock", None)
    evidence.pop("quantity", None)
    if request.region is None or detail.specifications.get("delivery_region") != request.region:
        evidence.pop("delivery", None)
    if request.condition:
        condition_evidence = evidence.get("condition")
        observed = detail.specifications.get("condition")
        if condition_evidence and condition_evidence.status == "confirmed":
            if observed in ("new", "used") and observed != request.condition:
                evidence["condition"] = condition_evidence.model_copy(update={"status": "rejected"})
            elif observed != request.condition:
                evidence.pop("condition", None)

    for tag in set(request.preferred_service_tags):
        key = f"preferred_service:{tag}"
        evidence.pop(key, None)
        tag_evidence = evidence.get(f"service:{tag}")
        if tag_evidence is None and tag in detail.service_tags:
            tag_evidence = evidence.get("service_tags")
        if tag_evidence and tag_evidence.status == "confirmed":
            evidence[key] = tag_evidence

    for tag in set(request.service_tags):
        key = f"service:{tag}"
        if key not in evidence and tag in detail.service_tags and "service_tags" in evidence:
            evidence[key] = evidence["service_tags"]
    listed_id = product.product_id or product_id_from_url(product.platform, product.product_url)
    if (listed_id and detail.product_id
            and evidence.get("identity", PurchaseEvidence()).status != "rejected"):
        evidence["identity"] = PurchaseEvidence(
            status="confirmed" if listed_id == detail.product_id else "rejected",
            source=detail.data_source,
            checked_at=detail.collected_at,
        )
    elif (
        not listed_id and product.data_source == "ocr" and detail.product_id
        and (product.source_ref or "").startswith("ocr:")
        and evidence.get("identity", PurchaseEvidence()).status != "rejected"
        and evidence.get("link", PurchaseEvidence()).status == "confirmed"
        and _same_ocr_listing(product, detail)
    ):
        evidence["identity"] = PurchaseEvidence(
            status="confirmed", source="ocr", checked_at=detail.collected_at,
            reason="当前唯一 OCR 卡片的标题与回验商品详情相符",
        )
    if evidence.get("identity", PurchaseEvidence()).status == "rejected":
        product.purchase_evidence = evidence
        return

    matches = [sku for sku in skus if request.sku.items() <= sku.attributes.items()]
    selected = [sku for sku in matches if sku.selected is True]
    sku = selected[0] if len(selected) == 1 else None
    if sku is not None:
        evidence["sku"] = PurchaseEvidence(
            status="confirmed", source=detail.data_source, checked_at=detail.collected_at
        )
        if sku.available is not None:
            evidence["stock"] = PurchaseEvidence(
                status="confirmed" if sku.available else "rejected",
                source=detail.data_source,
                checked_at=detail.collected_at,
            )
        detail_unit = detail.specifications.get("quantity_unit")
        package_quantity = package_in_request_units(
            sku, request, detail_unit if isinstance(detail_unit, str) else None
        )
        if request.unit is not None and package_quantity is not None:
            evidence["quantity"] = PurchaseEvidence(
                status="confirmed", source=detail.data_source, checked_at=detail.collected_at
            )
        delivery = evidence.get("delivery")
        if sku.price_verified and delivery and delivery.status == "confirmed":
            package_price = Decimal(str(sku.price)) if sku.price is not None else None
            shipping = Decimal(str(detail.shipping)) if detail.shipping is not None else None
            total = calculate_purchase_total(
                package_price=package_price,
                shipping=shipping,
                requested_quantity=request.quantity
                * (package_quantity.denominator if package_quantity is not None else 1),
                package_quantity=(
                    package_quantity.numerator if package_quantity is not None else None
                ),
            )
            if total and package_price is not None and shipping is not None and package_quantity:
                packages, _ = total
                stock = detail.specifications.get("available_packages")
                if packages > 1 and (type(stock) is not int or stock < packages):
                    evidence["stock"] = PurchaseEvidence(
                        status="rejected" if type(stock) is int else "unknown",
                        source=detail.data_source,
                        checked_at=detail.collected_at,
                    )
                total_price, breakdown = price_purchase_offer(
                    package_price=package_price,
                    shipping=shipping,
                    packages=packages,
                    package_quantity=package_quantity,
                    request=request,
                    promotions=sku.purchase_promotions,
                    now=datetime.now(UTC),
                )
                product.purchase_price = breakdown
                product.actual_price = float(total_price)
                checked_at = min(
                    [detail.collected_at]
                    + [
                        promotion.checked_at
                        for promotion in sku.purchase_promotions
                        if promotion.label == breakdown.applied_promotion
                        and promotion.eligible is True
                        and promotion.checked_at is not None
                    ]
                )
                evidence["total"] = PurchaseEvidence(
                    status="confirmed", source=detail.data_source, checked_at=checked_at
                )
    product.product_url = detail.product_url
    product.purchase_evidence = evidence


def _same_ocr_listing(product: Product, detail: ProductDetail) -> bool:
    def normalize(value: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())

    if product.shop_name and detail.shop_name and product.shop_name != detail.shop_name:
        return False
    title = normalize(re.sub(r"^[:：]\s*\S+\s+", "", product.title))
    detail_title = normalize(detail.title)
    return len(title) >= 14 and detail_title.startswith(title)


def classify_purchase(
    products: list[Product], request: PurchaseRequirements, excluded: list[ExcludedItem]
) -> tuple[list[Product], PurchaseResult]:
    required = ["identity", "sku", "stock", "delivery", "link", "total"]
    if request.unit is not None:
        required.append("quantity")
    if request.condition:
        required.append("condition")
    required.extend(f"service:{tag}" for tag in dict.fromkeys(request.service_tags))

    verified: list[Product] = []
    pending: list[PurchaseCandidate] = []
    now = datetime.now(UTC)

    def preferred(product: Product) -> list[str]:
        tags = []
        for tag in dict.fromkeys(request.preferred_service_tags):
            evidence = product.purchase_evidence.get(f"preferred_service:{tag}")
            if (
                evidence
                and evidence.status == "confirmed"
                and _fresh(evidence, now, request.evidence_max_age_seconds)
            ):
                tags.append(tag)
        return tags

    def stable_key(product: Product) -> tuple[str, ...]:
        return (
            product.platform,
            product.shop_name or "",
            product.product_id or "",
            product.product_url or "",
            product.title,
        )

    for product in products:
        evidence = product.purchase_evidence
        stale = [
            key
            for key in required
            if key in evidence
            and evidence[key].checked_at is not None
            and not _fresh(evidence[key], now, request.evidence_max_age_seconds)
        ]
        rejected = [
            key
            for key in required
            if key in evidence and key not in stale and evidence[key].status == "rejected"
        ]
        missing = [
            key
            for key in required
            if key not in evidence
            or evidence[key].status != "confirmed"
            or evidence[key].checked_at is None
            or key in stale
        ]
        if "link" not in missing:
            try:
                url = urlsplit(product.product_url or "")
                valid_link = url.scheme == "https" and bool(url.hostname)
            except ValueError:
                valid_link = False
            if not valid_link:
                missing.append("link")
        if "total" not in missing:
            if product.actual_price is None:
                missing.append("total")
            elif request.max_total is not None and product.actual_price > request.max_total:
                prices = product.purchase_price
                if prices and any(
                    amount <= request.max_total for amount in prices.conditional_totals.values()
                ):
                    missing.append("promotion_eligibility")
                else:
                    rejected.append("budget")
        if rejected:
            excluded.append(
                ExcludedItem(title=product.title, reason="purchase:" + ",".join(rejected))
            )
        elif missing:
            pending.append(
                PurchaseCandidate(
                    product=product,
                    missing=missing,
                    stale=stale,
                    checks={
                        key: f"核对售后条款是否提供「{key.removeprefix('service:')}」"
                        if key.startswith("service:")
                        else _CHECKS[key]
                        for key in missing
                    },
                )
            )
        else:
            verified.append(product)
    verified.sort(
        key=lambda product: (
            product.actual_price or 0,
            -len(preferred(product)),
            stable_key(product),
        )
    )
    pending.sort(key=lambda item: (len(item.missing), stable_key(item.product)))
    choices = [
        PurchaseChoice(
            rank=rank,
            role="lowest_verified_price" if rank == 1 else "verified_alternative",
            total=product.actual_price or 0,
            matching_preferences=preferred(product),
        )
        for rank, product in enumerate(verified, 1)
    ]
    return verified, PurchaseResult(
        status="verified" if verified else "pending" if pending else "empty",
        pending=pending,
        choices=choices,
    )

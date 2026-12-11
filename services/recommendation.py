from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

from models.product import Product, ProductDetail
from models.recommendation import PurchaseEvidence, PurchaseRequirements
from models.result import ExcludedItem, PurchaseCandidate, PurchaseResult
from models.sku import SKU
from services.price_calculator import calculate_purchase_total, price_purchase_offer


def collect_purchase_evidence(
    product: Product, detail: ProductDetail, skus: list[SKU], request: PurchaseRequirements
) -> None:
    """只采用指定规格以及可追溯的详情证据。"""
    evidence = dict(detail.purchase_evidence)
    evidence.pop("total", None)
    evidence.pop("sku", None)
    evidence.pop("stock", None)
    if request.region is None or detail.specifications.get("delivery_region") != request.region:
        evidence.pop("delivery", None)
    if request.condition and detail.specifications.get("condition") != request.condition:
        evidence.pop("condition", None)
    if not set(request.service_tags).issubset(detail.service_tags):
        evidence.pop("service_tags", None)
    if product.product_id and detail.product_id:
        evidence["identity"] = PurchaseEvidence(
            status="confirmed" if product.product_id == detail.product_id else "rejected",
            source=detail.data_source,
            checked_at=detail.collected_at,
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
        delivery = evidence.get("delivery")
        if sku.price_verified and delivery and delivery.status == "confirmed":
            package_quantity = (
                1
                if request.unit is None
                else sku.quantity
                if detail.specifications.get("quantity_unit") == request.unit
                else None
            )
            package_price = Decimal(str(sku.price)) if sku.price is not None else None
            shipping = Decimal(str(detail.shipping)) if detail.shipping is not None else None
            total = calculate_purchase_total(
                package_price=package_price,
                shipping=shipping,
                requested_quantity=request.quantity,
                package_quantity=package_quantity,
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


def classify_purchase(
    products: list[Product], request: PurchaseRequirements, excluded: list[ExcludedItem]
) -> tuple[list[Product], PurchaseResult]:
    required = ["identity", "sku", "stock", "delivery", "link", "total"]
    if request.condition:
        required.append("condition")
    if request.service_tags:
        required.append("service_tags")

    verified: list[Product] = []
    pending: list[PurchaseCandidate] = []
    now = datetime.now(UTC)
    for product in products:
        evidence = product.purchase_evidence
        stale = [
            key
            for key in required
            if key in evidence
            and evidence[key].checked_at is not None
            and not 0
            <= (now - evidence[key].checked_at).total_seconds()
            <= request.evidence_max_age_seconds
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
            pending.append(PurchaseCandidate(product=product, missing=missing, stale=stale))
        else:
            verified.append(product)
    verified.sort(key=lambda product: product.actual_price or 0)
    return verified, PurchaseResult(
        status="verified" if verified else "pending" if pending else "empty", pending=pending
    )

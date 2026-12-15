from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from models.product import Product

_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)


def normalize_title(title: str) -> str:
    return _PUNCT.sub("", title.lower())


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if not parsed.netloc:
        return url.strip()
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}"


class Deduplicator:
    """按商品 ID、链接、标题指纹三级去重，避免重复采集与比价。"""

    def __init__(self, enabled: bool = True, exact_offers: bool = False) -> None:
        self.enabled = enabled
        self.exact_offers = exact_offers
        self._product_ids: set[str] = set()
        self._urls: set[str] = set()
        self._fingerprints: set[str] = set()
        self._titled_prices: list[tuple[str, float]] = []

    def add(self, product: Product) -> str | None:
        if not self.enabled:
            return None
        pid_key = f"{product.platform}:{product.product_id}" if product.product_id else None
        url_key = product.product_url
        if url_key and not self.exact_offers:
            url_key = normalize_url(url_key)
        fingerprint: str | None = self._fingerprint(product)
        if self.exact_offers:
            if not (pid_key or url_key):
                # 无编号无链接的卡片（京东常见）只能按标题与页面价区分报价；
                # 店铺名读不到时也必须判重，否则翻页重复的同一张卡片会被再次核价。
                parts = [fingerprint, product.shop_name, product.display_price]
                fingerprint = json.dumps(parts, ensure_ascii=False)
            else:
                fingerprint = None

        if pid_key and pid_key in self._product_ids:
            return "duplicate_product_id"
        if url_key and url_key in self._urls:
            return "duplicate_url"
        if fingerprint is not None and fingerprint in self._fingerprints:
            return "duplicate_fingerprint"
        if not self.exact_offers and self._title_variant(product):
            return "duplicate_title_variant"

        if pid_key:
            self._product_ids.add(pid_key)
        if url_key:
            self._urls.add(url_key)
        if fingerprint is not None:
            self._fingerprints.add(fingerprint)
        if not self.exact_offers and product.display_price is not None:
            self._titled_prices.append((normalize_title(product.title), product.display_price))
        return None

    def _title_variant(self, product: Product) -> bool:
        """OCR 标题在滚动时可能丢失首行；同价且标题互相包含时按重复处理。"""
        if product.display_price is None:
            return False
        normalized = normalize_title(product.title)
        if len(normalized) < 12:
            return False
        for title, price in self._titled_prices:
            if price != product.display_price:
                continue
            shorter, longer = sorted((normalized, title), key=len)
            if len(shorter) * 100 >= len(longer) * 60 and shorter in longer:
                return True
        return False

    def deduplicate(
        self, products: list[Product]
    ) -> tuple[list[Product], list[tuple[Product, str]]]:
        unique: list[Product] = []
        duplicates: list[tuple[Product, str]] = []
        for product in products:
            reason = self.add(product)
            if reason is None:
                unique.append(product)
            else:
                duplicates.append((product, reason))
        return unique, duplicates

    @staticmethod
    def _fingerprint(product: Product) -> str:
        specifications = json.dumps(
            product.specifications, ensure_ascii=False, sort_keys=True, default=str
        )
        raw = "|".join(
            [
                product.platform,
                normalize_title(product.title),
                (product.brand or "").lower(),
                specifications,
            ]
        )
        return raw

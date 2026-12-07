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

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._product_ids: set[str] = set()
        self._urls: set[str] = set()
        self._fingerprints: set[str] = set()

    def add(self, product: Product) -> str | None:
        if not self.enabled:
            return None
        pid_key = (
            f"{product.platform}:{product.product_id}" if product.product_id else None
        )
        url_key = normalize_url(product.product_url) if product.product_url else None
        fingerprint = self._fingerprint(product)

        if pid_key and pid_key in self._product_ids:
            return "duplicate_product_id"
        if url_key and url_key in self._urls:
            return "duplicate_url"
        if fingerprint in self._fingerprints:
            return "duplicate_fingerprint"

        if pid_key:
            self._product_ids.add(pid_key)
        if url_key:
            self._urls.add(url_key)
        self._fingerprints.add(fingerprint)
        return None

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

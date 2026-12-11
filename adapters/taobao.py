from __future__ import annotations

import re
from urllib.parse import urlsplit

from adapters.base import BaseShoppingAdapter
from core.adb import ActivityIntent
from core.device import DeviceError
from core.selector import Selector
from models.product import ProductDetail, now_cn
from models.recommendation import PurchaseEvidence
from services.product_parser import PlatformProfile, product_id_from_url

_POPUP_CLOSE = ["关闭", "跳过", "以后再说", "我知道了"]


class TaobaoAdapter(BaseShoppingAdapter):
    platform = "taobao"
    profile = PlatformProfile(
        platform="taobao",
        package_name="com.taobao.taobao",
        search_entry=(
            Selector(labels=("搜索栏",), clickable=True),
            Selector(resource_id="com.taobao.taobao:id/search_bar_wrapper", clickable=True),
            Selector(labels=("搜索",), clickable=True),
        ),
        search_confirm=Selector(labels=("搜索",), clickable=True),
        sku_entry=Selector(description_regex=r"^共\d+款$", clickable=True),
        share_button=Selector(description_contains="分享", clickable=True),
        popup_close_texts=_POPUP_CLOSE,
    )

    def _activity_product_id(self, intent: ActivityIntent | None) -> str | None:
        if (
            intent is None or intent.package != self.profile.package_name
            or not intent.activity.endswith((".TTDetailActivity", ".DetailActivity"))
            or not intent.uri
        ):
            return None
        # 淘宝内部详情 Intent 在真机上会记录 http；外部回验仍只打开 HTTPS。
        canonical = "https://" + intent.uri[7:] if intent.uri.startswith("http://") else intent.uri
        return product_id_from_url(self.platform, canonical)

    def _allowed_product_url(self, url: str | None) -> bool:
        if not url or len(url) > 2048 or any(char.isspace() for char in url):
            return False
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        if product_id_from_url(self.platform, url):
            return True
        return (
            parsed.scheme == "https"
            and parsed.netloc in {"e.tb.cn", "m.tb.cn"}
            and re.fullmatch(r"/(?:h\.)?[A-Za-z0-9_-]+/?", parsed.path) is not None
        )

    def get_purchase_detail(self) -> ProductDetail:
        detail = super().get_purchase_detail()
        original = self.device.foreground_intent()
        item_id = self._activity_product_id(original)
        if original is None or item_id is None:
            return detail
        if detail.product_id and detail.product_id != item_id:
            detail.purchase_evidence["identity"] = PurchaseEvidence(
                status="rejected", checked_at=now_cn(), reason="详情与前台商品 ID 冲突"
            )
            return detail
        detail.product_id = item_id
        if "link" in detail.purchase_evidence:
            return detail
        url = detail.product_url if self._allowed_product_url(detail.product_url) else None
        if url is None and detail.product_url is None:
            url = self.get_product_link()
        if url is None or not self._allowed_product_url(url):
            url = f"https://item.taobao.com/item.htm?id={item_id}"
        detail.product_url = url
        observed_id = self._reopen_product_link(url, original, item_id, detail.title)
        if observed_id is not None:
            detail.purchase_evidence["link"] = PurchaseEvidence(
                status="confirmed" if observed_id == item_id else "rejected",
                checked_at=now_cn(),
                reason="比较淘宝原详情和链接回跳详情的商品 ID",
            )
        return detail

    def _reopen_product_link(
        self, url: str, original: ActivityIntent, expected_id: str, original_title: str
    ) -> str | None:
        package = self.profile.package_name
        current = self.device.foreground_intent()
        if current is None or current.record != original.record:
            raise DeviceError("复制淘宝链接后未能确认仍在原详情页")
        try:
            if self.device.view_uri(package, url):
                for _ in range(6):
                    self._sleep(0.8)
                    current = self.device.foreground_intent()
                    if current is not None and current.record != original.record:
                        item_id = self._activity_product_id(current)
                        if item_id is not None:
                            tree = self.device.get_ui_tree()
                            self._assert_no_manual(tree)
                            detail = self.parser.parse_purchase_detail(tree)
                            if "link" in detail.purchase_evidence:
                                return None
                            if item_id == expected_id and detail.title != original_title:
                                continue
                            if detail.title:
                                return item_id
            return None
        finally:
            for _ in range(3):
                current = self.device.foreground_intent()
                if current is not None and current.record == original.record:
                    break
                if current is None or current.package != package:
                    raise DeviceError("淘宝链接回验后未能恢复原详情页")
                self.device.back()
                self._sleep(0.6)
            else:
                current = self.device.foreground_intent()
                if current is None or current.record != original.record:
                    raise DeviceError("淘宝链接回验后未能恢复原详情页")

from __future__ import annotations

import re
from urllib.error import HTTPError, URLError
from urllib.request import build_opener
from uuid import uuid4

from adapters.base import BaseShoppingAdapter
from core.device import DeviceError
from core.http_redirect import StopRedirect
from core.selector import Selector
from core.ui_tree import UiTree
from models.product import ProductDetail, now_cn
from models.recommendation import PurchaseEvidence
from models.sku import SKU
from services.product_parser import PlatformProfile, product_id_from_url
from services.sku_parser import gpu_board_brand

_PACKAGE = "com.xunmeng.pinduoduo"
_NATIVE_TITLE = Selector(
    resource_id=f"{_PACKAGE}:id/tv_title", class_name="android.view.ViewGroup", clickable=True,
)
_SHARE = Selector(resource_id=f"{_PACKAGE}:id/pdd", labels=("分享",), clickable=True)
_COPY = Selector(resource_id=f"{_PACKAGE}:id/pdd", text="复制链接")
_CANCEL_SHARE = Selector(resource_id=f"{_PACKAGE}:id/pdd", labels=("取消",), clickable=True)
_WARRANTY_BADGE = Selector(text="三包承诺", class_name="android.widget.TextView", clickable=True)
_CLOSE_TERMS = Selector(resource_id=f"{_PACKAGE}:id/pdd", labels=("关闭",), clickable=True)
_SHARE_URL = re.compile(
    r"https://mobile\.yangkeduo\.com/goods[12]?\.html\?ps=[A-Za-z0-9_%=-]{1,250}"
)
# 详情页底部规格栏把当前选项写成「已选：xxx」，只在全文唯一时才当作证据。
_SELECTED_OPTION = re.compile(r"已选(?:中)?\s*[：:]?\s*(?P<option>\S.*)")
_MODEL = re.compile(r"RTX\s*(\d{4})(?:\s*(Ti|SUPER))?", re.I)
_MEMORY = re.compile(r"(?<!\d)(\d{1,2})\s*GB?(?![A-Za-z0-9])", re.I)


def _selected_option(tree: UiTree) -> str | None:
    options = set()
    for node in tree.iter_nodes():
        if node.package != _PACKAGE:
            continue
        for text in (node.text, node.description):
            match = _SELECTED_OPTION.fullmatch((text or "").strip())
            if match and 4 <= len(match["option"].strip()) <= 60:
                options.add(match["option"].strip())
    return options.pop() if len(options) == 1 else None


def _shared_pdd_item_id(clipboard: str) -> str | None:
    ids = set()
    for url in set(re.findall(r"https://[^\s，。；、]+", clipboard)):
        item_id = product_id_from_url("pdd", url)
        if item_id is None and _SHARE_URL.fullmatch(url):
            try:
                with build_opener(StopRedirect()).open(url, timeout=4):
                    continue
            except HTTPError as exc:
                if exc.code in {301, 302, 303, 307, 308}:
                    item_id = product_id_from_url("pdd", exc.headers.get("Location"))
            except (URLError, TimeoutError):
                continue
        if item_id:
            ids.add(item_id)
    return ids.pop() if len(ids) == 1 else None


class PDDAdapter(BaseShoppingAdapter):
    platform = "pdd"
    profile = PlatformProfile(
        platform="pdd",
        package_name=_PACKAGE,
        search_entry=Selector(description="搜索"),
        search_confirm=Selector(text="搜索", clickable=True),
        # 拼多多列表控件树缺少价格数字，直接走 OCR 更可靠
        prefer_ocr=True,
        popup_close_texts=["关闭", "以后再说", "我知道了", "暂不"],
    )

    def get_purchase_detail(self) -> ProductDetail:
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        detail = self.parser.parse_purchase_detail(tree)
        # PDD repeats OCR-like excerpts on the page. Prefer the native full title.
        titles = {
            label.strip()
            for node in tree.find_all(_NATIVE_TITLE)
            for label in (node.text, node.description)
            if label.strip()
        }
        if len(titles) == 1:
            detail.title = titles.pop()
            group_offer = Selector(
                resource_id=f"{self.profile.package_name}:id/pdd",
                class_name="android.view.ViewGroup",
                clickable=True,
            )
            prices = {
                match.groups()
                for node in tree.find_all(group_offer)
                if any(child.text == "发起拼单" for child in tree.subtree(node.short_id))
                if (match := re.fullmatch(
                    r"(?:最后\s*(\d{1,6})\s*件\s*)?[¥￥]\s*(\d{1,7}(?:\.\d{1,2})?)",
                    node.description.strip(),
                ))
            }
            if len(prices) == 1:
                quantity, price = prices.pop()
                observed = {"price_label": "发起拼单", "prominent_price": f"¥{price}"}
                if quantity:
                    observed["stock_label"] = f"最后{quantity}件"
                detail.specifications["observed_sku_prices"] = observed
        if option := _selected_option(tree):
            observed = detail.specifications.get("observed_sku_prices")
            if isinstance(observed, dict):
                observed["selected_sku"] = option
            else:
                detail.specifications["observed_sku_prices"] = {"selected_sku": option}
        return detail

    def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
        detail = self.get_purchase_detail()
        if self.device.get_ui_tree(refresh=False).find(_NATIVE_TITLE) is None:
            return detail, []
        self._verify_product_link(detail)
        if warranty := self._read_warranty_terms():
            detail.specifications["observed_store_terms"] = {"product_warranty_policy": warranty}
        return detail, self.get_purchase_skus()

    def get_purchase_skus(self) -> list[SKU]:
        return self._purchase_skus_from_detail(self.get_purchase_detail())

    def _purchase_skus_from_detail(self, detail: ProductDetail) -> list[SKU]:
        """只把唯一一条已选规格当作证据，读不出单型号单显存时保持待确认。"""
        observed = detail.specifications.get("observed_sku_prices", {})
        label = observed.get("selected_sku") if isinstance(observed, dict) else None
        if not isinstance(label, str):
            return super().get_purchase_skus()
        models = list(_MODEL.finditer(label))
        memory = {value.upper() for value in _MEMORY.findall(label)}
        if len(models) != 1 or len(memory) != 1 or re.search(r"[/／]\s*\d{4}", label):
            return super().get_purchase_skus()
        number, variant = models[0][1], models[0][2]
        attributes = {
            "型号": f"RTX {number}" + (f" {variant.upper()}" if variant else ""),
            "显存": f"{memory.pop()}GB",
        }
        if brand := gpu_board_brand(label):
            attributes["品牌"] = brand
        # 拼团展示价不是无条件售价，价格留待页面普通售价或结算页核实。
        return [SKU(sku_id=label, attributes=attributes, selected=True)]

    def _read_warranty_terms(self) -> str | None:
        tree = self.device.get_ui_tree()
        badges = [node for node in tree.find_all(_WARRANTY_BADGE) if node.package == _PACKAGE]
        if len(badges) != 1 or tree.find(_NATIVE_TITLE) is None:
            return None
        self.device.click_node(badges[0].short_id, page_version=tree.page_version)
        close = self.device.wait_for(_CLOSE_TERMS, timeout=2)
        if close is None or self.device.current_package() != _PACKAGE:
            return None
        tree = self.device.get_ui_tree(refresh=False)
        try:
            terms = {
                node.text.strip() for node in tree.iter_nodes()
                if node.resource_id == f"{_PACKAGE}:id/pdd"
                and node.text.startswith("在三包保障期内")
                and "按规定享受退货、换货、维修服务" in node.text
                and len(node.text) <= 150
            }
            return terms.pop() if len(terms) == 1 else None
        finally:
            self.device.click_node(close.short_id, page_version=tree.page_version)

    def _verify_product_link(self, detail: ProductDetail) -> None:
        original = self.device.foreground_intent()
        if original is None or original.package != _PACKAGE or not original.activity.endswith(
            ".NewPageActivity"
        ):
            return
        item_id = self._copy_item_id()
        if item_id is None:
            return
        canonical = f"https://mobile.yangkeduo.com/goods.html?goods_id={item_id}"
        detail.product_url = canonical
        try:
            if not self.device.view_uri(_PACKAGE, canonical):
                return
            for _ in range(5):
                self._sleep(0.6)
                current = self.device.foreground_intent()
                if not current or current.package != _PACKAGE or current.record == original.record:
                    continue
                reopened = self.get_purchase_detail()
                if reopened.title != detail.title:
                    continue
                observed = self._copy_item_id()
                if observed:
                    status = "confirmed" if observed == item_id else "rejected"
                    detail.purchase_evidence["link"] = PurchaseEvidence(
                        status=status, source="accessibility", checked_at=now_cn(),
                        reason="独立比较拼多多回跳前后复制并解析出的商品编号",
                    )
                    if status == "confirmed":
                        detail.product_id = item_id
                    return
        finally:
            for _ in range(4):
                current = self.device.foreground_intent()
                if current and current.record == original.record:
                    break
                if not current or current.package != _PACKAGE:
                    raise DeviceError("拼多多链接核验后未恢复原商品详情")
                self.device.back()
                self._sleep(0.5)
            else:
                current = self.device.foreground_intent()
                if not current or current.record != original.record:
                    raise DeviceError("拼多多链接核验后未恢复原商品详情")

    def _copy_item_id(self) -> str | None:
        tree = self.device.get_ui_tree()
        share = tree.find(_SHARE)
        if (
            share is None or tree.find(_NATIVE_TITLE) is None
            or self.device.current_package() != _PACKAGE
        ):
            return None
        previous = self.device.clipboard_text()
        marker = uuid4().hex
        if not self.device.set_clipboard_text(marker):
            return None
        copied = None
        try:
            if self.device.clipboard_text() != marker:
                return None
            self.device.click_node(share.short_id, page_version=tree.page_version)
            copy = self.device.wait_for(_COPY, timeout=3)
            if copy is None or self.device.current_package() != _PACKAGE:
                return None
            tree = self.device.get_ui_tree(refresh=False)
            self.device.click_node(copy.short_id, page_version=tree.page_version)
            for _ in range(4):
                self._sleep(0.4)
                copied = self.device.clipboard_text()
                if copied and copied != marker:
                    return _shared_pdd_item_id(copied)
            return None
        finally:
            current = self.device.clipboard_text()
            if current == marker or (copied is not None and current == copied != previous):
                self.device.set_clipboard_text(previous or "")
            if self.device.current_package() == _PACKAGE:
                tree = self.device.get_ui_tree()
                cancel = tree.find(_CANCEL_SHARE) if tree.find(_COPY) else None
                if cancel:
                    self.device.click_node(cancel.short_id, page_version=tree.page_version)

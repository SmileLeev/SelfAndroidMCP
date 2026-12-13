from __future__ import annotations

import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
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
from services.product_parser import PlatformProfile
from services.sku_parser import gpu_board_brand

_SELECTED_MEMORY = re.compile(r"(?<!\d)(\d{1,2})\s*GB?(?![A-Za-z0-9])", re.I)
_MODEL = re.compile(r"RTX\s*(\d{4})(?:\s*(Ti|SUPER))?", re.I)
_DETAIL_ACTIVITY = "com.bytedance.android.shopping.anchorv4.containers.ProductDetailActivity"
_SHARE = Selector(labels=("分享",), clickable=True)
_COPY = Selector(labels=("复制链接",), clickable=True)
_SHORT_LINK = re.compile(r"https://v\.douyin\.com/[A-Za-z0-9_-]{1,80}/?")
_HARDWARE_KEYS = {"型号", "显存容量", "显卡尺寸", "建议电源功率", "散热风扇"}


def _hardware_parameters(tree: UiTree, package: str) -> dict[str, str]:
    fields: dict[str, set[str]] = {}
    for node in tree.iter_nodes():
        if (
            node.package != package or node.class_name != "android.widget.TextView"
            or node.text not in _HARDWARE_KEYS
        ):
            continue
        parent = tree.get(node.parent or "")
        if parent is None or parent.class_name != "android.view.ViewGroup":
            continue
        values = {
            child.text.strip() for child in tree.subtree(parent.short_id)
            if child is not node and child.class_name == "android.widget.TextView"
            and child.text.strip() and child.text not in _HARDWARE_KEYS
            and len(child.text) <= 45
        }
        if len(values) == 1:
            fields.setdefault(node.text, set()).update(values)
    result = {key: values.pop() for key, values in fields.items() if len(values) == 1}
    return result if {"型号", "显存容量"} <= result.keys() else {}


def _douyin_shared_offer(text: str) -> tuple[str, str] | None:
    links = {
        link for link in re.findall(r"https://[^\s，。；、]+", text) if _SHORT_LINK.fullmatch(link)
    }
    if len(links) != 1:
        return None
    link = links.pop()
    try:
        with build_opener(StopRedirect()).open(link, timeout=4):
            return None
    except HTTPError as exc:
        if exc.code not in {301, 302, 303, 307, 308}:
            return None
        try:
            redirect = urlsplit(exc.headers.get("Location", ""))
        except ValueError:
            return None
        if (
            redirect.scheme != "https" or redirect.netloc != "haohuo.jinritemai.com"
            or redirect.path != "/ecommerce/trade/detail/index.html"
        ):
            return None
        ids = parse_qs(redirect.query).get("id", [])
        if len(ids) == 1 and re.fullmatch(r"[0-9]{1,30}", ids[0]):
            return link, ids[0]
    except (URLError, TimeoutError):
        return None
    return None


def resolve_douyin_product_url(url: str) -> tuple[str, str] | None:
    if _SHORT_LINK.fullmatch(url) is None:
        return None
    return _douyin_shared_offer(url)


class DouyinAdapter(BaseShoppingAdapter):
    platform = "douyin"
    profile = PlatformProfile(
        platform="douyin",
        package_name="com.ss.android.ugc.aweme",
        search_steps=(Selector(labels=("商城，按钮", "已选中，商城，按钮"), clickable=True),),
        search_entry=Selector(description="搜索", clickable=True),
        search_confirm=Selector(text="搜索"),
        result_tab=Selector(text="商品"),
        popup_close_texts=["关闭", "以后再说", "我知道了", "跳过"],
    )

    def search(self, keyword: str) -> bool:
        for _ in range(3):
            current = self.device.foreground_intent()
            if (
                current is None or current.package != self.profile.package_name
                or current.activity != _DETAIL_ACTIVITY
            ):
                break
            self._assert_no_manual(self.device.get_ui_tree())
            self.back_to_list()
        return super().search(keyword)

    def wait_for_purchase_route(self) -> None:
        for _ in range(6):
            current = self.device.foreground_intent()
            if (
                current is not None and current.package == self.profile.package_name
                and current.activity == _DETAIL_ACTIVITY
            ):
                return
            self._sleep(0.6)
        raise DeviceError("抖音分享短链尚未打开原生商品详情")

    def get_purchase_detail(self) -> ProductDetail:
        detail = super().get_purchase_detail()
        foreground = self.device.foreground_intent()
        if (
            foreground is None or foreground.package != self.profile.package_name
            or foreground.activity != _DETAIL_ACTIVITY
        ):
            return detail
        selected = self._selected_labels()
        tree = self.device.get_ui_tree(refresh=False)
        hardware = _hardware_parameters(tree, self.profile.package_name)
        if not selected:
            try:
                self.device.scroll("up", scale=0.85)
                self._sleep(0.5)
                selected = self._selected_labels()
                if not hardware:
                    tree = self.device.get_ui_tree(refresh=False)
                    hardware = _hardware_parameters(tree, self.profile.package_name)
            finally:
                current = self.device.foreground_intent()
                if current is not None and current.record == foreground.record:
                    self.device.scroll("down", scale=0.85)
        if hardware:
            detail.specifications["observed_hardware_specs"] = hardware
        if len(selected) == 1:
            label = selected.pop()
            detail.specifications["observed_sku_prices"] = {"selected_sku": label}
            sizes = set(_SELECTED_MEMORY.findall(label))
            if len(sizes) > 1:
                detail.purchase_evidence["sku"] = PurchaseEvidence(
                    status="rejected", source="accessibility", checked_at=detail.collected_at,
                    reason="抖音商城已选规格行同时标注多个不同的显存容量",
                )
            option_brand = gpu_board_brand(re.split("[：:]", label, maxsplit=1)[1])
            title_brand = gpu_board_brand(detail.title)
            if option_brand and title_brand and option_brand != title_brand:
                detail.purchase_evidence["identity"] = PurchaseEvidence(
                    status="rejected", source="accessibility", checked_at=detail.collected_at,
                    reason=f"详情标题为{title_brand}，已选规格标注为{option_brand}",
                )
        return detail

    def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
        detail = self.get_purchase_detail()
        if any(e.status == "rejected" for e in detail.purchase_evidence.values()):
            return detail, []
        self._verify_offer_link(detail)
        observed = detail.specifications.get("observed_sku_prices", {})
        label = observed.get("selected_sku", "")
        models = list(_MODEL.finditer(label))
        sizes = set(_SELECTED_MEMORY.findall(label))
        if len(models) != 1 or len(sizes) != 1 or re.search(r"[/／]\s*\d{4}", label):
            return detail, super().get_purchase_skus()
        match = models[0]
        model = f"RTX {match[1]}" + (f" {match[2].upper()}" if match[2] else "")
        attributes = {"型号": model, "显存": f"{sizes.pop()}GB"}
        if brand := gpu_board_brand(re.split("[：:]", label, maxsplit=1)[1]):
            attributes["品牌"] = brand
        return detail, [SKU(
            sku_id=label, attributes=attributes, selected=True,
        )]

    def _verify_offer_link(self, detail: ProductDetail) -> None:
        package = self.profile.package_name
        original = self.device.foreground_intent()
        if original is None or original.package != package or original.activity != _DETAIL_ACTIVITY:
            return
        shared = self._copy_shared_offer()
        if shared is None:
            return
        link, expected = shared
        detail.product_url = link
        try:
            if not self.device.view_uri(package, link):
                return
            for _ in range(5):
                self._sleep(0.65)
                current = self.device.foreground_intent()
                if (
                    current is None or current.package != package
                    or current.activity != _DETAIL_ACTIVITY or current.record == original.record
                ):
                    continue
                self._assert_no_manual(self.device.get_ui_tree())
                reopened = self._copy_shared_offer()
                if reopened is None:
                    continue
                matches = reopened[1] == expected
                detail.purchase_evidence["link"] = PurchaseEvidence(
                    status="confirmed" if matches else "rejected",
                    source="accessibility", checked_at=now_cn(),
                    reason="比较抖音短链回跳前后独立复制并解析出的商品编号",
                )
                if matches:
                    detail.product_id = expected
                return
        finally:
            for _ in range(4):
                current = self.device.foreground_intent()
                if current is not None and current.record == original.record:
                    break
                if current is None or current.package != package:
                    raise DeviceError("抖音链接回验后未恢复原商品详情")
                self.device.back()
                self._sleep(0.5)
            else:
                current = self.device.foreground_intent()
                if current is None or current.record != original.record:
                    raise DeviceError("抖音链接回验后未恢复原商品详情")

    def _copy_shared_offer(self) -> tuple[str, str] | None:
        package = self.profile.package_name
        tree = self.device.get_ui_tree()
        share = tree.find(_SHARE)
        if share is None and self.device.current_package() == package:
            self.device.scroll("up", scale=0.9)
            self._sleep(0.6)
            tree = self.device.get_ui_tree()
            share = tree.find(_SHARE)
        if share is None or share.package != package or self.device.current_package() != package:
            return None
        old = self.device.clipboard_text()
        marker = uuid4().hex
        if not self.device.set_clipboard_text(marker):
            return None
        copied = None
        try:
            if self.device.clipboard_text() != marker:
                return None
            self.device.click_node(share.short_id, page_version=tree.page_version)
            copy = self.device.wait_for(_COPY, timeout=3)
            if copy is None or copy.package != package or self.device.current_package() != package:
                return None
            tree = self.device.get_ui_tree(refresh=False)
            self.device.click_node(copy.short_id, page_version=tree.page_version)
            for _ in range(5):
                self._sleep(0.4)
                copied = self.device.clipboard_text()
                if copied and copied != marker:
                    return _douyin_shared_offer(copied)
            return None
        finally:
            current = self.device.clipboard_text()
            if current == marker or (copied is not None and current == copied != old):
                self.device.set_clipboard_text(old or "")

    def _selected_labels(self) -> set[str]:
        tree = self.device.get_ui_tree()
        self._assert_no_manual(tree)
        return {
            label.strip() for node in tree.iter_nodes()
            if node.package == self.profile.package_name
            and node.class_name == "android.widget.TextView"
            for label in (node.text, node.description)
            if re.match(r"^已选[：:]", label) and _MODEL.search(label)
        }

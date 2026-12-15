from __future__ import annotations

import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener
from uuid import uuid4
from xml.etree import ElementTree

from adapters.base import BaseShoppingAdapter
from core.device import DeviceError
from core.http_redirect import StopRedirect
from core.selector import Selector
from core.ui_tree import UiNode, UiTree
from models.product import ProductDetail, now_cn
from models.recommendation import PurchaseEvidence
from models.sku import SKU
from services.product_parser import PlatformProfile, product_id_from_url
from services.recommendation import region_in_address, region_text

_POPUP_CLOSE = ["关闭", "跳过", "以后再说", "我知道了"]
_SHARE = Selector(resource_id="com.jd.lib.productdetail.feature:id/bgy", description="分享")
_COPY_LINK = Selector(resource_id="com.jingdong.app.mall:id/dx", text="复制链接")
_DELIVERY_ROW = Selector(resource_id="com.jd.lib.productdetail.feature:id/aoc")
_DETAIL_TITLE = Selector(resource_id="com.jd.lib.productdetail.feature:id/cj")
_ADDRESS_ACTIVITY = "com.jingdong.common.ui.activity.JDWebAddressActivity"
_PUDONG = re.compile(r"上海(?:市)?[\s·，,]*浦东新区")
_JD_DETAIL_PREFIX = "com.jd.lib.productdetail.feature:id/"
_SERVICE_BADGE = Selector(text="免费上门退换", class_name="android.widget.TextView")
_SERVICE_SHEET = Selector(resource_id="com.jd.lib.productdetail.feature:id/brx", text="安心保障")
_WARRANTY = Selector(resource_id="com.jd.lib.productdetail.feature:id/bqi", text="三年质保")
_SERVICE_TERM = Selector(resource_id="com.jd.lib.productdetail.feature:id/bq6")
_JD_PRICE = r"[¥￥]\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?"
# 「满99包邮」「满59元免基础运费」是有条件免邮，不能按零运费核价。
_CONDITIONAL_SHIPPING = re.compile(
    r"(?:满|限时|新客|首单)[^，,、；;｜|]{0,12}(?:包邮|免(?:基础)?运费|免邮)"
)


def _money_value(text: str) -> float:
    """去掉货币符号与千位分隔符，兼容「¥2,699.00」这类页面金额。"""
    return float(re.sub(r"[,，]", "", text).lstrip("¥￥").strip())


def _three_year_warranty(tree: UiTree) -> str | None:
    if tree.find(_SERVICE_SHEET) is None:
        return None
    terms = set()
    for label in tree.find_all(_WARRANTY):
        heading = tree.get(label.parent or "")
        row = tree.get(heading.parent or "") if heading else None
        if row is not None:
            terms.update(
                node.text.strip() for node in tree.subtree(row.short_id)
                if _SERVICE_TERM.matches(node) and node.text.strip()
            )
    if len(terms) != 1:
        return None
    clause = terms.pop()
    if re.fullmatch(r"签收后的\s*3\s*年内[，,]因商品质量问题可享受维修服务[。]?", clause):
        return clause
    return None


def _jd_alternate_price_fields(tree: UiTree) -> dict[str, str]:
    quotes = tree.find_all(Selector(resource_id=_JD_DETAIL_PREFIX + "so"))
    if len(quotes) != 1:
        return {}
    group = tree.subtree(quotes[0].short_id)
    labels = {
        node.text.strip() for node in group
        if node.resource_id == _JD_DETAIL_PREFIX + "t0" and node.text.strip()
    }
    amounts = {
        node.text.strip() for node in group
        if node.resource_id == _JD_DETAIL_PREFIX + "sv"
        and re.fullmatch(_JD_PRICE, node.text.strip())
    }
    if len(labels) != 1 or len(amounts) != 1:
        return {}
    fields = {"price_label": labels.pop(), "prominent_price": amounts.pop()}
    section = tree.get(quotes[0].parent or "")
    if section and section.resource_id == _JD_DETAIL_PREFIX + "sl":
        references = {
            child.text.strip()
            for node in tree.subtree(section.short_id)
            if node.resource_id == _JD_DETAIL_PREFIX + "se"
            for child in tree.subtree(node.short_id)
            if re.fullmatch(_JD_PRICE, child.text.strip())
        }
        if len(references) == 1:
            fields["reference_price"] = references.pop()
    return fields


_REGION_STEP = re.compile(r"[^\s\d，,。、:：;；()（）]{1,8}?(?:省|自治区|市|区|县|旗)")
# 地区里不会出现街道写法；出现时说明把门牌一并读进了地区。
_STREET_MARKERS = re.compile(r"(?:路|街|巷|弄|号|幢|栋|镇|乡|村|楼|室)")


def _region_chain(head: str) -> str | None:
    """地址行开头连续的行政区划；没有分隔符时（浙江省杭州市西湖区文三路88号）逐级读出。"""
    compact = "".join(head.split())
    end = 0
    for match in _REGION_STEP.finditer(compact):
        if match.start() != end:
            break
        end = match.end()
    return region_text(compact[:end]) if end else None


def _delivery_region(text: str) -> str | None:
    """配送行开头的省市/区县部分；后面的地址与状态不算地区。"""
    head = re.split(r"[，,；;｜|]", text, maxsplit=1)[0].strip()
    head = re.sub(r"\s*(?:有货|现货|无货|缺货|不配送).*$", "", head).strip()
    match = re.match(r"^(.{2,}(?:省|自治区|市|区|县|旗))(?=[\s，,；;｜|]|$)", head)
    if match is not None and _STREET_MARKERS.search(match[1]) is None:
        return region_text(match[1])
    # 地区与街道之间没有分隔符（或地址本身以「3区」这类写法结尾）时，按区划名逐级读出地区。
    return _region_chain(head)


def _checked_address_has_stock(xml: str | None, requested: str) -> bool:
    if not xml:
        return False
    try:
        nodes = [
            node.attrib for node in ElementTree.fromstring(xml).iter("node")
            if node.get("package") == "com.jingdong.app.mall"
        ]
    except ElementTree.ParseError:
        return False
    labels = [node.get("text") or node.get("content-desc", "") for node in nodes]
    if "选择地址" not in labels:
        return False
    # Address rows span the list. Auxiliary radio controls under them are narrower.
    radios = []
    for node, label in zip(nodes, labels, strict=True):
        if node.get("class") != "android.widget.RadioButton":
            continue
        bounds = re.fullmatch(r"\[(\d+),\d+\]\[(\d+),\d+\]", node.get("bounds", ""))
        if bounds:
            radios.append((int(bounds[2]) - int(bounds[1]), node.get("checked"), label))
    row_width = max((width for width, _, _ in radios), default=0)
    addresses = [label for width, checked, label in radios
                 if width == row_width and checked == "true"]
    if len(addresses) != 1 or not region_in_address(requested, addresses[0]):
        return False
    banners = {
        label for node, label in zip(nodes, labels, strict=True)
        if node.get("class") == "android.widget.TextView"
        and re.match(r"^(?:现货|有货|无货|缺货|不配送)[，,。\s]", label)
    }
    return len(banners) == 1 and bool(
        re.fullmatch(r"(?:现货|有货)[，,\s].*预计.*送达[。\s]*", next(iter(banners)))
    )


def _canonical_jd_link(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if (parsed.scheme, parsed.netloc) == ("https", "3.cn") and re.fullmatch(
        r"/[A-Za-z0-9_-]{1,60}", parsed.path
    ):
        url = f"https://3.cn{parsed.path}"
        try:
            with build_opener(StopRedirect()).open(url, timeout=4):
                return None
        except HTTPError as exc:
            if exc.code not in {301, 302, 303, 307, 308}:
                return None
            url = exc.headers.get("Location", "")
        except (URLError, TimeoutError):
            return None
    product_id = product_id_from_url("jd", url)
    if product_id is None:
        return None
    if product_id.isdigit():
        return f"https://item.jd.com/{product_id}.html"
    return "https://item.jd.com" + urlsplit(url).path


class JDAdapter(BaseShoppingAdapter):
    platform = "jd"
    profile = PlatformProfile(
        platform="jd",
        package_name="com.jingdong.app.mall",
        search_entry=Selector(description="搜索栏", clickable=True),
        popup_close_texts=_POPUP_CLOSE,
    )

    def search(self, keyword: str) -> bool:
        current = self.device.foreground_intent()
        if (
            current is not None and current.package == self.profile.package_name
            and current.activity == "com.jd.lib.ttt.page.TTTMultiPageActivity"
        ):
            self.device.back()
            self._sleep(0.6)
        return super().search(keyword)

    def back_to_list(self) -> None:
        current = self.device.foreground_intent()
        if (
            current is not None and current.package == self.profile.package_name
            and current.activity in {
                "com.jd.lib.search.view.Activity.ProductListActivity",
                "com.jd.lib.search.view.Activity.SearchActivity",
            }
        ):
            return
        super().back_to_list()

    def _submit_search(self, keyword: str) -> None:
        editor = self.profile.search_input.model_copy(update={"text": keyword})
        if self.device.wait_for(editor, timeout=3) is None:
            raise DeviceError("京东搜索框未回显指定关键词")
        self._assert_foreground()
        self.device.press_enter()
        for _ in range(5):
            self._sleep(0.5)
            self._assert_foreground()
            foreground = self.device.foreground_intent()
            if foreground is not None and not foreground.activity.endswith(".ProductListActivity"):
                continue
            tree = self.device.get_ui_tree()
            self._assert_no_manual(tree)
            if tree.find(Selector(text=keyword, class_name="android.widget.TextView")):
                return
        raise DeviceError("京东未显示指定关键词的商品结果页")

    def get_purchase_detail(self) -> ProductDetail:
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        detail = self.parser.parse_purchase_detail(tree)
        titles = {
            label.strip() for node in tree.find_all(_DETAIL_TITLE)
            for label in (node.text, node.description) if label.strip()
        }
        if len(titles) == 1:
            detail.title = titles.pop()
        fields: dict[str, str] = {}
        for suffix, key in (("a9o", "selected_sku"), ("ae5", "prominent_price"),
                            ("ae9", "price_label"), ("aec", "reference_price"),
                            ("a5x", "shipping_notice"), ("b60", "stock_label")):
            values = {
                text.strip() for node in tree.iter_nodes() for text in (node.text, node.description)
                if node.resource_id == f"com.jd.lib.productdetail.feature:id/{suffix}"
                and text.strip() and (key != "selected_sku" or text.strip().startswith("已选中"))
            }
            if len(values) == 1:
                fields[key] = values.pop()
        if fields.get("selected_sku", "").startswith("已选中"):
            alternate = _jd_alternate_price_fields(tree)
            quote_keys = {"price_label", "prominent_price"}
            if alternate and quote_keys.isdisjoint(fields):
                fields.update(alternate)
            elif alternate and any(
                key in fields and fields[key] != alternate[key] for key in quote_keys
            ):
                for key in quote_keys:
                    fields.pop(key, None)
            trade_in = set()
            for offer in tree.find_all(Selector(
                resource_id="com.jd.lib.productdetail.feature:id/bco",
            )):
                parent = tree.get(offer.parent) if offer.parent else None
                if (
                    parent and parent.resource_id == "com.jd.lib.productdetail.feature:id/bcx"
                    and any(
                        node.resource_id == "com.jd.lib.productdetail.feature:id/bcy"
                        and node.text == "以旧换新" for node in tree.subtree(parent.short_id)
                    )
                ):
                    for label in (offer.text.strip(), offer.description.strip()):
                        if re.fullmatch(r"预估仅需" + _JD_PRICE, label):
                            trade_in.add(label)
            if len(trade_in) == 1:
                fields["trade_in_estimate"] = trade_in.pop()
            if fields.get("shipping_notice") not in {"包邮", "免运费"}:
                fields.pop("shipping_notice", None)
            if fields.get("stock_label") not in {"有货", "现货", "无货", "缺货", "售罄"}:
                fields.pop("stock_label", None)
            detail.specifications["observed_sku_prices"] = fields
        delivery = {
            label.strip() for node in tree.iter_nodes()
            if node.resource_id == "com.jd.lib.productdetail.feature:id/b5p"
            for label in (node.text, node.description) if label.strip()
        }
        if len(delivery) == 1:
            text = delivery.pop()
            # Only the city/district and status are evidence; never retain the address.
            requested = self.purchase_region
            observed = _delivery_region(text)
            head = re.split(r"[，,；;｜|]", text, maxsplit=1)[0].strip()
            if requested:
                matched = bool(head) and region_in_address(requested, head)
                region = observed or (requested if matched else None)
                if region:
                    # 页面显示的地区即使与请求不同也保留，供调用方说明两个地区。
                    detail.specifications["delivery_region"] = region
            else:
                matched = bool(observed and _PUDONG.search(observed))
                region = observed if matched else None
                if region:
                    detail.specifications["delivery_region"] = region
            if matched:
                unavailable = any(word in text for word in ("无货", "缺货", "不配送"))
                # Standalone promo banners can be unbound. Use only this delivery row.
                fees = set()
                for part in re.split(r"(?<!\d)[，,](?!\d)|[；;｜|\n]", text):
                    part = part.strip()
                    if part in {"包邮", "免运费"}:
                        fees.add(0.0)
                    elif amount := re.fullmatch(
                        r"(?:运费|配送费)[：:]?\s*[¥￥]?\s*"
                        r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)元?",
                        part,
                    ):
                        fees.add(_money_value(amount[1]))
                conditional = None if unavailable else _CONDITIONAL_SHIPPING.search(text)
                # 配送行写明包邮、运费或免邮条件时，运费本身就是该地区的证据；
                # 库存由详情页的库存字段单独核实，这里不再要求同一行写「有货」。
                stated = (
                    unavailable
                    or any(word in text for word in ("有货", "现货"))
                    or bool(fees)
                    or conditional is not None
                )
                if stated:
                    detail.shipping = None
                    if not unavailable and len(fees) == 1:
                        detail.shipping = fees.pop()
                        conditional = None
                    if conditional is not None:
                        # 有条件免邮不是零运费：地区已核对，运费仍取决于是否满足该条件。
                        # 条件原文留给核价按本次订单金额或件数判定是否已满足。
                        detail.specifications["delivery_condition"] = conditional[0]
                        detail.purchase_evidence["delivery"] = PurchaseEvidence(
                            status="unknown", source="accessibility",
                            checked_at=detail.collected_at,
                            reason=(
                                f"页面配送信息写「{conditional[0]}」，属有条件免邮；"
                                f"页面地区已匹配{region}，需确认所选规格与件数是否满足该条件"
                            ),
                        )
                    else:
                        detail.purchase_evidence["delivery"] = PurchaseEvidence(
                            status="rejected" if unavailable else "confirmed",
                            source="accessibility", checked_at=detail.collected_at,
                        )
        return detail

    def get_purchase_skus(self) -> list[SKU]:
        return self._purchase_skus_from_detail(self.get_purchase_detail())

    def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
        detail = self._wait_for_purchase_detail()
        skus = self._purchase_skus_from_detail(detail)
        delivery = detail.purchase_evidence.get("delivery")
        selected = [sku for sku in skus if sku.selected is True]
        observed = detail.specifications.get("observed_sku_prices", {})
        if (
            delivery is None and len(selected) == 1 and selected[0].available is not False
            and observed.get("selected_sku") == f"已选中{selected[0].sku_id}"
            and (region := self._read_region_delivery(observed["selected_sku"]))
        ):
            selected[0].available = True
            detail.specifications["delivery_region"] = region
            detail.purchase_evidence["delivery"] = PurchaseEvidence(
                status="confirmed", source="accessibility", checked_at=now_cn(),
                reason=f"京东地址弹层当前选中{region}地址，并显示现货和预计送达",
            )
        if skus and (delivery is None or delivery.status != "rejected"):
            if len(selected) == 1 and observed.get("selected_sku") == f"已选中{selected[0].sku_id}":
                self._read_warranty(detail)
            if link := self._copy_offer_link():
                detail.product_url = link
                self._verify_offer_link(detail, skus)
        return detail, skus

    def _read_warranty(self, detail: ProductDetail) -> None:
        original = self.device.foreground_intent()
        if (
            original is None or original.package != self.profile.package_name
            or not original.activity.endswith(".ProductDetailActivity")
        ):
            return
        tree = self.device.get_ui_tree()
        scrolled = tree.find(_SERVICE_BADGE) is None
        if scrolled:
            self.device.scroll("up", scale=0.9)
            self._sleep(0.5)
            tree = self.device.get_ui_tree()
        clause = None
        opened = False
        try:
            badge = tree.find(_SERVICE_BADGE)
            parent = tree.get(badge.parent or "") if badge else None
            panel = tree.get(parent.parent or "") if parent else None
            if (
                badge is None or panel is None
                or panel.resource_id != "com.jingdong.app.mall:id/a0k"
            ):
                return
            self.device.click_node(badge.short_id, page_version=tree.page_version)
            opened = self.device.wait_for(_SERVICE_SHEET, timeout=2) is not None
            if opened:
                clause = _three_year_warranty(self.device.get_ui_tree(refresh=False))
        finally:
            current = self.device.foreground_intent()
            if current is None or current.record != original.record:
                raise DeviceError("京东售后核验离开了商品详情页")
            if opened:
                self.device.back()
                self._sleep(0.5)
                if self.device.get_ui_tree().find(_SERVICE_SHEET) is not None:
                    raise DeviceError("京东售后核验后未关闭服务弹层")
            if scrolled:
                self.device.scroll("down", scale=0.9)
                self._sleep(0.5)
        if clause:
            selected = detail.specifications["observed_sku_prices"]["selected_sku"]
            current = self.get_purchase_detail().specifications.get("observed_sku_prices", {})
            if current.get("selected_sku") == selected:
                detail.service_tags.append("三年质保")
                detail.purchase_evidence["service:三年质保"] = PurchaseEvidence(
                    status="confirmed", source="accessibility", checked_at=now_cn(), reason=clause,
                )

    def _wait_for_purchase_detail(self) -> ProductDetail:
        for _ in range(5):
            foreground = self.device.foreground_intent()
            if foreground is not None and foreground.package != self.profile.package_name:
                raise DeviceError("京东商品详情核验时，京东已离开前台")
            detail = self.get_purchase_detail()
            tree = self.device.get_ui_tree(refresh=False)
            if foreground is None or (
                foreground.activity.endswith(".ProductDetailActivity")
                and (tree.find(_DETAIL_TITLE)
                     or detail.specifications.get("observed_sku_prices", {}).get("selected_sku"))
            ):
                return detail
            self._sleep(0.5)
        raise DeviceError("京东商品详情尚未加载，无法读取报价证据")

    def _read_region_delivery(self, selected_label: str) -> str | None:
        requested = self.purchase_region
        if not requested:
            return None
        original = self.device.foreground_intent()
        if (
            original is None or original.package != self.profile.package_name
            or not original.activity.endswith(".ProductDetailActivity")
        ):
            return None
        tree = self.device.get_ui_tree()
        row = tree.find(_DELIVERY_ROW)
        scrolled = row is None
        if row is None:
            self.device.scroll("up", scale=0.9)
            self._sleep(0.5)
            tree = self.device.get_ui_tree()
            row = tree.find(_DELIVERY_ROW)
        if row is None:
            self.device.scroll("down", scale=0.9)
            return None
        self.device.click_node(row.short_id, page_version=tree.page_version)
        found = False
        try:
            for _ in range(4):
                self._sleep(0.5)
                current = self.device.foreground_intent()
                if current is None or current.package != original.package:
                    raise DeviceError("京东配送核验离开了商品页面")
                if current.activity == _ADDRESS_ACTIVITY:
                    found = _checked_address_has_stock(
                        self.device.get_ui_tree().raw_xml, requested
                    )
                    if found:
                        break
                elif current.record != original.record:
                    raise DeviceError("京东配送核验打开了未知页面")
        finally:
            current = self.device.foreground_intent()
            if (
                current and current.package == original.package
                and current.activity == _ADDRESS_ACTIVITY
            ):
                self.device.back()
                for _ in range(4):
                    self._sleep(0.5)
                    current = self.device.foreground_intent()
                    if current and current.record == original.record:
                        break
                else:
                    raise DeviceError("京东配送核验后未恢复原详情页")
            if scrolled and current and current.record == original.record:
                self.device.scroll("down", scale=0.9)
                self._sleep(0.5)
        if not found:
            return None
        detail = self.get_purchase_detail()
        prices = detail.specifications.get("observed_sku_prices", {})
        if prices.get("selected_sku") != selected_label:
            return None
        return detail.specifications.get("delivery_region") or requested

    def _verify_offer_link(self, detail: ProductDetail, skus: list[SKU]) -> None:
        url = detail.product_url
        expected = product_id_from_url(self.platform, url)
        if not url or not expected or not expected.isdigit():
            return
        original = self.device.foreground_intent()
        if original is None or not original.activity.endswith(".ProductDetailActivity"):
            return
        canonical = f"https://item.jd.com/{expected}.html"
        try:
            if not self.device.view_uri(self.profile.package_name, canonical):
                return
            for _ in range(5):
                self._sleep(0.7)
                current = self.device.foreground_intent()
                if current is None or current.record == original.record:
                    continue
                if current.package != original.package or not current.activity.endswith(
                    ".ProductDetailActivity"
                ):
                    continue
                reopened = self.get_purchase_detail()
                observed = product_id_from_url(self.platform, self._copy_offer_link())
                if observed and observed != expected:
                    detail.purchase_evidence["link"] = PurchaseEvidence(
                        status="rejected", checked_at=now_cn(), reason="回跳后的京东商品编号不同",
                    )
                elif observed and [sku.sku_id for sku in skus] == [
                    sku.sku_id for sku in self._purchase_skus_from_detail(reopened)
                ]:
                    detail.product_id = expected
                    detail.purchase_evidence["link"] = PurchaseEvidence(
                        status="confirmed", checked_at=now_cn(),
                        reason="回跳后重新复制的京东商品编号和选中规格一致",
                    )
                return
        finally:
            for _ in range(4):
                current = self.device.foreground_intent()
                if current and current.record == original.record:
                    break
                if not current or current.package != original.package:
                    raise DeviceError("京东链接回验后未恢复原详情页")
                self.device.back()
                self._sleep(0.5)
            else:
                current = self.device.foreground_intent()
                if not current or current.record != original.record:
                    raise DeviceError("京东链接回验后未恢复原详情页")

    def _copy_offer_link(self) -> str | None:
        tree = self.device.get_ui_tree()
        share = tree.find(_SHARE)
        if share is None or self.device.current_package() != self.profile.package_name:
            return None
        previous = self.device.clipboard_text()
        marker = f"quote-check-{uuid4().hex}"
        marked = self.device.set_clipboard_text(marker) and self.device.clipboard_text() == marker
        captured = None
        try:
            captured = self._copy_offer_text(share, marker if marked else previous)
            if captured:
                for url in re.findall(r"https://[^\s，。；;、]+", captured):
                    if link := _canonical_jd_link(url):
                        return link
            return None
        finally:
            if marked and self.device.clipboard_text() in (marker, captured):
                self.device.set_clipboard_text(previous or "")

    def _copy_offer_text(self, share: UiNode, previous: str | None) -> str | None:
        # JD's top bar reports a bounds rectangle that includes the status bar.
        x, _ = share.center
        y = share.bounds.top + share.bounds.height * 2 // 3
        self.device.click_point(x, y)
        copy = self.device.wait_for(_COPY_LINK, timeout=2)
        if copy is None:
            return None
        tree = self.device.get_ui_tree(refresh=False)
        self.device.click_node(copy.short_id, page_version=tree.page_version)
        for _ in range(4):
            self._sleep(0.3)
            clipboard = self.device.clipboard_text()
            if clipboard and clipboard != previous:
                return clipboard
        return None

    def _purchase_skus_from_detail(self, detail: ProductDetail) -> list[SKU]:
        observed = detail.specifications.get("observed_sku_prices", {})
        label = observed.get("selected_sku", "").removeprefix("已选中")
        models = re.findall(r"RTX\s*(\d{4})\s*(Ti|SUPER)?", label, re.I)
        memory = re.findall(r"(?<!\d)(\d{1,2})\s*GB?\b", label, re.I | re.ASCII)
        if len(models) != 1 or len(memory) != 1 or re.search(r"[/／]\s*\d{4}", label):
            return super().get_purchase_skus()
        number, variant = models[0]
        model = f"RTX {number}" + (f" {variant.upper()}" if variant else "")
        price_text = observed.get("prominent_price", "")
        # An advertised checkout, membership or new-customer price is not an unconditional price.
        price = None
        if observed.get("price_label") == "京东价" and re.fullmatch(
            _JD_PRICE, price_text
        ):
            price = _money_value(price_text)
        availability = {"有货": True, "现货": True, "无货": False, "缺货": False, "售罄": False}
        return [SKU(
            sku_id=label, attributes={"型号": model, "显存": f"{memory[0]}GB"}, selected=True,
            price=price, price_verified=price is not None,
            available=availability.get(observed.get("stock_label")),
        )]

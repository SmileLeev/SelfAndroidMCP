from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable

from core.device import DeviceController, DeviceError
from core.recovery import MANUAL_KEYWORDS
from core.safety import find_forbidden_action
from core.selector import Selector
from core.ui_tree import UiTree
from models.product import Product, ProductDetail
from models.result import PriceResult
from models.sku import SKU
from perception.pipeline import PerceptionLevel, PerceptionPipeline
from services.price_calculator import calculate_actual_price
from services.product_parser import PlatformProfile, ProductParser, product_id_from_url
from services.sku_parser import SkuParser

logger = logging.getLogger(__name__)


class BaseShoppingAdapter:
    """平台适配器基类：统一接口，平台子类只声明差异配置。"""

    platform: str
    profile: PlatformProfile

    def __init__(
        self,
        device: DeviceController,
        parser: ProductParser | None = None,
        sku_parser: SkuParser | None = None,
        perception: PerceptionPipeline | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not getattr(self, "platform", "") or not hasattr(self, "profile"):
            raise ValueError("adapter must define platform and profile")
        self.device = device
        self.parser = parser or ProductParser(self.profile)
        self.sku_parser = sku_parser or SkuParser(self.profile)
        self.perception = perception
        self._sleep = sleep
        self.purchase_region: str | None = None
        self.purchase_sku: dict[str, str] = {}

    def set_purchase_region(self, region: str | None) -> None:
        """核价前记录目标收货地区；适配器只用它核对页面上的实际地址。"""
        self.purchase_region = region

    def set_purchase_sku(self, sku: dict[str, str] | None) -> None:
        """核价前记录目标规格；支持的平台可在页面默认选中别的规格时改选。"""
        self.purchase_sku = dict(sku or {})

    # ---------- 生命周期 ----------
    def launch(self) -> bool:
        self.device.launch_app(self.profile.package_name)
        self._sleep(1.0)
        self._assert_foreground()
        self._dismiss_popups()
        return True

    def _assert_foreground(self) -> None:
        current = self.device.current_package()
        if current is not None and current != self.profile.package_name:
            raise DeviceError(f"{self.platform}: 目标 App 未在前台，当前包名为 {current}")

    def search(self, keyword: str) -> bool:
        self._assert_foreground()
        def click_current(node_id: str) -> None:
            tree = self.device.get_ui_tree(refresh=False)
            self.device.click_node(node_id, page_version=tree.page_version)

        # 部分平台需要先切换到商城等入口页，再进行搜索
        for step in self.profile.search_steps:
            step_node = self.device.wait_for(step, timeout=3)
            if step_node is not None:
                click_current(step_node.short_id)
                self._sleep(0.9)

        input_node = None
        for attempt in range(4):
            input_node = self.device.wait_for(
                (self.profile.search_input, *self.profile.search_entry), timeout=2.5
            )
            if input_node is not None:
                break
            if attempt < 2:
                # 结果页滚动后顶部搜索栏会收起，先回到页面顶部
                self.device.scroll("down")
                self._sleep(0.6)
            else:
                # 上一次任务可能停在详情页，退回首页后重试
                self.device.back()
                self._sleep(0.8)
        if input_node is None:
            raise DeviceError(f"{self.platform}: search input not found")
        if not self.profile.search_input.matches(input_node):
            click_current(input_node.short_id)
            input_node = self.device.wait_for(self.profile.search_input, timeout=8)
        if input_node is None:
            raise DeviceError(f"{self.platform}: search input not found")
        click_current(input_node.short_id)
        self.device.input_text(keyword, replace=True)

        self._submit_search(keyword)
        self._sleep(0.8)
        self._dismiss_popups()
        # 抖音等平台默认落在「综合」标签，切换到商品标签才能拿到商品卡片
        if self.profile.result_tab is not None:
            tab = self.device.wait_for(self.profile.result_tab, timeout=3)
            if tab is not None:
                click_current(tab.short_id)
                self._sleep(1.2)
                self._dismiss_popups()
        return True

    def _submit_search(self, keyword: str) -> None:
        if self.profile.search_confirm is not None:
            confirm = self.device.wait_for(self.profile.search_confirm, timeout=5)
            if confirm is not None and not self.profile.search_input.matches(confirm):
                tree = self.device.get_ui_tree(refresh=False)
                self.device.click_node(confirm.short_id, page_version=tree.page_version)

    def has_search_results(self, keyword: str) -> bool:
        return False

    def apply_filters(self, filters: dict) -> None:
        # 平台筛选控件差异较大，默认由业务层在本地完成确定性筛选
        logger.debug("%s: filters applied locally: %s", self.platform, filters)

    # ---------- 商品读取 ----------
    def get_product_list(self) -> list[Product]:
        self._assert_foreground()
        if self.perception is not None:
            result = self.perception.collect_products()
            if result.manual_required and not result.products:
                detail = "；".join(result.reasons[-2:]) or "感知降级失败"
                raise DeviceError(f"{self.platform}: 需要人工接管：{detail}")
            if result.level is not PerceptionLevel.ACCESSIBILITY:
                logger.info("%s: perception degraded to %s", self.platform, result.level.value)
            return result.products
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        products, notes = self.parser.parse_list(tree)
        for note in notes:
            logger.debug("%s: %s", self.platform, note)
        return products

    def open_product(self, product_ref: str | None) -> bool:
        if not product_ref:
            raise DeviceError(f"{self.platform}: product ref missing, cannot open product")
        if product_ref.startswith("ocr:"):
            try:
                x_text, y_text = product_ref[4:].split(",", 1)
                self.device.click_point(int(x_text), int(y_text))
            except ValueError as exc:
                raise DeviceError(f"{self.platform}: invalid ocr ref {product_ref}") from exc
        else:
            self.device.click_node(product_ref)
        self._sleep(0.8)
        return True

    def open_purchase_product(self, product: Product) -> bool:
        """从当前屏幕重新定位报价，只点击唯一匹配的卡片。"""
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        if product.data_source == "ocr" and self.perception is not None:
            if self.device.current_package() != self.profile.package_name:
                return False
            visible = self.perception.locate_ocr_products(self.device.screenshot())
        else:
            visible, _ = self.parser.parse_list(tree)
        expected = product.product_id or product_id_from_url(self.platform, product.product_url)
        matches = []
        for candidate in visible:
            observed = candidate.product_id or product_id_from_url(
                self.platform, candidate.product_url
            )
            if expected:
                same = expected == observed
            else:
                same = (candidate.title, candidate.shop_name, candidate.display_price) == (
                    product.title, product.shop_name, product.display_price
                )
            if same:
                matches.append(candidate)
        if len(matches) != 1:
            return False
        ref = matches[0].source_ref
        if ref is None:
            return False
        if ref.startswith("ocr:"):
            point = re.fullmatch(r"ocr:(\d+),(\d+)", ref)
            size = self.device.screen_size
            if point is None or size is None or find_forbidden_action(matches[0].title):
                return False
            x, y = map(int, point.groups())
            if not (0 < x < size[0] and 0 < y < size[1]):
                return False
            if any(
                n.bounds.left <= x < n.bounds.right and n.bounds.top <= y < n.bounds.bottom
                and find_forbidden_action(f"{n.text} {n.description}")
                for n in tree.iter_nodes()
            ):
                return False
            self.device.click_point(x, y)
        else:
            self.device.click_node(ref, page_version=tree.page_version)
        self._sleep(0.8)
        return True

    def get_product_detail(self) -> ProductDetail:
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        return self.parser.parse_detail(tree)

    def get_purchase_detail(self) -> ProductDetail:
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        return self.parser.parse_purchase_detail(tree)

    def get_skus(self) -> list[SKU]:
        return self._read_skus(strict=False)

    def get_purchase_skus(self) -> list[SKU]:
        return self._read_skus(strict=True)

    def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
        return self.get_purchase_detail(), self.get_purchase_skus()

    def _read_skus(self, *, strict: bool) -> list[SKU]:
        opened = self._open_sku_panel()
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        try:
            return self._parse_skus(tree, strict=strict)
        finally:
            if opened:
                self.device.back()
                self._sleep(0.8)

    def _parse_skus(self, tree: UiTree, *, strict: bool) -> list[SKU]:
        price = (
            self.parser.extract_purchase_sku_price(tree)
            if strict else self.parser.extract_first_price(tree)
        )
        skus, notes = self.sku_parser.parse(tree, price=price, strict=strict)
        if not strict and not skus and self.perception is not None:
            lines, error = self.perception.ocr.extract(self.device.screenshot())
            if error is None:
                skus, ocr_notes = self.sku_parser.parse_text_lines(lines, price=price)
                notes.extend(ocr_notes)
        for note in notes:
            logger.debug("%s: %s", self.platform, note)
        return skus

    def _open_sku_panel(self) -> bool:
        """规格面板常为自绘弹层，先点开入口，内容再按控件树或 OCR 读取。"""
        if self.profile.sku_entry is None:
            return False
        for _ in range(2):
            node = self.device.wait_for(self.profile.sku_entry, timeout=2)
            if node is None:
                return False
            self.device.click_node(node.short_id)
            self._sleep(1.2)
            # 面板打开后入口控件会消失，以此确认点击生效
            if self.device.get_ui_tree(refresh=True).find(self.profile.sku_entry) is None:
                return True
            self._sleep(0.6)
        return False

    def get_actual_price(self, sku: SKU, shipping: float | None = None) -> PriceResult:
        promotion = sku.promotion
        return calculate_actual_price(
            display_price=sku.price,
            sku_price=sku.price,
            coupon=promotion.coupon if promotion else None,
            conditional_discount=promotion.conditional_discount if promotion else None,
            member_price=promotion.member_price if promotion else None,
            shipping=shipping,
            quantity=sku.quantity,
        )

    def get_product_link(self) -> str | None:
        tree = self.device.get_ui_tree(refresh=True)
        self._assert_no_manual(tree)
        url = self.parser.find_product_url(tree)
        if url or self.perception is None or self.profile.share_button is None:
            return url
        for _ in range(2):
            share = self.device.wait_for(self.profile.share_button, timeout=3)
            if share is None:
                return None
            self.device.click_node(share.short_id)
            self._sleep(1.2)
            try:
                lines, error = self.perception.ocr.extract(self.device.screenshot())
                if error is not None:
                    logger.debug("%s: link OCR unavailable: %s", self.platform, error)
                    return None
                target = next(
                    (line for line in lines if self.profile.copy_link_text in line.text), None
                )
                if target is None or not target.bounds or len(target.bounds) != 4:
                    continue
                x = (int(target.bounds[0]) + int(target.bounds[2])) // 2
                y = (int(target.bounds[1]) + int(target.bounds[3])) // 2
                previous = self.device.clipboard_text()
                self.device.click_point(x, y)
                for _ in range(5):
                    self._sleep(0.4)
                    value = self.device.clipboard_text()
                    if not value or value == previous:
                        continue
                    match = re.search(r"https?://\S+", value)
                    if match:
                        return match.group(0).rstrip("，。；;、")
                return None
            finally:
                self.device.back()
                self._sleep(0.8)
        return None

    def scroll_next(self) -> bool:
        # 复用上一次读取的控件树作为翻页前快照，减少一次 uiautomator dump
        before = self.device.get_ui_tree(refresh=False).fingerprint
        before_shot = self._screenshot_digest() if self.perception is not None else None
        self.device.scroll("up")
        self._sleep(0.8)
        after = self.device.get_ui_tree(refresh=True)
        if before != after.fingerprint:
            return True
        if before_shot is not None:
            digest = self._screenshot_digest()
            return digest is not None and digest != before_shot
        return False

    def _screenshot_digest(self) -> str | None:
        try:
            return hashlib.md5(self.device.screenshot()).hexdigest()
        except Exception:  # noqa: BLE001 - 截图失败时退回控件树指纹
            return None

    def back_to_list(self) -> None:
        self._assert_foreground()
        self.device.back()
        # 返回后缓存里仍是详情页控件树；不失效会让下一次翻页把刚扫过的列表页当成新页。
        self.device.invalidate()
        self._sleep(0.8)

    def _assert_no_manual(self, tree: UiTree) -> None:
        for node in tree.iter_nodes():
            content = f"{node.text} {node.description}"
            if any(keyword in content for keyword in MANUAL_KEYWORDS):
                raise DeviceError(
                    f"{self.platform}: 检测到验证码或安全验证，需要人工接管"
                )

    def _dismiss_popups(self) -> None:
        """启动/搜索后按关闭控件处理广告与活动弹窗，失败不影响主流程。"""
        try:
            self.recover()
        except DeviceError as exc:
            logger.debug("%s: popup handling skipped: %s", self.platform, exc)

    def recover(self) -> None:
        """按明确的关闭控件处理广告及普通弹窗，不盲目返回。"""
        tree = self.device.get_ui_tree(refresh=True)
        closed = 0
        for text in self.profile.popup_close_texts:
            matches = tree.find_all(Selector(text=text, clickable=True))
            if matches:
                self.device.click_node(matches[0].short_id)
                closed += 1
                tree = self.device.get_ui_tree(refresh=True)
        if closed:
            logger.info("%s: closed %s popup(s)", self.platform, closed)
        current = self.device.current_package()
        if current and current != self.profile.package_name:
            logger.info("%s: app not foreground (%s), relaunching", self.platform, current)
            self.device.launch_app(self.profile.package_name)
            self._sleep(1.0)
        self.device.invalidate()

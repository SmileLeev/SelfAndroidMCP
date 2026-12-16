from __future__ import annotations

import random
import re
import time
from decimal import Decimal, InvalidOperation
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from adapters.base import BaseShoppingAdapter
from core.adb import ActivityIntent
from core.device import DeviceError
from core.recovery import ErrorKind, classify_error
from core.safety import find_forbidden_action
from core.selector import Selector
from core.ui_tree import UiTree
from models.product import Product, ProductDetail, now_cn
from models.recommendation import PurchaseEvidence, sku_option_matches
from models.sku import SKU
from perception.ocr import OcrText
from services.product_parser import PlatformProfile, product_id_from_url
from services.recommendation import region_covers, region_text, sku_attributes_match
from services.sku_parser import gpu_board_brand

_POPUP_CLOSE = ["关闭", "跳过", "以后再说", "我知道了"]
_GPU = re.compile(
    r"RTX\s*(\d{4})\s*(Ti|SUPER)?[\s-]*(?:[A-Z]{1,3}[\s-]*)?(\d{1,2})\s*GB?(?![A-Za-z0-9])",
    re.I,
)
_CAPACITY = re.compile(r"(?<!\d)(\d{1,2})\s*GB?(?![A-Za-z0-9])", re.I)
_GPU_MODEL = re.compile(r"RTX\s*(\d{4})(?:\s*(Ti|SUPER))?", re.I)
_MONEY = re.compile(
    r"[¥￥]\s*(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,7}(?:\.\d{1,2})?)"
)
_SUBSIDY_PRICE = re.compile(r"平台(?:加补|补贴)后\s*" + _MONEY.pattern)
# 「券后¥2639」是领券后的条件价，没有资格证据时只能作为页面观测值。
_COUPON_PRICE = re.compile(r"券后(?:价)?\s*" + _MONEY.pattern)
_REFERENCE_PRICE = re.compile(r"[|｜一—-]?\s*优惠前\s*" + _MONEY.pattern)
# 「¥2639起」是多规格面板的起价，只有所选行自己写着同一金额时才算该规格成交价。
_STARTING_PRICE = re.compile(_MONEY.pattern + r"\s*起(?:价|售)?")
_TAOBAO_DELIVERY = re.compile(
    # 无条件免运费与「包邮」同一口径；「满99包邮」这类有条件免邮不在此列。
    r"[\s|｜](?:(?P<free>包邮|免运费)"
    r"|(?:运费|快递费)\s*[：:]?\s*[¥￥]?\s*(?P<amount>\d{1,4}(?:\.\d{1,2})?))"
    r"\s*[，,、;；]?\s*预计[^\n]{1,18}(?:发货|送达)\s*$"
)
_TAOBAO_CONDITIONAL_DELIVERY = re.compile(
    # 「满99包邮」「满99元免运费」是有条件免邮，不能按零运费核价，但页面地区仍可核对。
    r"[\s|｜](?P<conditional>(?:满|限时|新客|首单)[^，,、;；|｜\s]{0,12}"
    r"(?:包邮|免(?:基础)?运费|免邮))"
    r"\s*[，,、;；]?\s*预计[^\n]{1,18}(?:发货|送达)\s*$"
)
_CONDITIONAL_PRICE = re.compile(r"券|会员|补贴|新人|预估|到手|定金|尾款|拼团|限购|起购|低至")
# 同一会话已回跳核对过的商品链接可复用，不必为每个候选重复打开外部链接。
_LINK_CACHE_TTL = 900.0
# 打开链接、点开弹层前的随机停顿区间，避免固定节奏的连续操作。
_NAV_PAUSE = (0.3, 0.8)


def _standard_item_link(uri: str | None, item_id: str) -> str | None:
    """前台详情由标准商品链接直接打开时返回标准链接，否则返回 None。

    只认 HTTPS：verifyPrice 外部打开的就是这种链接；站内卡片进入详情时记录的
    http 链接仍按原流程回跳一次，取得独立的链接证据。
    """
    if not uri:
        return None
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc != "item.taobao.com":
        return None
    if parsed.path != "/item.htm" or parse_qs(parsed.query).get("id") != [item_id]:
        return None
    return f"https://item.taobao.com/item.htm?id={item_id}"


def _money_key(value: str | Decimal) -> Decimal | None:
    """带千位分隔符的金额按同一数字比较，「¥2,639」与「2639」是同一报价。"""
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(value.replace(",", "").strip())
    except (AttributeError, InvalidOperation):
        return None


def _delivery_banner(label: str) -> tuple[str, float | None, str | None] | None:
    """配送摘要里的街道、包邮/运费，以及「满99包邮」这类有条件免邮的页面原文。"""
    terms = _TAOBAO_DELIVERY.search(label)
    conditional = None if terms is not None else _TAOBAO_CONDITIONAL_DELIVERY.search(label)
    match = terms if terms is not None else conditional
    if match is None:
        return None
    summary = label[:match.start()].strip().lstrip("◎")
    # Vision may render the same ellipsis and separator as "⋯1" or ".|".
    # 门牌常带楼座字母、连字符与「#」，这些字符不能截断街道摘要。
    prefix = re.match(
        r"^([\u4e00-\u9fff0-9A-Za-z\s·#\-－–—]{8,})\s*[⋯….|｜]", summary
    )
    if prefix is None:
        return None
    street = "".join(prefix[1].split())
    if len(street) < 8:
        return None
    if conditional is not None:
        # 有条件免邮不是零运费，把页面原文留给核价时说明该条件。
        return street, None, conditional["conditional"]
    amount = terms["amount"]
    return street, 0.0 if amount is None else float(amount), None


def _delivery_terms(label: str) -> tuple[str, float | None] | None:
    """配送摘要里的街道，以及包邮（0）或页面写明的运费金额。"""
    banner = _delivery_banner(label)
    if banner is None or banner[2] is not None:
        return None
    return banner[0], banner[1]


def _delivery_street(label: str) -> str | None:
    terms = _delivery_terms(label)
    return terms[0] if terms else None


_REGION_TOKEN = re.compile(r"[^\s\d，,。.、:：;；()（）]{2,8}?(?:省|自治区|市|区|县|旗)")


def _region_prefix(text: str) -> str | None:
    """街道前的省市/区县，如「张三 138… 上海市 浦东新区」里的行政区划。"""
    matches = list(_REGION_TOKEN.finditer(text))
    if not matches:
        return None
    end = matches[0].end()
    for match in matches[1:]:
        # 相邻行政区划之间只允许空白与分隔符，遇到「（近城市广场）」这类说明就停。
        if text[end:match.start()].strip(" \u3000·-—|") != "":
            break
        end = match.end()
    return region_text(text[matches[0].start():end])


def _address_region(lines: list[OcrText], street: str) -> str | None:
    """地址弹层里与配送摘要同一街道的唯一地址行，返回该地址的省市/区县。"""
    headings = [line for line in lines if line.bounds and line.text.strip()
                in {"收货地址", "选择收货地址", "选择地址"}]
    if len(headings) != 1:
        return None
    rows = [line for line in lines if line.bounds and line.bounds[1] > headings[0].bounds[3]]
    matches = [line for line in rows if street in "".join(line.text.split())]
    if len(matches) != 1:
        return None
    matched = matches[0]
    compact = "".join(matched.text.split())
    street_at = compact.find(street)
    # 地址行没有换行时，省市/区县与街道写在同一行、就在街道前面。
    if street_at > 0 and (region := _region_prefix(compact[:street_at])) is not None:
        return region
    street_box = matched.bounds
    row_height = street_box[3] - street_box[1]
    preceding = [
        line for line in rows if 0 <= street_box[1] - line.bounds[3] <= row_height
        and abs(line.bounds[0] - street_box[0]) <= 20
    ]
    if len(preceding) != 1:
        return None
    region = " ".join(preceding[0].text.split())
    return region_text(region)


def _orange_pixel(red: int, green: int, blue: int) -> bool:
    return red >= 180 and 40 <= green <= 155 and blue <= 95 and red - green >= 75


_IN_STOCK = re.compile(r"有货|现货(?:速发|发货|直发)?")
_STOCK_LABEL = re.compile(
    r"有货|现货(?:速发|发货|直发)?|缺货|无货|售罄|(?:已)?售完|暂时缺货"
)
_STOCK_COUNT = re.compile(
    r"库存\s*[：:]?\s*(\d{1,6})\s*(?:件|个|台|张|套|只|条|块|盒|瓶)?"
)
# 面板只给低库存提示时引用原话，由采购复核项说明还差哪些证据。
_STOCK_HINT = re.compile(
    r"(?:即将售[罄完]|库存(?:紧张|告急|不足)|仅剩少量|数量有限|所剩不多"
    r"|仅剩|只剩|还剩|剩余|最后|余量|仅余)"
    r"[\s，,、:：]*"
    r"(?:最后|还剩|剩余|仅剩|余)*"
    r"[\s，,、:：]*"
    r"(?:\d{1,6}\s*"
    r"(?:件|个|台|张|套|只|条|块|盒|瓶|包|箱|袋|提|卷|板|排|副|筒|捆)?"
    r")?"
    r"(?:[\s，,、:：]*(?:库存|余量))?"
)
_SUBSIDY_LABEL = re.compile(r"平台(?:加补|补贴)后")
_COUPON_LABEL = re.compile(r"券后(?:价)?")
_REFERENCE_LABEL = re.compile(r"(?:优惠前|原价|划线价)(?:参考价)?")


def _panel_stock(header: list[OcrText]) -> tuple[bool | None, int | None]:
    """面板顶部所选规格的库存：有货/现货、缺货类标签，以及「库存5件」的件数。"""
    labels = {line.text.strip() for line in header if _STOCK_LABEL.fullmatch(line.text.strip())}
    counts = {
        int(match[1]) for line in header
        if (match := _STOCK_COUNT.fullmatch(line.text.strip()))
    }
    available = None
    if len(labels) == 1:
        available = bool(_IN_STOCK.fullmatch(labels.pop()))
    count = counts.pop() if len(counts) == 1 else None
    if available is None and count is not None:
        available = count > 0
    return available, count


def _stock_hint(header: list[OcrText]) -> str | None:
    """面板顶部唯一的库存紧张提示原话，如「即将售罄」「仅剩3件」。"""
    hints = {
        line.text.strip() for line in header
        if _STOCK_HINT.fullmatch(line.text.strip())
    }
    return hints.pop() if len(hints) == 1 else None


def _struck_through(image, bounds: tuple[int, int, int, int]) -> bool:
    """划线价：数字中间被一条横线整行贯穿，普通售价没有这条线。"""
    left, top, right, bottom = bounds
    if right - left < 20 or bottom - top < 10:
        return False
    crop = image.crop((left, top, right, bottom))
    pixels = crop.load()
    width, height = crop.size
    colors = crop.getcolors(maxcolors=width * height) or []
    if not colors:
        return False
    # 笔画相对面板底色判断，浅灰底不会让整行都被当成删除线。
    paper = min(max(colors, key=lambda item: item[0])[1])
    for y in range(height // 4, height * 3 // 4):
        run = longest = 0
        for x in range(width):
            if min(pixels[x, y]) <= paper - 40:
                run += 1
                longest = max(longest, run)
            else:
                run = 0
        if longest >= width * 0.7:
            return True
    return False


def _row_quote(lines: list[OcrText], label: OcrText) -> str | None:
    """标签右侧同一行的唯一裸金额，如「优惠前」旁边的「¥4789」。"""
    bounds = label.bounds
    if bounds is None:
        return None
    left, top, right, bottom = bounds
    height = max(bottom - top, 1)
    quotes = [
        line for line in lines if line.bounds and line is not label
        and 0 <= line.bounds[0] - right <= 3 * height
        and abs(line.bounds[1] - top) <= height * 0.6
        and _MONEY.fullmatch(line.text.strip())
    ]
    return quotes[0].text.strip() if len(quotes) == 1 else None


def _panel_quote(image, header: list[OcrText]) -> tuple[Decimal, bool] | None:
    """面板顶部的成交价及其是否为普通售价；划线价与「优惠前」金额只是参考价。"""
    quotes: dict[Decimal, OcrText] = {}
    roles: dict[Decimal, str] = {}
    conditional: dict[Decimal, str] = {}
    for line in header:
        text = line.text.strip()
        if match := _MONEY.fullmatch(text):
            quotes[_money_key(match[1])] = line
        elif match := _STARTING_PRICE.fullmatch(text):
            quotes[_money_key(match[1])] = line
        elif match := _SUBSIDY_PRICE.fullmatch(text):
            roles[_money_key(match[1])] = "subsidy"
        elif match := _COUPON_PRICE.fullmatch(text):
            conditional[_money_key(match[1])] = "券后"
        elif match := _REFERENCE_PRICE.fullmatch(text):
            roles[_money_key(match[1])] = "reference"
    for label in header:
        text = label.text.strip().rstrip("：:")
        role = (
            "subsidy" if _SUBSIDY_LABEL.fullmatch(text)
            else "reference" if _REFERENCE_LABEL.fullmatch(text) else None
        )
        quote = _row_quote(header, label)
        amount = _MONEY.search(quote)[1] if quote else None
        if amount is None:
            continue
        if role is not None:
            roles[_money_key(amount)] = role
        elif _COUPON_LABEL.fullmatch(text):
            conditional[_money_key(amount)] = text
    for amount, line in quotes.items():
        if amount not in roles and line.bounds and _struck_through(image, line.bounds):
            roles[amount] = "reference"
    candidates = (set(quotes) | {amount for amount, role in roles.items() if role == "subsidy"}) - {
        amount for amount, role in roles.items() if role == "reference"
    }
    if len(candidates) == 1:
        amount = candidates.pop()
        return amount, roles.get(amount) != "subsidy"
    if not candidates and len(conditional) == 1:
        # 面板只有券后价时保留该金额，但它是条件价，不能当普通售价核出可下单建议。
        return next(iter(conditional)), False
    return None


def _conditional_label(header: list[OcrText], amount: Decimal | None) -> str | None:
    """面板给该金额加条件说明的原文标签，如「平台加补后」「券后」。"""
    if amount is None:
        return None
    for line in header:
        text = line.text.strip()
        for pattern, labels in ((_SUBSIDY_PRICE, _SUBSIDY_LABEL), (_COUPON_PRICE, _COUPON_LABEL)):
            if (match := pattern.fullmatch(text)) and _money_key(match[1]) == amount:
                return labels.match(text)[0]
    for label in header:
        text = label.text.strip().rstrip("：:")
        if _SUBSIDY_LABEL.fullmatch(text) or _COUPON_LABEL.fullmatch(text):
            quote = _row_quote(header, label)
            if quote is not None and _money_key(_MONEY.search(quote)[1]) == amount:
                return text
    return None


def _panel_references(header: list[OcrText]) -> dict[str, str]:
    """面板里被标成「优惠前」「原价」的金额；标签与金额同行或拆成两段都算参考价。"""
    found = {
        match[1]: "优惠前" for line in header
        if (match := _REFERENCE_PRICE.fullmatch(line.text.strip()))
    }
    for label in header:
        text = label.text.strip().rstrip("：:")
        if not _REFERENCE_LABEL.fullmatch(text):
            continue
        quote = _row_quote(header, label)
        if quote is not None:
            found.setdefault(_MONEY.search(quote)[1], text)
    return found


def _visual_outlined_sku(
    image, lines: list[OcrText], header: list[OcrText], top: int, amount: str | Decimal,
    *, unconditional: bool,
) -> SKU | None:
    """描边选中的规格行；价格与型号分成两段 OCR 行时，库存与普通价仍按面板核对。"""
    available, stock_count = _panel_stock(header)
    footer = [line.text.strip() for line in lines if line.bounds
              and line.bounds[1] >= image.height * 0.8]
    options = []
    for item in lines:
        if not item.bounds or item.bounds[1] <= top:
            continue
        models = list(_GPU_MODEL.finditer(item.text))
        sizes = _CAPACITY.findall(item.text)
        if len(models) != 1 or len(sizes) != 1 or re.search(r"[/／]\s*\d{4}", item.text):
            continue
        left, y1, right, y2 = item.bounds
        height = y2 - y1
        if height <= 0:
            continue
        prices = [
            line for line in lines if line.bounds
            and -height * 0.25 <= line.bounds[0] - right <= height
            and min(line.bounds[3], y2) - max(line.bounds[1], y1) >= height * 0.65
            and (match := _MONEY.fullmatch(line.text.strip()))
            and _money_key(match[1]) == _money_key(amount)
        ]
        if len(prices) != 1:
            continue
        # The selected row has an uninterrupted orange outline above and below the text.
        right = prices[0].bounds[2]
        if not 0 <= left < right <= image.width:
            continue
        x_values = range(left, right, 4)
        if len(x_values) < 10:
            continue
        borders = [
            y for y in range(max(0, y1 - height), min(image.height, y2 + height))
            if sum(_orange_pixel(*image.getpixel((x, y))) for x in x_values) >= .75 * len(x_values)
        ]
        if not any(y < y1 for y in borders) or not any(y >= y2 for y in borders):
            continue
        verified = (
            unconditional and available is True and footer.count("立即购买") == 1
            and not any(_CONDITIONAL_PRICE.search(line.text) for line in (*header, item))
            and not any(_CONDITIONAL_PRICE.search(label) for label in footer)
        )
        model = f"RTX {models[0][1]}" + (f" {models[0][2].upper()}" if models[0][2] else "")
        attributes = {"型号": model, "显存": f"{sizes[0]}GB"}
        if brand := gpu_board_brand(item.text):
            attributes["品牌"] = brand
        options.append(SKU(
            sku_id=f"{item.text.strip()} {prices[0].text.strip()}",
            attributes=attributes, selected=True,
            available=available, stock_count=stock_count,
            price=float(amount) if verified else None, price_verified=verified,
        ))
    return options[0] if len(options) == 1 else None


def _sku_panel_header(lines: list[OcrText]) -> tuple[int, list[OcrText]] | None:
    headings = [line.bounds for line in lines
                if line.bounds and re.fullmatch(r"商品规格\s*[（(]\d+[）)]", line.text.strip())]
    if len(headings) != 1:
        return None
    top = headings[0][1]
    heading_height = headings[0][3] - top
    header = [line for line in lines if line.bounds and line.bounds[3] < top
              and line.bounds[1] >= top - 7 * heading_height]
    return top, header


def _header_names_model(header: list[OcrText], match: re.Match[str]) -> bool:
    """面板标题可能同时销售多个型号，标题里出现同一型号就说明是该商品的面板。"""
    number, variant = match[1], (match[2] or "").casefold()
    return any(
        model[1] == number and (model[2] or "").casefold() == variant
        for line in header
        for model in _GPU_MODEL.finditer(line.text)
    )


def _visual_gpu_sku(png: bytes, lines: list[OcrText]) -> SKU | None:
    """Require the highlighted option and the price in the panel header to agree."""
    try:
        from PIL import Image
    except ImportError:
        return None
    panel = _sku_panel_header(lines)
    if panel is None:
        return None
    top, header = panel
    with Image.open(BytesIO(png)) as source:
        image = source.convert("RGB")
    quote = _panel_quote(image, header)
    if quote is None:
        return None
    option_price, unconditional = quote
    selected = []
    for line in lines:
        bounds = line.bounds
        if not bounds or bounds[1] <= top or bounds[3] >= image.height * 0.9:
            continue
        models = list(_GPU.finditer(line.text))
        if (
            len(models) != 1
            or [_money_key(value) for value in _MONEY.findall(line.text)]
            != [option_price]
            or _CAPACITY.findall(line.text) != [models[0][3]]
            or re.search(r"[/／]\s*\d{4}", line.text)
        ):
            continue
        crop = image.crop(tuple(bounds))
        area = crop.width * crop.height
        colors = crop.getcolors(maxcolors=area) or []
        orange = sum(count for count, rgb in colors if _orange_pixel(*rgb))
        if area and orange / area >= 0.055:
            selected.append((line, models[0]))
    if not selected:
        return _visual_outlined_sku(
            image, lines, header, top, option_price, unconditional=unconditional,
        )
    if len(selected) != 1:
        return None
    option, match = selected[0]
    if not _header_names_model(header, match):
        return None
    available, stock_count = _panel_stock(header)
    footer = [line.text.strip() for line in lines if line.bounds
              and line.bounds[1] >= image.height * 0.8]
    ordinary_price = (
        unconditional and available is True and footer.count("立即购买") == 1
        and not any(_CONDITIONAL_PRICE.search(line.text) for line in (*header, option))
        and not any(_CONDITIONAL_PRICE.search(label) for label in footer)
    )
    model = f"RTX {match[1]}" + (f" {match[2].upper()}" if match[2] else "")
    attributes = {"型号": model, "显存": f"{match[3]}GB"}
    if brand := gpu_board_brand(option.text):
        attributes["品牌"] = brand
    return SKU(
        sku_id=option.text.strip(), attributes=attributes,
        selected=True, available=available, stock_count=stock_count,
        price=float(option_price) if ordinary_price else None, price_verified=ordinary_price,
    )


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
        sku_entry=Selector(description_regex=r"^共\d+\+?款$", clickable=True),
        share_button=Selector(description_contains="分享", clickable=True),
        popup_close_texts=_POPUP_CLOSE,
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # item_id -> (链接, 当时标题, 核对时刻)，用于同一会话内复用已回跳核对的链接。
        self._link_cache: dict[str, tuple[str, str, float]] = {}

    def _nav_pause(self) -> None:
        """打开链接或弹层前随机停顿，保持人工操作节奏。"""
        self._sleep(random.uniform(*_NAV_PAUSE))

    def search(self, keyword: str) -> bool:
        self._assert_foreground()
        tree = self.device.get_ui_tree()
        close = tree.find(Selector(
            description="关闭按钮", class_name="android.widget.ImageView", clickable=True,
        ))
        if close is not None and close.package == self.profile.package_name:
            self.device.click_node(close.short_id, page_version=tree.page_version)
        try:
            return super().search(keyword)
        except DeviceError as exc:
            if str(exc) != "taobao: search input not found":
                raise
            self._assert_foreground()
            tree = self.device.get_ui_tree()
            self._assert_no_manual(tree)
            if tree.find(self.profile.search_input) is None and any(
                tree.find(entry) is not None for entry in self.profile.search_entry
            ):
                raise DeviceError(
                    "淘宝搜索入口可见，但未打开可编辑输入框，需要人工接管。"
                    "请在淘宝搜索指定关键词并停在结果页。"
                ) from exc
            raise

    def has_search_results(self, keyword: str) -> bool:
        current = self.device.foreground_intent()
        if (
            current is None or current.package != self.profile.package_name
            or current.activity != "com.taobao.search.sf.MainSearchResultActivity"
        ):
            return False
        tree = self.device.get_ui_tree()
        self._assert_no_manual(tree)
        return self._has_query_header(tree, keyword)

    def back_to_list(self) -> None:
        current = self.device.foreground_intent()
        if (
            current is not None and current.package == self.profile.package_name
            and current.activity == "com.taobao.search.sf.MainSearchResultActivity"
        ):
            # 详情没打开时仍停在搜索结果页，再返回一次就会退出列表，后续候选无法定位。
            return
        super().back_to_list()

    def recheck_purchase_identity(self, listed: Product, expected: str) -> PurchaseEvidence | None:
        origin = self.device.foreground_intent()
        if (
            origin is None or origin.package != self.profile.package_name
            or origin.activity != "com.taobao.search.sf.MainSearchResultActivity"
            or listed.data_source != "ocr"
        ):
            return None
        if not self.open_purchase_product(listed):
            return PurchaseEvidence(reason="返回列表后未能再次唯一定位原报价卡片")
        observed = None
        manual_required = False
        try:
            for _ in range(3):
                current = self.device.foreground_intent()
                if current is not None and current.package != origin.package:
                    raise DeviceError("淘宝列表身份回验离开了淘宝")
                observed = self._activity_product_id(current)
                if observed is not None:
                    self._assert_no_manual(self.device.get_ui_tree())
                    break
                self._sleep(0.5)
        except DeviceError as exc:
            manual_required = classify_error(exc) is ErrorKind.MANUAL_REQUIRED
            raise
        finally:
            if not manual_required:
                current = self.device.foreground_intent()
                if (
                    current is not None and current.package == origin.package
                    and current.record != origin.record
                ):
                    self.back_to_list()
        restored = self.device.foreground_intent()
        if observed is None or restored is None or restored.record != origin.record:
            return PurchaseEvidence(reason="第二次打开卡片时未取得商品编号或未恢复原列表")
        return PurchaseEvidence(
            status="confirmed" if observed == expected else "rejected",
            source="ocr", checked_at=now_cn(), observed=observed,
            reason="从原搜索页两次唯一定位同一报价卡片，并比较详情商品编号",
        )

    def read_purchase_offer(self) -> tuple[ProductDetail, list[SKU]]:
        return self._read_purchase_offer(None)

    def read_targeted_purchase_offer(self, prefix: str) -> tuple[ProductDetail, list[SKU]]:
        return self._read_purchase_offer(prefix)

    def _open_sku_panel(self) -> bool:
        if super()._open_sku_panel():
            return True
        # 详情页的活动弹窗会盖住「共N款」入口；确认仍在原生详情页且有可关的弹窗时才重试一次。
        current = self.device.foreground_intent()
        if (
            current is None or current.package != self.profile.package_name
            or not current.activity.endswith((".TTDetailActivity", ".DetailActivity"))
        ):
            return False
        tree = self.device.get_ui_tree(refresh=True)
        if not any(
            tree.find(Selector(text=text, clickable=True))
            for text in self.profile.popup_close_texts
        ):
            return False
        self._dismiss_popups()
        return super()._open_sku_panel()

    def _read_purchase_offer(self, prefix: str | None) -> tuple[ProductDetail, list[SKU]]:
        self._wait_for_purchase_detail()
        detail = self.get_purchase_detail()
        opened = self._open_sku_panel()
        tree = self.device.get_ui_tree()
        self._assert_no_manual(tree)
        try:
            skus = self._parse_skus(tree, strict=True)
            if (skus and prefix is None) or self.perception is None:
                return detail, skus
            image = self.device.screenshot()
            lines, error = self.perception.ocr.extract(image)
            if not opened and not error and _sku_panel_header(lines) is not None:
                # 上一次操作可能把规格面板留在打开状态；读到面板标题就按已打开处理，读完统一关闭。
                opened = True
            selected = None if error else _visual_gpu_sku(image, lines)
            if prefix and (selected is None or not sku_option_matches(selected.sku_id, prefix)):
                if not error and self._select_visible_option(lines, prefix, detail.product_id):
                    image = self.device.screenshot()
                    lines, error = self.perception.ocr.extract(image)
                    selected = None if error else _visual_gpu_sku(image, lines)
                if selected is None or not sku_option_matches(selected.sku_id, prefix):
                    return detail, []
            elif self.purchase_sku and (
                selected is None
                or not sku_attributes_match(self.purchase_sku, selected.attributes)
            ):
                # 页面默认选中别的规格时，按 purchase.sku 唯一匹配可见选项并改选。
                if not error and self._select_matching_option(
                    lines, self.purchase_sku, detail.product_id
                ):
                    image = self.device.screenshot()
                    lines, error = self.perception.ocr.extract(image)
                    selected = None if error else _visual_gpu_sku(image, lines)
            if selected is not None and selected.available is not False:
                delivery = self._read_delivery_region(lines, selected)
                if delivery is not None:
                    observed, matched, shipping, conditional = delivery
                    detail.specifications["delivery_region"] = observed
                    if matched and conditional is not None:
                        # 有条件免邮不是零运费：地区已核对，运费仍取决于是否满足该条件。
                        # 条件原文留给核价按本次订单金额或件数判定是否已满足。
                        detail.specifications["delivery_condition"] = conditional
                        detail.purchase_evidence["delivery"] = PurchaseEvidence(
                            status="unknown", source="ocr", checked_at=now_cn(),
                            reason=(
                                f"页面配送摘要写「{conditional}」，属有条件免邮；"
                                f"地址摘要唯一匹配{observed}，需确认所选规格与件数是否满足该条件"
                            ),
                        )
                    elif matched:
                        detail.shipping = shipping
                        detail.purchase_evidence["delivery"] = PurchaseEvidence(
                            status="confirmed", source="ocr", checked_at=now_cn(),
                            reason=(
                                "所选规格显示"
                                + ("包邮" if not shipping else f"运费 ¥{shipping:.2f}")
                                + "及配送预计时间，"
                                f"地址摘要唯一匹配{observed}"
                            ),
                        )
        finally:
            if opened:
                self.back_to_list()
        if selected is not None:
            detail.data_source = "ocr"
            price = _MONEY.search(selected.sku_id)
            panel = _sku_panel_header(lines)
            header = panel[1] if panel else []
            price_label = "淘宝规格面板单价" if selected.price_verified else "淘宝规格面板展示价"
            if not selected.price_verified and price is not None and (
                label := _conditional_label(header, _money_key(price[1]))
            ):
                # 加补价、券后价的标签与金额可能分成两段 OCR 行，仍按页面原文写明这是条件价。
                price_label = label
            fields = {
                "selected_sku": selected.sku_id,
                "price_label": price_label,
                "prominent_price": price[0] if price else "",
            }
            if hint := _stock_hint(header):
                # 「有货」旁的「仅剩3件」等提示同样要留给采购复核，多件采购不能按有货放行。
                fields["stock_label"] = hint
            references = _panel_references(header)
            if len(references) == 1:
                amount, reference_label = references.popitem()
                fields["reference_price"] = f"¥{amount}"
                fields["reference_price_label"] = reference_label
            detail.specifications["observed_sku_prices"] = fields
            return detail, [selected]
        return detail, skus

    def _select_matching_option(
        self, lines: list[OcrText], target: dict[str, str], item_id: str | None,
    ) -> bool:
        """按目标规格唯一匹配可见选项并点击，避免默认选中的是别的显存。"""
        screen = self.device.screen_size
        panel = _sku_panel_header(lines)
        if not target or screen is None or panel is None or not item_id:
            return False
        width, height = screen
        matches = []
        for line in lines:
            bounds = line.bounds
            if not bounds or not (panel[0] < bounds[1] < bounds[3] < height * 0.86):
                continue
            if not (0 < bounds[0] < bounds[2] < width) or find_forbidden_action(line.text):
                continue
            models = list(_GPU.finditer(line.text))
            if len(models) != 1:
                continue
            attributes = {
                "型号": f"RTX {models[0][1]}"
                + (f" {models[0][2].upper()}" if models[0][2] else ""),
                "显存": f"{models[0][3]}GB",
            }
            if brand := gpu_board_brand(line.text):
                # 同一 12G 有多个品牌行时，purchase.sku.品牌 要能定位到对应那一行。
                attributes["品牌"] = brand
            if sku_attributes_match(target, attributes):
                matches.append(bounds)
        if len(matches) != 1:
            return False
        left, top, right, bottom = matches[0]
        current_item = self._activity_product_id(self.device.foreground_intent())
        if current_item != item_id:
            return False
        self.device.click_point((left + right) // 2, (top + bottom) // 2)
        self._sleep(0.8)
        return self._activity_product_id(self.device.foreground_intent()) == item_id

    def _select_visible_option(
        self, lines: list[OcrText], prefix: str, item_id: str | None,
    ) -> bool:
        screen = self.device.screen_size
        panel = _sku_panel_header(lines)
        if not item_id or screen is None or panel is None:
            return False
        width, height = screen
        matches = [
            line.bounds for line in lines if line.bounds
            and panel[0] < line.bounds[1] < line.bounds[3] < height * 0.86
            and 0 < line.bounds[0] < line.bounds[2] < width
            and _GPU_MODEL.search(line.text)
            and sku_option_matches(line.text, prefix)
            and not find_forbidden_action(line.text)
        ]
        current_item = self._activity_product_id(self.device.foreground_intent())
        if len(matches) != 1 or current_item != item_id:
            return False
        left, top, right, bottom = matches[0]
        self.device.click_point((left + right) // 2, (top + bottom) // 2)
        self._sleep(0.8)
        return self._activity_product_id(self.device.foreground_intent()) == item_id

    def _read_delivery_region(
        self, lines: list[OcrText], sku: SKU,
    ) -> tuple[str, bool, float | None, str | None] | None:
        """点击配送摘要核对目标地区的地址；返回页面地区、是否覆盖请求地区与运费。

        页面写的是「满99包邮」这类有条件免邮时，运费按 None 返回并带出页面原文，
        避免把有条件免邮当成零运费核价。
        """
        requested = self.purchase_region
        if not requested or self.perception is None or self.device.screen_size is None:
            return None
        width, height = self.device.screen_size
        banners = [
            line for line in lines if line.bounds
            and height * 0.12 <= line.bounds[1] <= height * 0.27
            and line.bounds[2] > width * 0.65
            and _delivery_banner(line.text) is not None
        ]
        if len(banners) != 1:
            return None
        banner = banners[0]
        terms = _delivery_banner(banner.text)
        if terms is None:
            return None
        street, shipping, conditional = terms
        # 配送摘要自己带省市/区县且覆盖请求地区时，不必再打开收货地址页。
        region = _region_prefix(street)
        if region is not None and region_covers(requested, region):
            return region, True, shipping, conditional
        self._assert_foreground()
        x = int(width * 0.94)
        y = (banner.bounds[1] + banner.bounds[3]) // 2
        before = self._screenshot_digest()
        self._nav_pause()
        self.device.click_point(x, y)
        self._sleep(0.6)
        self._assert_foreground()
        image = self.device.screenshot()
        address_lines, error = self.perception.ocr.extract(image)
        headed = not error and any(
            line.text.strip() in {"收货地址", "选择收货地址", "选择地址"}
            for line in address_lines
        )
        try:
            observed = _address_region(address_lines, street) if headed else None
        finally:
            # 点配送摘要后页面可能已弹出地址弹层但没读到标题；只有页面确实变化时才返回，
            # 否则会退出详情页，让后续候选在错误页面上继续。
            if headed or (before is not None and self._screenshot_digest() != before):
                self.device.back()
                self._sleep(0.5)
        if observed is None:
            return None
        image = self.device.screenshot()
        restored, error = self.perception.ocr.extract(image)
        reread = None if error else _visual_gpu_sku(image, restored)
        if not (
            reread and reread.sku_id == sku.sku_id and reread.available is sku.available
            and reread.price == sku.price and reread.price_verified == sku.price_verified
        ):
            return None
        return observed, region_covers(requested, observed), shipping, conditional

    @staticmethod
    def _has_query_header(tree: UiTree, keyword: str) -> bool:
        if tree.screen_size is None:
            return False
        match = " ".join(keyword.split()).casefold()
        header_bottom = tree.screen_size[1] // 6
        return any(
            0 < node.bounds.bottom <= header_bottom
            and any(" ".join(label.split()).casefold() == match
                    for label in (node.text, node.description))
            for node in tree.iter_nodes()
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

    def _wait_for_purchase_detail(self) -> None:
        """点开卡片或标准链接后等页面进入原生详情，避免把列表页、欢迎页当作详情读证据。"""
        for _ in range(5):
            current = self.device.foreground_intent()
            # 读不到前台信息时不靠等待判断，交给后续证据核对，别把可用设备判成失败。
            if current is None or current.package != self.profile.package_name:
                return
            if current.activity.endswith((".TTDetailActivity", ".DetailActivity")):
                return
            self._sleep(0.6)
        raise DeviceError("淘宝商品详情尚未加载，无法读取报价证据")

    def get_purchase_detail(self) -> ProductDetail:
        tree = self.device.get_ui_tree()
        self._assert_no_manual(tree)
        detail = self.parser.parse_purchase_detail(tree)
        original = self.device.foreground_intent()
        item_id = self._activity_product_id(original)
        if original is None:
            return detail
        if item_id is None:
            if not original.activity.endswith((".TTDetailActivity", ".DetailActivity")):
                return detail
            item_id = detail.product_id
        if item_id is None:
            return detail
        if detail.product_id and detail.product_id != item_id:
            detail.purchase_evidence["identity"] = PurchaseEvidence(
                status="rejected", checked_at=now_cn(), reason="详情与前台商品 ID 冲突"
            )
            return detail
        terms = self._observed_store_terms(tree)
        if terms:
            detail.specifications["observed_store_terms"] = terms
        detail.product_id = item_id
        if "link" in detail.purchase_evidence:
            return detail
        canonical = f"https://item.taobao.com/item.htm?id={item_id}"
        standard = _standard_item_link(original.uri, item_id)
        if standard is not None:
            # verifyPrice 已用标准商品链接打开详情，再回跳一次会让同一商品在数秒内被重复访问。
            detail.product_url = standard
            detail.purchase_evidence["link"] = PurchaseEvidence(
                status="confirmed", checked_at=now_cn(),
                reason="前台详情由标准商品链接直接打开，未重复回跳",
            )
            return detail
        cached = self._cached_link(item_id, detail.title)
        if cached is not None:
            detail.product_url = cached
            detail.purchase_evidence["link"] = PurchaseEvidence(
                status="confirmed", checked_at=now_cn(),
                reason="本会话已回跳核对过该商品链接，未重复打开",
            )
            return detail
        url = canonical
        observed_id = self._reopen_product_link(canonical, original, item_id, detail.title)
        if observed_id is None:
            fallback = detail.product_url or self.get_product_link()
            if fallback and fallback != canonical and self._allowed_product_url(fallback):
                url = fallback
                observed_id = self._reopen_product_link(url, original, item_id, detail.title)
        detail.product_url = url
        if observed_id is not None:
            detail.purchase_evidence["link"] = PurchaseEvidence(
                status="confirmed" if observed_id == item_id else "rejected",
                checked_at=now_cn(),
                reason="原详情与链接回跳的商品编号一致时确认商品链接，打开后需重新核对所选规格",
            )
            if observed_id == item_id:
                self._link_cache[item_id] = (url, detail.title, time.monotonic())
        return detail

    def _cached_link(self, item_id: str, title: str) -> str | None:
        """同一会话内已回跳核对过、且标题未变的商品链接，可直接复用。"""
        cached = self._link_cache.get(item_id)
        if cached is None:
            return None
        url, cached_title, checked_at = cached
        if cached_title != title or time.monotonic() - checked_at > _LINK_CACHE_TTL:
            return None
        return url

    def _observed_store_terms(self, tree: UiTree) -> dict[str, str]:
        rank_labels = set()
        for panel in tree.find_all(Selector(
            resource_id=f"{self.profile.package_name}:id/ll_dinamicx_container",
        )):
            rank_labels.update(
                label.strip() for node in tree.subtree(panel.short_id)
                for label in (node.text, node.description)
                if re.fullmatch(r"店铺评分超过(?:100|[1-9]?\d)%同行", label.strip())
            )
        terms = {}
        if len(rank_labels) == 1:
            terms["rating_comparison"] = rank_labels.pop()
        warranty = set()
        for node in tree.iter_nodes():
            if node.class_name != "android.widget.LinearLayout" or not node.clickable:
                continue
            label = node.description.strip() or node.text.strip()
            match = re.fullmatch(r"质保期[：:]\s*([1-9]\d?\s*(?:年|个月|月))", label)
            parent = tree.get(node.parent or "")
            if match and parent is not None and any(
                child.text.strip() == match[1] for child in tree.subtree(parent.short_id)
            ):
                warranty.add(match[1])
        if len(warranty) == 1:
            terms["product_warranty_term"] = warranty.pop()
        return terms

    def _reopen_product_link(
        self, url: str, original: ActivityIntent, expected_id: str, original_title: str
    ) -> str | None:
        package = self.profile.package_name
        current = self.device.foreground_intent()
        if current is None or current.record != original.record:
            raise DeviceError("复制淘宝链接后未能确认仍在原详情页")
        try:
            # 回跳外部链接前留出随机间隔，避免固定节奏连续打开商品页。
            self._nav_pause()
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

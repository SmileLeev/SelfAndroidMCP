from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from urllib.parse import urlsplit

from models.product import Product, ProductDetail
from models.recommendation import PurchaseEvidence, PurchaseRequirements, sku_option_matches
from models.result import (
    ExcludedItem,
    PurchaseCandidate,
    PurchaseChoice,
    PurchaseCoverage,
    PurchaseResult,
)
from models.sku import SKU
from services.price_calculator import calculate_purchase_total, price_purchase_offer
from services.product_parser import product_id_from_url
from services.purchase_quantity import (
    is_count_unit,
    package_in_request_units,
    quantity_gap_reason,
)

_CHECKS = {
    "identity": "核对列表商品与详情商品的标识是否一致",
    "sku": "在详情页选择要求的规格并核对所选选项",
    "stock": "确认目标规格的可购数量满足采购量",
    "delivery": "确认目标收货地区可配送并查看运费",
    "link": "复核链接能否打开同一商品详情",
    "total": "核对所需件数、实际价格和运费",
    "quantity": "确认目标规格的单件容量和单位",
    "condition": "在详情页确认商品新旧状态",
    "promotion_eligibility": "确认账户资格和使用门槛后重新核价",
}


_STAGE_ACTIONS = {
    "verify_budget": (
        "本轮核价次数已用完，可提高 verify_limit 重新检索；"
        "也可对带商品链接的候选调用 verifyPrice；任务已暂停时可续采"
    ),
    "verify_page_budget": (
        "本页核价次数已用完（purchase.verify_per_page），"
        "可提高 purchase.verify_per_page 后重新检索，必要时一并提高 verify_limit；"
        "也可对带商品链接的候选调用 verifyPrice"
    ),
    "time_budget": (
        "本次时间预算已用完，可提高 timeout_seconds 重新检索；"
        "也可对带商品链接的候选调用 verifyPrice；任务已暂停时可续采"
    ),
    "verification_disabled": "本次请求未启用核价，设置 verify_sku=true 后可继续",
    "missing_card_reference": "列表卡片缺少可定位引用，可用 verifyPrice 打开商品链接核价",
    "card_not_relocated": "未能重新定位列表卡片，请重试或改用商品链接核价",
    "not_attempted": "本轮未进入核价，可重试或提高核价预算",
    "manual_required": (
        "平台要求人工完成验证；完成验证后调用 resumeSearch 继续采集其余商品，"
        "该候选需重新检索或用 verifyPrice 复核"
    ),
    "interrupted": (
        "任务在核价过程中被暂停；可调用 resumeSearch 继续采集其余商品，"
        "该候选需重新检索或用 verifyPrice 复核"
    ),
    "resume_pending": (
        "该候选在暂停前未完成核价，续采不会重新打开已保存的卡片；"
        "可用该链接调用 verifyPrice 复核，或重新检索后再核价"
    ),
    "verification_error": "核价读取失败，可重试该商品或改用商品链接核价",
    "opening_detail": (
        "详情页未能打开；若设备上出现验证码或安全验证，"
        "完成验证后可调用 resumeSearch 继续采集其余商品，"
        "该候选需重新检索或用 verifyPrice 复核"
    ),
    "reading_detail": (
        "详情页读取中断；若设备上出现验证码或安全验证，"
        "完成验证后可调用 resumeSearch 继续采集其余商品，"
        "该候选需重新检索或用 verifyPrice 复核"
    ),
    "evidence_collected": "详情已打开但证据不完整，请按 checks 补齐后重新核价",
    "evidence_stale": "证据已过期，请重新检索该商品，或用商品链接调用 verifyPrice 复核",
}

# 没有可回验链接时，这些阶段不能再建议调用 verifyPrice，只能重新检索定位。
_STAGE_ACTIONS_NO_LINK = {
    # 核价预算类阶段：链接缺失时「对带商品链接的候选调用 verifyPrice」无从执行。
    "not_attempted": "本轮未进入核价；可提高核价预算后重新检索该商品并核价",
    "verify_budget": (
        "本轮核价次数已用完，可提高 verify_limit 重新检索；"
        "该候选需重新检索后核价，任务已暂停时可续采"
    ),
    "verify_page_budget": (
        "本页核价次数已用完（purchase.verify_per_page），"
        "可提高 purchase.verify_per_page 后重新检索，必要时一并提高 verify_limit；"
        "该候选需重新检索后核价"
    ),
    "time_budget": (
        "本次时间预算已用完，可提高 timeout_seconds 重新检索；"
        "该候选需重新检索后核价，任务已暂停时可续采"
    ),
    "resume_pending": (
        "该候选在暂停前未完成核价，续采不会重新打开已保存的卡片；"
        "需重新检索该商品后再核价"
    ),
    "missing_card_reference": (
        "列表卡片缺少可定位引用，且未读到可回验的商品链接；"
        "需重新检索该商品并定位卡片后再核价"
    ),
    "card_not_relocated": (
        "未能重新定位列表卡片，且未读到可回验的商品链接；"
        "需重新检索该商品并定位卡片后再核价"
    ),
    "verification_error": (
        "核价读取失败，且未读到可回验的商品链接；需重新检索该商品后重试核价"
    ),
    "evidence_stale": (
        "证据已过期，且未读到可回验的商品链接；需重新检索该商品后再核价"
    ),
    # 下面几类仍保留平台级动作，只把「用 verifyPrice 复核」换成重新检索后核价。
    "manual_required": (
        "平台要求人工完成验证；完成验证后调用 resumeSearch 继续采集其余商品，"
        "该候选需重新检索后核价"
    ),
    "interrupted": (
        "任务在核价过程中被暂停；可调用 resumeSearch 继续采集其余商品，"
        "该候选需重新检索后核价"
    ),
    "opening_detail": (
        "详情页未能打开；若设备上出现验证码或安全验证，"
        "完成验证后可调用 resumeSearch 继续采集其余商品，该候选需重新检索后核价"
    ),
    "reading_detail": (
        "详情页读取中断；若设备上出现验证码或安全验证，"
        "完成验证后可调用 resumeSearch 继续采集其余商品，该候选需重新检索后核价"
    ),
}


def _valid_link(url: str | None) -> bool:
    """只有有效的 https 商品链接才能直接交给 verifyPrice 回验。"""
    if not url:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.hostname)


def _revalidatable_link(product: Product) -> bool:
    return _valid_link(product.product_url)


_MISSING_KEY_ACTIONS = {
    "identity": "用商品链接调用 verifyPrice 复核是否为同一商品",
    "sku": "在详情页选择要求的规格后重新核价，或调整 purchase.sku",
    "delivery": "确认目标地区可配送并读取运费，或更换 purchase.region",
    "link": "用商品链接调用 verifyPrice 复核该商品",
    "total": "核对所需件数、实际价格和运费",
    "quantity": "在规格面板确认单件数量后用 verifyPrice 复核；也可改用按件计数的单位",
    "condition": "在详情页确认商品新旧状态，或调整 purchase.condition",
    "promotion_eligibility": "确认账户满足优惠条件后重试核价",
}


def _stock_action(request: PurchaseRequirements, product: Product | None = None) -> str:
    """库存不足时的下一步；读到页面可购数量时直接引用换算了单位的建议。"""
    limit = None
    if product is not None:
        observed = product.specifications.get("observed_stock")
        limit = observed if type(observed) is int else None
        evidence = product.purchase_evidence.get("stock")
        if (
            limit is not None
            and evidence is not None
            and evidence.status == "unknown"
            and evidence.reason
        ):
            # 页面提示或读到的件数已换算成采购单位，下一步直接引用同一句话。
            return evidence.reason
    if request.quantity > 1:
        unit = request.unit or "件"
        if limit is not None and 0 < limit < request.quantity:
            return (
                f"在规格面板确认目标规格有货；页面显示一次最多可购 {limit} {unit}，"
                f"可将 purchase.quantity 调整为 {limit} {unit}"
            )
        return "在规格面板确认目标规格有货，或减少 purchase.quantity"
    return "在规格面板确认目标规格有货；若确实无货，可改选同款其他规格或卖家"


def _delivery_action(
    request: PurchaseRequirements, product: Product | None = None
) -> str:
    """配送缺口的下一步；未提供收货地区时先要求补充，而不是更换一个不存在的地区。"""
    if request.region is None:
        return "在 purchase.region 指定收货地区后重新核价，以核对配送与运费"
    if product is not None:
        evidence = product.purchase_evidence.get("delivery")
        if evidence is not None and evidence.status == "unknown" and evidence.reason:
            # 页面地区与请求不一致时，证据里已经写明可改用的地区，不必再让调用方猜。
            return evidence.reason
    return "确认目标地区可配送并读取运费，或更换 purchase.region"


def _quantity_action(
    request: PurchaseRequirements, product: Product, direct_verify: bool = False
) -> str:
    """单件数量缺口的下一步；已按件计数的不再建议换单位，没有链接的不用 verifyPrice。"""
    if direct_verify:
        # verifyPrice 已打开过该链接，这里只说要看什么，随后重新核价即可。
        action = "在规格面板确认单件数量"
    elif _revalidatable_link(product):
        action = "在规格面板确认单件数量后用 verifyPrice 复核"
    else:
        action = "在规格面板确认单件数量后重新检索该商品并核价"
    if is_count_unit(request.unit):
        return action + "；也可省略 purchase.unit 按整份规格购买"
    return action + "；也可改用按件计数的单位或省略 purchase.unit 按整份规格购买"


def _link_action(product: Product, direct_verify: bool = False) -> str:
    """链接或身份缺口的下一步；没有可回验的链接时先要求重新定位卡片。"""
    if direct_verify:
        if product.product_url:
            return "换用能显示商品编号的标准商品链接后重新核价"
        return "补充带商品编号的标准商品链接后重新核价"
    if _revalidatable_link(product):
        return "用商品链接调用 verifyPrice 复核该商品"
    return "重新检索该商品并定位卡片后再核价，或补充有效的 https 商品链接后用 verifyPrice 复核"


def _composed_action(
    missing: set[str],
    request: PurchaseRequirements,
    product: Product,
    direct_verify: bool = False,
) -> str:
    """多类证据同时缺失时，按缺口逐项给出可执行动作，而不是不给下一步。"""
    keys = sorted(key for key in missing if key != "total")
    # 规格未确定时库存、配送与单件数量都要随所选项重读，先给选定规格的动作。
    root = [key for key in keys if key == "sku"] + [key for key in keys if key != "sku"]
    actions: list[str] = []
    for key in root or ["total"]:
        if key.startswith("service:"):
            action = f"核对详情页是否提供「{key.removeprefix('service:')}」"
        elif key == "stock":
            action = _stock_action(request, product)
        elif key == "delivery":
            action = _delivery_action(request, product)
        elif key in {"link", "identity"}:
            action = _link_action(product, direct_verify)
        elif key == "quantity":
            action = _quantity_action(request, product, direct_verify)
        else:
            action = _MISSING_KEY_ACTIONS.get(key)
        if action is not None and action not in actions:
            actions.append(action)
    text = "；".join(actions)
    # 末项动作里已经写了「重新核价」时不再重复一次。
    return text if text.endswith("重新核价") else text + "，然后重新核价"


def _missing_action(
    missing: set[str],
    request: PurchaseRequirements,
    product: Product,
    direct_verify: bool = False,
) -> str | None:
    """只缺某一类证据时给出可直接执行的下一步，而不是笼统要求补齐。"""
    link_keys = missing - {"total"}
    if link_keys and link_keys <= {"link", "identity"}:
        if direct_verify:
            # 已经用链接打开过详情，缺的是页面上的编号，先换一个能显示编号的链接。
            return _link_action(product, direct_verify)
        if "link" in link_keys and not _revalidatable_link(product):
            if product.product_url:
                problem = f"商品链接「{product.product_url}」不是有效的 https 商品链接"
            else:
                problem = "列表未读到商品链接"
            if "identity" in link_keys:
                return f"{problem}，无法回验是否为同一商品；请重新检索该商品定位卡片后再核价"
            return (
                f"{problem}，请重新检索该商品定位卡片后再核价，"
                "或补充商品链接后用 verifyPrice 复核"
            )
        if "identity" in link_keys:
            return "用商品链接调用 verifyPrice 复核是否为同一商品"
        return "用商品链接调用 verifyPrice 复核该商品"
    if missing == {"total"}:
        # 总价缺的是页面上某一类具体证据（条件价资格、运费或单件数量）时，
        # 直接引用该证据的复核说明，不再让用户重新核对已经核实的件数与运费。
        recorded = product.purchase_evidence.get("total")
        if recorded is not None and recorded.reason:
            return recorded.reason
    if missing == {"delivery", "total"}:
        return _delivery_action(request, product)
    if missing == {"sku", "total"}:
        return "在详情页选择要求的规格后重新核价，或调整 purchase.sku 后重试"
    if missing == {"stock"}:
        action = _stock_action(request, product)
        return action if action.endswith("重新核价") else f"{action}，然后重新核价"
    if missing == {"condition"}:
        return "在详情页确认商品新旧状态，或调整 purchase.condition 后重试"
    if missing == {"promotion_eligibility"}:
        totals = (
            product.purchase_price.conditional_totals
            if product.purchase_price is not None
            else {}
        )
        if totals:
            # 只缺优惠资格时，把满足资格后的总价直接带出，调用方据此判断是否值得确认。
            label, amount = min(totals.items(), key=lambda item: item[1])
            return (
                f"确认「{label}」资格后可按 ¥{amount:.2f} 核价；"
                "满足条件后再按该价格下单"
            )
        return "确认账户满足优惠条件后重试核价"
    if missing:
        return _composed_action(missing, request, product, direct_verify)
    return None


_REJECTION_DEFAULTS = {
    "identity": "列表商品与详情商品的编号不同",
    "sku": "当前所选规格与采购条件不符",
    "stock": "目标规格在详情页显示无货",
    "delivery": "详情页显示目标地区当前无货或不配送",
    "link": "详情页或链接回验显示无法打开同一商品",
    "quantity": "无法确认目标规格的单件数量和单位",
    "condition": "详情页商品状态与采购条件不符",
}


def _rejection_text(key: str, evidence: dict[str, PurchaseEvidence]) -> str:
    observed = evidence.get(key)
    if observed is not None and observed.reason:
        return observed.reason
    if key.startswith("service:"):
        tag = key.removeprefix("service:")
        if observed is not None and observed.status == "rejected":
            return f"详情页显示不支持「{tag}」"
        return f"详情页未确认支持「{tag}」"
    return _REJECTION_DEFAULTS.get(key, "该证据不满足采购条件")


def _check_text(
    key: str,
    stale: list[str],
    evidence: dict[str, PurchaseEvidence],
    request: PurchaseRequirements,
    link_hint: str | None = None,
) -> str:
    if key in stale:
        return "证据已过期，需重新核验"
    if key.startswith("service:"):
        return f"核对售后条款是否提供「{key.removeprefix('service:')}」"
    if key == "delivery" and request.region is None:
        return "未提供收货地区，无法核验配送和运费；请在 purchase.region 指定"
    if (
        key in {"total", "identity", "sku", "stock", "delivery", "link", "quantity", "condition"}
        and key in evidence
        and evidence[key].reason
    ):
        return evidence[key].reason
    if key == "link" and link_hint:
        return link_hint
    return _CHECKS[key]


def _link_check_hint(product: Product) -> str | None:
    """链接缺失时说明是没读到链接，还是读到的链接本身不可回验。"""
    if not product.product_url:
        return "列表未读到商品链接，需重新检索该商品并定位卡片后核价"
    try:
        url = urlsplit(product.product_url)
        valid = url.scheme == "https" and bool(url.hostname)
    except ValueError:
        valid = False
    if not valid:
        return (
            f"商品链接「{product.product_url}」不是有效的 https 商品链接，"
            "需重新核价定位卡片"
        )
    return None


def _fresh(evidence: PurchaseEvidence, now: datetime, max_age: int) -> bool:
    return (
        evidence.checked_at is not None
        and 0 <= (now - evidence.checked_at).total_seconds() <= max_age
    )


def offer_is_fresh(
    product: Product, max_age: int, now: datetime | None = None
) -> bool:
    """总价仍由时效内的规格与配送证据支撑时，才可按已核实价硬性筛选。"""
    moment = now or datetime.now(UTC)
    for key in ("sku", "delivery", "total"):
        evidence = product.purchase_evidence.get(key)
        if (
            evidence is None
            or evidence.status != "confirmed"
            or not _fresh(evidence, moment, max_age)
        ):
            return False
    return True


def missing_title_terms(product: Product, request: PurchaseRequirements) -> list[str]:
    """标题未读到或只是页签文案时不据此排除，缺少的证据留给详情核价确认。"""
    if not _informative_title(product.title):
        return []
    title = _canonical_attribute(product.title)
    return [
        value for value in request.required_title_terms
        if (term := _canonical_attribute(value)) and not _contains_title_term(title, term)
    ]


_MODEL_SUFFIXES = ("ti", "super")


def _contains_title_term(title: str, term: str) -> bool:
    """短型号不能命中带 Ti/Super 的更长型号，避免初筛放过错误规格。"""
    start = title.find(term)
    while start >= 0:
        if not title[start + len(term):].startswith(_MODEL_SUFFIXES):
            return True
        start = title.find(term, start + 1)
    return False


def _missing_detail_terms(
    detail_title: str, sku: SKU, request: PurchaseRequirements
) -> list[str]:
    """列表标题之外，已选规格与详情标题也须覆盖必要条件。"""
    observed = _canonical_attribute(detail_title + " " + " ".join(sku.attributes.values()))
    return [
        value for value in request.required_title_terms
        if (term := _canonical_attribute(value)) and not _contains_title_term(observed, term)
    ]


_GENERIC_TITLES = {
    "商品", "商品详情", "商品详情页", "商品介绍", "商品信息", "宝贝", "宝贝详情",
    "详情", "选择规格", "规格", "购物车", "确认订单", "提交订单", "立即购买",
}
_PLATFORM_TITLES = {
    "淘宝", "淘宝网", "手机淘宝", "天猫", "京东", "拼多多", "抖音", "抖音商城", "唯品会",
}


def _informative_title(title: str) -> bool:
    """页签、按钮和平台名不能当作商品标题，否则会覆盖已读到的列表标题。"""
    text = _canonical_attribute(title)
    return len(text) >= 4 and not _page_label_title(title)


def _page_label_title(title: str) -> bool:
    """页签、按钮和平台名不是商品名，不能作为下单建议的标题。"""
    text = _canonical_attribute(title)
    return text in _GENERIC_TITLES or text in _PLATFORM_TITLES


def orderable_title(title: str) -> str:
    """直链核价没有列表标题时，不把页签文案当作待确认商品名。"""
    return title if _informative_title(title) else ""


_SELECTED_OPTION_PREFIXES = ("已选中", "已选：", "已选:")
_OPTION_PRICE_SUFFIX = re.compile(r"\s*[¥￥]\s*\d{1,7}(?:\.\d{1,2})?\s*$")


def _observed_sku_option(detail: ProductDetail, sku: SKU) -> str | None:
    """页面已选文案与该规格一一对应时，回显可直接点选的原始选项文案。"""
    prices = detail.specifications.get("observed_sku_prices")
    if not isinstance(prices, dict):
        return None
    label = prices.get("selected_sku")
    if not isinstance(label, str) or not label.strip():
        return None
    observed = label.strip()
    option = observed
    for prefix in _SELECTED_OPTION_PREFIXES:
        if option.startswith(prefix):
            option = option[len(prefix):].strip()
            break
    if sku.sku_id and observed != sku.sku_id and option != sku.sku_id:
        # 页面文案与已确认规格对不上时不回显，避免张冠李戴。
        return None
    option = _OPTION_PRICE_SUFFIX.sub("", option).strip()
    return option if len(_canonical_attribute(option)) >= 2 else None


_LOW_STOCK_MODIFIERS = (
    "库存量", "剩余量", "库存", "仅剩", "只剩", "还剩", "剩余", "余量", "最后", "剩", "余",
)
_LOW_STOCK_SUFFIXES = ("左右", "上下", "以内", "以上", "起", "库存", "余量")
_STOCK_SUFFIX_WORDS = {"库存", "余量"}
_LOW_STOCK_TAIL = re.compile(
    r"(\d{1,6})\s*([件个套台份包箱盒瓶条张枚袋罐桶提卷支根块片本组听坛板排副筒捆])"
)


def _low_stock_label(prices: object) -> tuple[str, int, str] | None:
    """识别“最后 3 件”“仅剩最后2件”“最后1件左右”这类低库存提示。"""
    if not isinstance(prices, dict):
        return None
    label = prices.get("stock_label")
    if not isinstance(label, str):
        return None
    text = label.strip()
    stripped = False
    while True:
        changed = False
        for modifier in _LOW_STOCK_MODIFIERS:
            if text.startswith(modifier):
                text = text[len(modifier):].lstrip("：:，,、;； \t\u3000")
                stripped = changed = True
                break
        if not changed:
            segments = [part for part in re.split(r"[，,]", text) if part.strip()]
            if len(segments) > 1:
                # 「库存紧张，余5件」把提示和数量写在同一句时，按最后一段读取。
                text = segments[-1].strip()
                changed = True
        if not changed:
            break
    text = text.rstrip("!！。.，,~～ +＋")
    stock_suffix = False
    for suffix in _LOW_STOCK_SUFFIXES:
        if text.endswith(suffix):
            stock_suffix = suffix in _STOCK_SUFFIX_WORDS
            text = text[: -len(suffix)].rstrip()
            break
    if not stripped and not stock_suffix:
        return None
    match = _LOW_STOCK_TAIL.fullmatch(text)
    return (label.strip(), int(match[1]), match[2]) if match else None


def _amount_text(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{float(value):g}"


def _package_count(
    request: PurchaseRequirements, package_quantity: Fraction | None
) -> int | None:
    """一次采购需要的整包数；单件数量读不出时无法换算。"""
    if package_quantity is None or package_quantity.numerator <= 0:
        return None
    requested = request.quantity * package_quantity.denominator
    return -(-requested // package_quantity.numerator)


def _low_stock_per_package(
    hint: tuple[str, int, str], sku: SKU, detail_unit: str | None
) -> Fraction | None:
    """低库存提示里的量词换成一份规格所需的该量词数量。"""
    return package_in_request_units(sku, PurchaseRequirements(unit=hint[2]), detail_unit)


def _low_stock_limit(
    hint: tuple[str, int, str], sku: SKU, detail_unit: str | None
) -> int | None:
    """提示里的数量按一份规格换算后还能买到的整包数。"""
    per_package = _low_stock_per_package(hint, sku, detail_unit)
    if per_package is None or per_package <= 0:
        return None
    return int(Fraction(hint[1]) // per_package)


def _stock_hint_reason(
    hint: str, packages: int | None, limit: int | None, advice: str | None = None
) -> str:
    """面板只给低库存提示时引用原话；读到数量时说明一次还能买几件。"""
    if packages is not None and limit is not None:
        if limit < 1:
            return (
                f"详情页提示「{hint}」，按提示数量不足一份规格，"
                "需在规格面板确认所选规格的实际库存"
            )
        if limit < packages:
            if advice is not None:
                return f"详情页提示「{hint}」，{advice}"
            return (
                f"详情页提示「{hint}」，一次最多可购 {limit} 件，"
                f"少于购买所需 {packages} 件；可将 purchase.quantity 调整为 {limit} 件后重新核价"
            )
        # 提示里的数量已够本次采购时，仍要确认该库存属于所选规格，
        # 但不能反过来建议减少采购量。
        return (
            f"详情页提示「{hint}」，按提示数量可覆盖一次购买所需 {packages} 件；"
            "需在规格面板确认所选规格有货"
        )
    return f"详情页提示「{hint}」，需在规格面板确认所选规格的实际库存"


def _low_stock_reason(
    hint: tuple[str, int, str],
    packages: int,
    sku: SKU,
    detail_unit: str | None,
) -> str | None:
    """按提示里的量词换算一次购买所需数量，数量不足或换算不了时给出复核原因。"""
    label, count, unit = hint
    per_package = _low_stock_per_package(hint, sku, detail_unit)
    if per_package is None:
        # 提示里的量词读不出与一份规格的换算关系，不能据此判定库存充足。
        return f"详情页提示「{label}」，需在规格面板确认所选规格库存能否覆盖一次购买"
    needed = packages * per_package
    if count >= needed:
        return None
    return (
        f"详情页提示「{label}」，需确认所选规格库存能否覆盖一次购买所需 "
        f"{_amount_text(needed)} {unit}"
    )


def _purchasable_advice(
    stock_limit: int | None,
    package_quantity: Fraction | None,
    request: PurchaseRequirements,
) -> str | None:
    """把页面可购的整包数换算成采购单位，避免把「1 包」当成「1 克」。"""
    if not stock_limit or package_quantity is None:
        return None
    unit = request.unit or "件"
    purchasable = stock_limit * package_quantity
    if package_quantity == 1:
        return (
            f"页面一次最多可购 {stock_limit} 件，"
            f"可将 purchase.quantity 调整为 {stock_limit} {unit}后重新核价"
        )
    return (
        f"页面一次最多可购 {stock_limit} 件（共 {_amount_text(purchasable)} {unit}），"
        f"可将 purchase.quantity 调整为 {_amount_text(purchasable)} {unit}后重新核价"
    )


_NON_REGION_WORDS = (
    "园区", "小区", "社区", "校区", "景区", "厂区", "开发区", "工业区", "街区",
)


def region_text(text: str) -> str | None:
    """地址行以行政区划结尾时才当作地区，避免把园区楼栋当成配送地区。"""
    compact = "".join(text.split())
    if not compact or len(compact) > 24 or any(word in compact for word in _NON_REGION_WORDS):
        return None
    return text if re.search(r"(?:省|自治区|市|区|县|旗)$", compact) else None


def _region_compact(value: str) -> str:
    return re.sub(r"[\s\u3000]+", "", unicodedata.normalize("NFKC", value))


_PROVINCE_NAMES = (
    "内蒙古", "黑龙江", "北京", "天津", "上海", "重庆", "河北", "山西", "辽宁",
    "吉林", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北",
    "湖南", "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海",
    "台湾", "广西", "西藏", "宁夏", "新疆", "香港", "澳门",
)


def _without_province(value: str) -> str:
    """去掉省级前缀，只留市及以下部分；整条只是省级名时返回空串。"""
    for marker in ("自治区", "省"):
        if marker in value:
            _, _, rest = value.partition(marker)
            return rest
    for name in _PROVINCE_NAMES:
        # 页面与请求常把省名和市名连写（浙江杭州），先按省名去掉再比较。
        if value.startswith(name) and len(value) > len(name):
            return value[len(name):].lstrip("省市")
    return ""


def _region_key(value: str) -> str:
    """去掉省名与行政区划后缀，只留可比较的地名主干（浙江省杭州市西湖区 → 杭州西湖）。"""
    core = _without_province(value) or value
    return re.sub(r"(?:自治区|省|市|区|县|旗)", "", core)


_ADMIN_SUFFIXES = ("省", "市", "区", "县", "旗")


def _admin_suffix(value: str) -> str:
    """地区名结尾的行政区划后缀；没写后缀时返回空串。"""
    match = re.search(r"(?:自治区|省|市|区|县|旗)$", _region_compact(value))
    return match[0] if match else ""


def _key_boundary_match(text: str, key: str, asked_suffix: str = "") -> bool:
    """地名主干在原文里结束于空白或同级行政区划后缀时，才属于同一地区。

    页面上的「杭州湾新区」虽然以「杭州」开头，但它不是杭州市的下辖区县；
    只有「浙江 杭州 西湖区」这种有分隔的地名序列才允许按主干比较，
    而「北京 朝阳区」的后缀是区，与请求的市名后缀冲突，是另一个地方。
    """
    positions = [index for index, char in enumerate(text) if not char.isspace()]
    compact = "".join(text[index] for index in positions)
    start = 0
    while (found := compact.find(key, start)) != -1:
        end = found + len(key)
        last = positions[end - 1]
        following = text[last + 1] if last + 1 < len(text) else ""
        if not following or following.isspace():
            return True
        after = compact[end] if end < len(compact) else ""
        if after and after in _ADMIN_SUFFIXES and (
            not asked_suffix or after == asked_suffix
        ):
            return True
        start = found + 1
    return False


def _covers_prefix(scope: str, asked: str) -> bool:
    """asked 是页面上更粗或更细的地名时，只有行政区划边界处才算同一地区。"""
    if not scope.startswith(asked):
        return False
    if (
        len(scope) == len(asked)
        or asked.endswith(_ADMIN_SUFFIXES)
        # 「上海」「北京」这类省级名后面可以直接跟区县（上海浦东新区）。
        or asked in _PROVINCE_NAMES
    ):
        return True
    # 「杭州」不能命中「杭州湾新区」，必须落在市/区/县等行政区划名之后。
    return scope[len(asked)] in "省市辖区县旗"


def region_covers(requested: str, observed: object) -> bool:
    """详情页地址比请求更具体时，可用该页面地址的运费作为请求地区的证据。"""
    if not isinstance(observed, str):
        return False
    asked = _region_compact(requested)
    shown = _region_compact(observed)
    if not asked:
        return False
    if shown == asked or (len(shown) > len(asked) and _covers_prefix(shown, asked)):
        return True
    # 页面只写到市（浙江省杭州市），请求写到区县（杭州市西湖区）时，
    # 页面给出的运费覆盖该市所有区县，可以直接作为请求地区的证据；
    # 页面只写到省或直辖市名（上海）时仍算过粗，继续待确认。
    city_level = shown.endswith(("市", "区", "县", "旗"))
    if city_level and asked.startswith(shown):
        return True
    core = _without_province(shown)
    if core.endswith(("市", "区", "县", "旗")) and asked.startswith(core):
        return True
    # 请求自己带省份时（浙江省杭州市 / 浙江 杭州）要先去掉省份再比，
    # 否则同一城市只因多写了省名就被判成不一致。
    bare = _without_province(asked)
    if bare and _covers_prefix(core or shown, bare):
        return True
    # 页面地区带省份前缀时（浙江省杭州市西湖区），请求可只写「杭州市西湖区」。
    if len(asked) >= 4 and asked in shown:
        return True
    # 请求只写到城市或区县名（如「杭州」「西湖」）时，页面带省市前缀的同一地区仍可用。
    if len(asked) >= 2 and any(
        shown.endswith(asked + suffix) for suffix in ("市", "区", "县", "旗")
    ):
        return True
    if len(asked) >= 3 and shown.endswith(asked):
        return True
    # 页面把省市连写而不带「市」（浙江 杭州 西湖区）时，按去掉行政区划后缀的地名主干比较：
    # 地址行总是省→市→区排列，城市名在前，因此主干一致且落在分隔或区划边界上才算同一地区。
    key = _region_key(asked)
    if not key or not _region_key(shown).startswith(key):
        return False
    if _region_key(shown) == key:
        # 「朝阳市」与「朝阳区」是两地同名，后缀不同时不能复用页面运费。
        shown_suffix = _admin_suffix(observed)
        asked_suffix = _admin_suffix(asked)
        return not (asked_suffix and shown_suffix and asked_suffix != shown_suffix)
    return _key_boundary_match(observed, key, _admin_suffix(asked))


def _region_boundary_match(shown: str, asked: str) -> bool:
    """请求地区落在完整地址的行政区划边界上时才算同一地区。

    地址行前面常带省/市前缀（浙江省杭州市西湖区文三路88号），调用方也可能只写到
    区县（西湖区）；只有出现在省/市/区等边界处才算同一地区，避免「杭州」命中
    「杭州湾新区」这类同名前缀。
    """
    start = 0
    while (index := shown.find(asked, start)) != -1:
        before = shown[index - 1] if index else ""
        after = shown[index + len(asked):index + len(asked) + 1]
        if not before or before in _ADMIN_SUFFIXES:
            if (
                not after
                or after in _ADMIN_SUFFIXES
                or asked.endswith(_ADMIN_SUFFIXES)
                # 「上海」「北京」这类省级名后可以直接跟区县（上海浦东新区）。
                or asked in _PROVINCE_NAMES
            ):
                return True
        start = index + 1
    return False


def region_in_address(requested: str, address: str) -> bool:
    """完整地址行里包含请求地区时才算同一地区，用于核对整条收货地址。"""
    asked = _region_compact(requested)
    shown = _region_compact(address)
    if not asked or not shown:
        return False
    if _region_boundary_match(shown, asked):
        return True
    if asked.endswith(_ADMIN_SUFFIXES) and len(asked) >= 3 and asked in shown:
        # 地址把市名连写而不带「市」（浙江杭州西湖区）时，区县名本身仍能定位到该地区。
        return True
    key = _region_key(asked)
    if not key or not _region_key(shown).startswith(key):
        return False
    if _region_key(shown) == key:
        # 「朝阳市」与「朝阳区」是两地同名，后缀不同时不能当作同一地区。
        shown_suffix = _admin_suffix(address)
        asked_suffix = _admin_suffix(asked)
        return not (asked_suffix and shown_suffix and asked_suffix != shown_suffix)
    return _key_boundary_match(address, key, _admin_suffix(asked))


_STOCK_WARNINGS = (
    "即将售罄", "仅剩少量", "库存紧张", "库存告急", "即将售完",
    "库存不足", "仅剩几件", "库存不多", "数量有限", "所剩不多",
)


def _stock_hint(prices: object) -> str | None:
    """页面只给出库存紧张提示时，复核项应引用原提示而不是笼统说未读到库存。"""
    if low_stock := _low_stock_label(prices):
        return low_stock[0]
    if not isinstance(prices, dict):
        return None
    label = prices.get("stock_label")
    if not isinstance(label, str) or not label.strip():
        return None
    text = label.strip()
    return text if any(warning in text for warning in _STOCK_WARNINGS) else None


def _canonical_attribute(value: str) -> str:
    """统一全半角、大小写、空白与容量后缀，避免同义规格被当作不符。"""
    text = re.sub(r"[\s\-‐‑_]+", "", unicodedata.normalize("NFKC", value).casefold())
    text = re.sub(r"(?<=\d)(gb|g)(?![a-z0-9])", "g", text)
    return re.sub(r"(?<=\d)(tb|t)(?![a-z0-9])", "t", text)


def sku_attributes_match(requested: dict[str, str], observed: dict[str, str]) -> bool:
    normalized = {
        _canonical_attribute(key): _canonical_attribute(value)
        for key, value in observed.items()
    }
    return all(
        normalized.get(_canonical_attribute(key)) == _canonical_attribute(value)
        for key, value in requested.items()
    )


def _selected_covers_request(sku: SKU, request: PurchaseRequirements) -> bool:
    """页面选项比采购值更长时，只要包含同一规格词就按同一规格处理。

    规格面板常把型号和卖点写在一起（如「RTX3060 12G 黑金至尊」），
    采购条件只写「RTX 3060」时不能因此判定冲突；「3060」仍不会命中「3060Ti」。
    """
    if not request.sku or any(key not in sku.attributes for key in request.sku):
        return False
    return all(
        _contains_title_term(
            _canonical_attribute(sku.attributes[key]), _canonical_attribute(value)
        )
        for key, value in request.sku.items()
    )


def note_option_selection(
    product: Product, request: PurchaseRequirements, supported: bool
) -> None:
    """按平台能力说明规格选择动作，避免给出该平台做不到的下一步。"""
    evidence = product.purchase_evidence.get("sku")
    if evidence is None or evidence.status == "confirmed":
        return
    prefix = request.sku_option_prefix
    if prefix and not supported:
        reason = (
            "该平台不支持按 purchase.sku_option_prefix 自动选择规格；"
            "请在详情页手动选择目标规格后重新核价"
        )
    elif prefix:
        reason = f"未能按「{prefix}」选中目标规格；请在详情页手动选择后重新核价"
    elif supported and evidence.status == "rejected":
        reason = (
            (evidence.reason or "当前选中规格与采购条件冲突")
            + "；也可用 purchase.sku_option_prefix 指定目标规格文案后重新核价"
        )
    else:
        return
    product.purchase_evidence["sku"] = evidence.model_copy(update={"reason": reason})


def verification_priority(
    product: Product, request: PurchaseRequirements
) -> tuple[int, int, bool, float]:
    """列表线索决定查看顺序，商品资格仍须由详情证据确认。"""
    exact = 0
    hints = 0
    title = unicodedata.normalize("NFKC", product.title).casefold()
    for key, value in request.sku.items():
        normalized = unicodedata.normalize("NFKC", value).strip().casefold()
        if not normalized:
            continue
        observed = product.specifications.get(key)
        if isinstance(observed, str) and _canonical_attribute(observed) == _canonical_attribute(
            value
        ):
            exact += 1
        else:
            pattern = re.escape(normalized)
            if gpu := re.fullmatch(r"rtx[\s-]*(\d{4})", normalized):
                pattern = rf"rtx[\s-]*{gpu[1]}(?![\s-]*(?:ti|super))"
            elif key == "显存" and (memory := re.fullmatch(r"(\d{1,2})\s*gb?", normalized)):
                pattern = rf"{memory[1]}\s*gb?"
            if re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", title):
                hints += 1
    price = product.display_price
    return (-exact, -hints, price is None, price if price is not None else math.inf)


# 显卡等二手市场的标题很少直写「二手」，多写成色（9成新/99新）或「矿卡」；
# 这些写法同样是页面原文给出的新旧状态，不能一律当作未写明。
_CONDITION_MARKERS = (
    (
        "used",
        (
            "二手",
            r"[0-9一二三四五六七八九]{1,3}(?:\.\d)?\s*成新",
            r"(?<!\d)[789]\d新(?!\d)",
            "矿卡",
            # 「拆机显卡 / 拆机件」是拆自整机的二手件，「拆机工具」不是。
            r"拆机(?:显卡|卡|件|板)",
        ),
    ),
    ("new", ("全新", "未拆封", "原封未拆")),
)
_NEGATED_MARKERS = ("不是", "并非", "拒绝", "杜绝", "非", "不", "无", "没")


# 只处理能按本次订单数值核对的条件：「满99元包邮」「满59元免基础运费」「满2件包邮」。
# 「满99包邮」没有单位、「限时/新客/首单包邮」依赖资格，都保持待确认。
_CONDITIONAL_FREE_SHIPPING = re.compile(
    r"满\s*(?:(?P<amount>\d+(?:\.\d+)?)\s*元|(?P<count>\d+)\s*(?:件|个|套))"
    r"\s*(?:包邮|免(?:基础)?运费|免邮)"
)


def _resolve_conditional_delivery(
    product: Product,
    detail: ProductDetail,
    evidence: dict[str, PurchaseEvidence],
    request: PurchaseRequirements,
    sku: SKU,
    packages: int | None,
    observed_region: object,
    text: object,
) -> None:
    """有条件免邮在本次订单已满足时按包邮核价，未满足时写明差额而不是笼统待确认。"""
    delivery = evidence.get("delivery")
    if (
        not isinstance(text, str) or not text
        or delivery is None or delivery.status != "unknown"
        or text not in (delivery.reason or "")
        or packages is None or packages <= 0
        or not isinstance(observed_region, str) or not observed_region
        or request.region is None or not region_covers(request.region, observed_region)
    ):
        return
    match = _CONDITIONAL_FREE_SHIPPING.search(unicodedata.normalize("NFKC", text))
    if match is None:
        return
    satisfied = False
    if amount := match["amount"]:
        # 门槛按商品金额判断，运费本身不计入；价格未核实时不推断门槛是否满足。
        if not sku.price_verified or sku.price is None:
            return
        subtotal = Decimal(str(sku.price)) * packages
        threshold = Decimal(amount)
        satisfied = subtotal >= threshold
        order_text = f"本次商品金额 ¥{subtotal:.2f}"
        gap = f"，还差 ¥{threshold - subtotal:.2f} 才满足该条件" if not satisfied else ""
    else:
        threshold_count = int(match["count"])
        satisfied = packages >= threshold_count
        order_text = f"本次购买 {packages} 件"
        gap = (
            f"，还差 {threshold_count - packages} 件才能满足该条件"
            if not satisfied
            else ""
        )
    where = f"地址摘要唯一匹配{observed_region}"
    if satisfied:
        evidence["delivery"] = delivery.model_copy(update={
            "status": "confirmed",
            "reason": f"页面配送写「{text}」，{where}；{order_text}已满足该条件，按包邮核价",
        })
        product.specifications["verified_delivery_region"] = observed_region.strip()
        product.shipping = 0.0
        detail.shipping = 0.0
    else:
        evidence["delivery"] = delivery.model_copy(update={
            "reason": (
                f"页面配送写「{text}」，{where}；{order_text}{gap}，"
                "需确认该笔订单的实际运费，或调整 purchase.quantity 后重试"
            ),
        })


def _negated_marker(text: str, start: int) -> bool:
    """否定写法（非矿卡、不是全新、拒绝矿卡）不能当作该状态的标记。"""
    window = text[max(0, start - 4):start]
    return any(window.endswith(word) for word in _NEGATED_MARKERS)


def _stated_condition(text: str) -> tuple[str, str] | None:
    """页面原文写明新旧时返回（状态，原文标记），两种说法同时出现或只有否定写法时读不出。"""
    text = unicodedata.normalize("NFKC", text)
    stated: dict[str, str] = {}
    for value, markers in _CONDITION_MARKERS:
        for marker in markers:
            for match in re.finditer(marker, text):
                if match.start() and _negated_marker(text, match.start()):
                    continue
                stated.setdefault(value, match.group(0))
    return next(iter(stated.items())) if len(stated) == 1 else None


def collect_purchase_evidence(
    product: Product, detail: ProductDetail, skus: list[SKU], request: PurchaseRequirements,
    *, card_relocated: bool = False,
) -> None:
    """只采用指定规格以及可追溯的详情证据。"""
    evidence = dict(detail.purchase_evidence)
    product.actual_price = None
    product.unit_price = None
    product.shipping = None
    product.purchase_price = None
    product.price_verified = False
    product.specifications.pop("verified_delivery_region", None)
    product.specifications.pop("verified_sku_attributes", None)
    product.specifications.pop("verified_sku_option", None)
    product.specifications.pop("verified_condition", None)
    product.specifications.pop("purchase_stock", None)
    product.specifications.pop("observed_stock", None)
    prices = detail.specifications.get("observed_sku_prices")
    if prices:
        product.specifications["observed_sku_prices"] = prices
    else:
        product.specifications.pop("observed_sku_prices", None)
    if terms := detail.specifications.get("observed_store_terms"):
        product.specifications["observed_store_terms"] = terms
    else:
        product.specifications.pop("observed_store_terms", None)
    if hardware := detail.specifications.get("observed_hardware_specs"):
        product.specifications["observed_hardware_specs"] = hardware
    else:
        product.specifications.pop("observed_hardware_specs", None)
    evidence.pop("total", None)
    if evidence.get("sku", PurchaseEvidence()).status != "rejected":
        evidence.pop("sku", None)
    evidence.pop("stock", None)
    evidence.pop("quantity", None)
    if request.region is None:
        evidence.pop("delivery", None)
    else:
        observed_region = detail.specifications.get("delivery_region")
        matched_region = (
            observed_region if region_covers(request.region, observed_region) else None
        )
        if matched_region is None:
            evidence.pop("delivery", None)
            if isinstance(observed_region, str) and observed_region:
                evidence["delivery"] = PurchaseEvidence(
                    status="unknown", source=detail.data_source,
                    checked_at=detail.collected_at,
                    reason=(
                        f"详情页配送地区为「{observed_region}」，"
                        f"与请求的「{request.region}」不一致；"
                        f"可将 purchase.region 设为「{observed_region}」重新核价"
                    ),
                )
        elif (
            (delivery := evidence.get("delivery")) is not None
            and delivery.status == "confirmed"
            and _fresh(delivery, datetime.now(UTC), request.evidence_max_age_seconds)
        ):
            product.specifications["verified_delivery_region"] = matched_region.strip()
            product.shipping = detail.shipping
    if "condition" not in evidence:
        stated = _stated_condition(" ".join(
            [detail.title]
            + [sku.sku_id for sku in skus if sku.selected is True and sku.sku_id]
        ))
        if stated is not None:
            # 淘宝等页面没有新旧字段时，标题或已选规格写明「二手」「全新」也是页面原文证据。
            observed, marker = stated
            detail.specifications["condition"] = observed
            detail.specifications["condition_marker"] = marker
            evidence["condition"] = PurchaseEvidence(
                status="confirmed", source=detail.data_source,
                checked_at=detail.collected_at, observed=observed,
                reason=(
                    f"详情页原文写明「{marker}」，据此确认商品为"
                    + ("二手" if observed == "used" else "全新")
                ),
            )
    if request.condition:
        condition_evidence = evidence.get("condition")
        observed = detail.specifications.get("condition")
        if condition_evidence and condition_evidence.status == "confirmed":
            if observed in ("new", "used") and observed != request.condition:
                labels = {"new": "全新", "used": "二手"}
                marker = detail.specifications.get("condition_marker")
                # 成色写法（9成新/99新）本身说明不了旧到什么程度，把原文一起写进原因。
                quoted = (
                    f"（原文「{marker}」）"
                    if isinstance(marker, str) and marker and marker not in ("二手", "全新")
                    else ""
                )
                evidence["condition"] = condition_evidence.model_copy(update={
                    "status": "rejected",
                    "reason": (
                        f"详情页标注商品为{labels[observed]}{quoted}，"
                        f"与采购条件「{labels[request.condition]}」不符"
                    ),
                })
            elif observed == request.condition:
                product.specifications["verified_condition"] = observed
            else:
                evidence.pop("condition", None)
    page_condition = detail.specifications.get("condition")
    if (
        page_condition in ("new", "used")
        and evidence.get("condition", PurchaseEvidence()).status == "confirmed"
    ):
        # 页面写明新旧状态时一并写进建议，避免把二手报价当成全新下单。
        product.specifications["verified_condition"] = page_condition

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
            observed=detail.product_id,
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
            observed=detail.product_id,
            reason="当前唯一 OCR 卡片的标题与回验商品详情相符",
        )
    elif (
        not listed_id and card_relocated and product.platform == detail.platform == "jd"
        and product.data_source == detail.data_source == "accessibility" and detail.product_id
        and evidence.get("identity", PurchaseEvidence()).status != "rejected"
        and evidence.get("link", PurchaseEvidence()).status == "confirmed"
        and _same_jd_title(product, detail)
    ):
        evidence["identity"] = PurchaseEvidence(
            status="confirmed", source="accessibility", checked_at=detail.collected_at,
            observed=detail.product_id,
            reason="唯一定位的京东列表卡片与回验商品详情的完整标题一致",
        )
    elif "identity" not in evidence:
        if not detail.product_id:
            if listed_id and not card_relocated:
                reason = (
                    "详情页未读到商品编号，无法确认与输入链接为同一商品；"
                    "可换用能显示商品编号的商品链接复核"
                )
            else:
                reason = (
                    "详情页未读到商品编号，无法核对列表与详情的商品身份；"
                    "可用 verifyPrice 打开商品链接复核"
                )
        elif not listed_id:
            reason = (
                "列表卡片未带商品编号，无法与详情编号比对；"
                "可用 verifyPrice 打开商品链接复核"
            )
        else:
            reason = ""
        if reason:
            evidence["identity"] = PurchaseEvidence(
                status="unknown", source=detail.data_source,
                checked_at=detail.collected_at, reason=reason,
            )
    if evidence.get("identity", PurchaseEvidence()).status == "confirmed":
        if _informative_title(detail.title):
            product.title = detail.title
        product.shop_name = detail.shop_name or product.shop_name
    if (
        "link" not in evidence
        and not detail.product_id
        and _valid_link(product.product_url or detail.product_url)
    ):
        # 页面没有商品编号时链接无法与详情对上，直接说明缺口，别再让调用方试一次同样的入口。
        origin = "列表卡片" if card_relocated else "输入链接"
        evidence["link"] = PurchaseEvidence(
            status="unknown", source=detail.data_source, checked_at=detail.collected_at,
            reason=(
                f"已从{origin}打开详情，但页面未读取到商品编号，"
                "无法确认该链接与详情为同一商品"
            ),
        )
    if any(evidence.get(key, PurchaseEvidence()).status == "rejected"
           for key in ("identity", "sku")):
        product.purchase_evidence = evidence
        return

    matches = [sku for sku in skus if sku_attributes_match(request.sku, sku.attributes)]
    selected = [
        sku for sku in matches if sku.selected is True and (
            request.sku_option_prefix is None
            or sku_option_matches(sku.sku_id, request.sku_option_prefix)
        )
    ]
    sku = selected[0] if len(selected) == 1 else None
    explicitly_selected = [option for option in skus if option.selected is True]
    if sku is None and len(explicitly_selected) == 1:
        covered = explicitly_selected[0]
        if (
            request.sku_option_prefix is None
            or sku_option_matches(covered.sku_id, request.sku_option_prefix)
        ) and _selected_covers_request(covered, request):
            # 页面选项文案更长（如「RTX3060 12G 黑金至尊」）但覆盖了采购值时，
            # 选中的就是目标规格，继续核价而不是当成规格冲突排除。
            sku = covered
    observed_keys = sorted({key for option in skus for key in option.attributes})
    normalized_keys = {_canonical_attribute(key) for key in observed_keys}
    # 请求里的键名在页面属性里完全不存在时，改规格值也匹配不上，先指出真实键名。
    absent_keys = [
        key for key in request.sku
        if _canonical_attribute(key) not in normalized_keys
    ]
    if sku is None and skus and absent_keys:
        shown = "、".join(observed_keys) if observed_keys else "空"
        if len(explicitly_selected) > 1:
            current = "；详情页有多个规格同时处于选中状态"
        elif explicitly_selected:
            current = f"；当前选中「{explicitly_selected[0].sku_id}」"
        else:
            current = "；且详情页未读取到已选规格"
        evidence["sku"] = PurchaseEvidence(
            source=detail.data_source, checked_at=detail.collected_at,
            reason=(
                f"详情页规格属性为「{shown}」，未包含 purchase.sku 的"
                f"「{'、'.join(absent_keys)}」{current}；"
                "请按页面实际键名调整 purchase.sku 后重试"
            ),
        )
    elif sku is None and len(explicitly_selected) == 1 and any(
        key in explicitly_selected[0].attributes and explicitly_selected[0].attributes[key] != value
        for key, value in request.sku.items()
    ):
        evidence["sku"] = PurchaseEvidence(
            status="rejected", source=detail.data_source, checked_at=detail.collected_at,
            reason="当前选中规格与采购条件冲突；请在详情页改选目标规格后重新核价",
        )
    elif sku is None and request.sku_option_prefix:
        evidence["sku"] = PurchaseEvidence(
            source=detail.data_source, checked_at=detail.collected_at,
            reason=f"未核实当前所选项以「{request.sku_option_prefix}」开头",
        )
    elif sku is None:
        if len(explicitly_selected) == 1:
            reason = (
                f"当前选中「{explicitly_selected[0].sku_id}」不符合采购条件，"
                "请核对所选规格后重试"
            )
        elif explicitly_selected:
            reason = "详情页有多个规格同时处于选中状态，无法确认目标规格"
        else:
            reason = "详情页未读取到已选规格，请先选择目标规格后重试"
        evidence["sku"] = PurchaseEvidence(
            source=detail.data_source, checked_at=detail.collected_at, reason=reason,
        )
    if sku is not None:
        title_is_product = _informative_title(detail.title)
        missing_terms = _missing_detail_terms(
            detail.title if title_is_product else "", sku, request,
        )
        if missing_terms:
            terms = "、".join(missing_terms)
            if title_is_product:
                reason = f"详情标题与已选规格均未包含必要条件：{terms}"
            elif detail.title.strip():
                reason = (
                    f"详情页标题「{detail.title.strip()}」不是商品标题，"
                    f"已选规格也未包含必要条件：{terms}；需在详情页选中目标规格后重试"
                )
            else:
                reason = (
                    f"详情页未读到商品标题，已选规格也未包含必要条件：{terms}；"
                    "需在详情页选中目标规格后重试"
                )
            evidence["sku"] = PurchaseEvidence(
                source=detail.data_source,
                checked_at=detail.collected_at,
                reason=reason,
            )
            evidence["total"] = PurchaseEvidence(
                source=detail.data_source,
                checked_at=detail.collected_at,
                reason="所选规格未确认满足必要标题条件，需重新核对规格和总价",
            )
            sku = None
    if sku is not None:
        product.specifications["verified_sku_attributes"] = dict(sku.attributes)
        if option := _observed_sku_option(detail, sku):
            # 回显页面上真实可点的规格文案，避免同类多品牌行里选错一项。
            product.specifications["verified_sku_option"] = option
        evidence["sku"] = PurchaseEvidence(
            status="confirmed", source=detail.data_source, checked_at=detail.collected_at
        )
        detail_unit = detail.specifications.get("quantity_unit")
        unit_hint = detail_unit if isinstance(detail_unit, str) else None
        package_quantity = package_in_request_units(sku, request, unit_hint)
        packages = _package_count(request, package_quantity)
        _resolve_conditional_delivery(
            product, detail, evidence, request, sku, packages,
            detail.specifications.get("delivery_region"),
            detail.specifications.get("delivery_condition"),
        )
        low_stock = _low_stock_label(prices)
        stock_limit = (
            _low_stock_limit(low_stock, sku, unit_hint) if low_stock is not None else None
        )
        # 可购包数换算成采购单位，建议里的数量才和 purchase.quantity 同一口径。
        advice = _purchasable_advice(stock_limit, package_quantity, request)
        page_stock = detail.specifications.get("available_packages")
        known_stock = page_stock if type(page_stock) is int else sku.stock_count
        if sku.available is not None:
            evidence["stock"] = PurchaseEvidence(
                status="confirmed" if sku.available else "rejected",
                source=detail.data_source,
                checked_at=detail.collected_at,
            )
            if sku.available and known_stock is not None and packages is not None and (
                known_stock < packages
            ):
                # 页面写明可购件数时，库存不足与价格能否核出来无关，按实际件数先排除。
                evidence["stock"] = PurchaseEvidence(
                    status="rejected",
                    source=detail.data_source,
                    checked_at=detail.collected_at,
                    reason=(
                        f"详情页显示目标规格可购 {known_stock} 件，"
                        f"少于一次购买所需 {packages} 件"
                        if type(page_stock) is int
                        else f"详情页显示目标规格库存 {known_stock} 件，"
                        f"少于一次购买所需 {packages} 件"
                    ),
                )
                product.specifications["observed_stock"] = known_stock
            elif sku.available and low_stock is not None and packages is not None and (
                stock_reason := _low_stock_reason(low_stock, packages, sku, unit_hint)
            ) is not None:
                evidence["stock"] = PurchaseEvidence(
                    status="unknown",
                    source=detail.data_source,
                    checked_at=detail.collected_at,
                    reason=f"{stock_reason}；{advice}" if advice else stock_reason,
                )
                if stock_limit:
                    product.specifications["observed_stock"] = stock_limit
        elif (stock_hint := _stock_hint(prices)) is not None:
            # 面板只给「仅剩3件」这类提示时，直接说明一次还能买几件，便于调整采购量。
            evidence["stock"] = PurchaseEvidence(
                source=detail.data_source,
                checked_at=detail.collected_at,
                reason=_stock_hint_reason(stock_hint, packages, stock_limit, advice),
            )
            if packages is not None and stock_limit is not None:
                # 不管提示数量够不够，记下页面可购包数，下一步直接引用同一句换算结果。
                product.specifications["observed_stock"] = stock_limit
        else:
            evidence["stock"] = PurchaseEvidence(
                source=detail.data_source,
                checked_at=detail.collected_at,
                reason="详情页未读到目标规格的库存状态，请在规格面板确认有货",
            )
        quantity_gap = (
            quantity_gap_reason(sku, request, unit_hint)
            if request.unit is not None and package_quantity is None
            else None
        )
        if request.unit is not None and package_quantity is not None:
            evidence["quantity"] = PurchaseEvidence(
                status="confirmed", source=detail.data_source, checked_at=detail.collected_at
            )
        elif quantity_gap:
            evidence["quantity"] = PurchaseEvidence(
                status="unknown",
                source=detail.data_source,
                checked_at=detail.collected_at,
                reason=quantity_gap,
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
            if total and package_price is not None and shipping is not None and packages:
                if known_stock is not None and evidence["stock"].status == "confirmed":
                    # 已核实库存时把剩余件数留给建议，用户下单前能确认一次购买是否够数。
                    product.specifications["purchase_stock"] = known_stock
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
        if "total" not in evidence:
            checks = []
            if not sku.price_verified or sku.price is None:
                label = prices.get("price_label") if isinstance(prices, dict) else None
                if isinstance(label, str) and any(
                    term in label for term in ("拼团", "拼单")
                ):
                    checks.append(f"页面展示「{label}」价，需确认该价格是否适用及能否单独下单")
                elif isinstance(label, str) and any(
                    term in label for term in ("PLUS", "会员", "新人", "券", "加补", "补贴")
                ):
                    checks.append(f"核实当前账号能否使用「{label}」，或读取普通售价")
                else:
                    # 面板读到了价格但没能核实为所选规格的普通售价时，引用页面金额，
                    # 用户可以直接对照面板确认，而不是重新找一遍价格。
                    shown = prices.get("prominent_price") if isinstance(prices, dict) else None
                    if isinstance(shown, str) and shown:
                        source = f"（{label}）" if isinstance(label, str) and label else ""
                        checks.append(
                            f"页面显示 {shown}{source}，需确认该价格适用于所选规格"
                        )
                    else:
                        checks.append("核实所选规格的实际单价")
            if delivery is None or delivery.status != "confirmed":
                # 页面已写明具体原因（如「满99包邮」）时直接引用，不再让用户重找运费。
                checks.append(
                    delivery.reason
                    if delivery is not None and delivery.reason
                    else "核实目标地区配送及运费"
                )
            elif detail.shipping is None:
                checks.append("核实目标地区实际运费")
            if package_quantity is None:
                checks.append(quantity_gap or "核实所选规格的每件数量和单位")
            if checks:
                evidence["total"] = PurchaseEvidence(
                    status="unknown", source=detail.data_source, checked_at=detail.collected_at,
                    reason="；".join(checks),
                )
    if detail.product_url:
        product.product_url = detail.product_url
    if sku is None and isinstance(prices, dict) and prices.get("price_label") == "发起拼单":
        evidence["total"] = PurchaseEvidence(
            status="unknown", source=detail.data_source, checked_at=detail.collected_at,
            reason="页面展示拼团价，需核对所选规格、是否适用拼团价及目标地区实际运费",
        )
    product.purchase_evidence = evidence


def _same_jd_title(product: Product, detail: ProductDetail) -> bool:
    def normalize(value: str) -> str:
        return "".join(unicodedata.normalize("NFKC", value).casefold().split())

    shop = product.shop_name
    if shop and shop != "逛过的店" and detail.shop_name and shop != detail.shop_name:
        return False
    title = normalize(product.title)
    return len(title) >= 14 and title == normalize(detail.title)


def _same_ocr_listing(product: Product, detail: ProductDetail) -> bool:
    def normalize(value: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())

    if product.shop_name and detail.shop_name and product.shop_name != detail.shop_name:
        return False
    title = normalize(re.sub(r"^[:：]\s*\S+\s+", "", product.title))
    detail_title = normalize(detail.title)
    return len(title) >= 14 and detail_title.startswith(title)


_EMPTY_HINTS = {
    "budget": "所有已核实候选都超出预算，可提高 purchase.max_total 后重试",
    "missing_title_terms": (
        "候选标题均未包含必要条件，可放宽 purchase.required_title_terms 或改用 verifyPrice 复核链接"
    ),
    "identity": (
        "候选均无法确认与列表是同一商品，"
        "可重新检索并定位卡片后再核价，或用商品链接调用 verifyPrice 复核"
    ),
    "link": (
        "候选均未能核实为可打开的商品链接，"
        "可重新检索该商品并定位卡片后核价，或补充有效的 https 商品链接后用 verifyPrice 复核"
    ),
    "sku": "候选所选规格均不符合条件，可调整 purchase.sku 或 purchase.sku_option_prefix 后重试",
    "stock": (
        "候选目标规格无货或库存不足，"
        "可减少 purchase.quantity、放宽规格或更换关键词后重试"
    ),
    "delivery": "候选在目标地区均不可配送，可更换收货地区或关键词后重试",
    "quantity": "候选均无法确认单件数量与单位，可补充 purchase.unit 或改用链接复核",
    "condition": "候选新旧状态均不符合条件，可放宽 purchase.condition 后重试",
    "promotion_eligibility": "候选只有满足优惠资格才在预算内，可确认账户资格后重试",
}

# 首条建议之外的其余排除原因，用同一句话的短标签一次说清，避免下一轮才发现另一个缺口。
_REASON_LABELS = {
    "budget": "超出预算",
    "missing_title_terms": "标题缺少必要条件",
    "identity": "无法确认与列表是同一商品",
    "link": "链接无法回验",
    "sku": "规格不符",
    "stock": "库存不足",
    "delivery": "目标地区不可配送",
    "quantity": "单件数量无法确认",
    "condition": "新旧状态不符",
    "promotion_eligibility": "只有满足优惠资格才在预算内",
}


def _reason_label(key: str) -> str:
    if key.startswith("service:"):
        return f"不支持「{key.removeprefix('service:')}」"
    return _REASON_LABELS.get(key, key)


def _other_reason_note(
    counts: Counter[str], chosen: str, explained: set[str] | frozenset[str] = frozenset()
) -> str:
    """首条建议已覆盖某个原因时，把其余原因一并列出，不留到下一轮。"""
    labels = [
        _reason_label(key)
        for key, _ in counts.most_common()
        if key != chosen and key not in explained
    ]
    if not labels:
        return ""
    # 同一候选可能同时因两个原因被排除，这里不区分是否同一个候选。
    return f"；同时还有候选因{'、'.join(labels)}未通过"


def _purchase_reason_counts(excluded: list[ExcludedItem]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for item in excluded:
        if not item.reason.startswith("purchase:"):
            continue
        for key in item.reason.removeprefix("purchase:").split(","):
            counts[key] += 1
    return counts


def _rejected_note(
    excluded: list[ExcludedItem], explained: set[str] | frozenset[str] = frozenset()
) -> str:
    """有待确认项时也说明被排除的候选，避免只按待确认项复核而漏掉其余报价。"""
    rejected = [item for item in excluded if item.reason.startswith("purchase:")]
    if not rejected:
        return ""
    counts = [
        (key, count)
        for key, count in _purchase_reason_counts(rejected).most_common()
        if key not in explained
    ]
    if not counts:
        return ""
    if len(counts) > 1:
        # 多种排除原因同时存在时给出各自涉及的候选数，用户才知道先放宽哪一项。
        labels = "、".join(f"{_reason_label(key)}（{count} 个）" for key, count in counts)
    else:
        labels = _reason_label(counts[0][0])
    return f"；另有 {len(rejected)} 个候选已排除：{labels}"


# 本地 filters 的排除原因：采购模式的价格、品牌等条件留到核价后，其余筛除也要能说明原因。
_FILTER_REASON_LABELS = {
    "price_above_max": "价格高于上限",
    "price_below_min": "价格低于下限",
    "brand_unverified": "品牌无法核实",
    "brand_mismatch": "品牌不符",
    "weight_unverified": "重量无法核实",
    "weight_mismatch": "重量不符",
    "quantity_unverified": "数量无法核实",
    "quantity_below_min": "数量低于下限",
    "excluded_keyword": "命中排除关键词",
}


def _filtered_reason_labels(excluded: list[ExcludedItem]) -> list[str]:
    """按出现顺序列出本地筛选原因，供空结果说明真实缺口。"""
    labels: list[str] = []
    for item in excluded:
        if item.reason.startswith("purchase:"):
            continue
        label = _FILTER_REASON_LABELS.get(item.reason)
        if label and label not in labels:
            labels.append(label)
    return labels


def _only_mixed_stock_and_budget(excluded: list[ExcludedItem]) -> bool:
    """每个被排除的候选都同时缺货且超预算时，单独调整其中一项都成交不了。"""
    reasons = [
        set(item.reason.removeprefix("purchase:").split(","))
        for item in excluded
        if item.reason.startswith("purchase:")
    ]
    return bool(reasons) and all(keys == {"stock", "budget"} for keys in reasons)

# verifyPrice 只核一个链接，不能建议"重新检索卡片"或再用 verifyPrice 复核自己。
_DIRECT_EMPTY_HINTS = {
    "identity": "该链接打开的商品与链接编号不同，请核对链接是否指向目标商品后重新核价",
    "link": "该链接未能核实为可打开的商品，请核对链接后重新核价",
    "missing_title_terms": "可放宽 purchase.required_title_terms 后重新核价",
    "sku": "该链接所选规格与采购条件不符，可调整 purchase.sku 或放宽规格条件后重新核价",
    "condition": "该链接标注的新旧状态与采购条件不符，可放宽 purchase.condition 后重新核价",
    "promotion_eligibility": "该链接只有满足优惠资格才在预算内，可确认账户资格后重新核价",
}

# 采购量已是最小 1 件时，「减少 purchase.quantity」无法执行，改为可执行的替代动作。
_EMPTY_STOCK_HINTS = {
    True: (
        "候选目标规格无货或库存不足，"
        "可改选同款其他规格、放宽采购条件或更换关键词后重试"
    ),
    False: _EMPTY_HINTS["stock"],
}

# 未提供收货地区时，「更换收货地区」没有意义，先要求补充地区。
_EMPTY_DELIVERY_HINTS = {
    True: "候选均无法确认可配送，可补充 purchase.region 后重试，或更换关键词",
    False: _EMPTY_HINTS["delivery"],
}


def _quantity_empty_hint(
    request: PurchaseRequirements | None, direct_verify: bool = False
) -> str:
    """单件数量只在指定采购单位时才核，此时「补充 purchase.unit」已无从补起。"""
    if direct_verify:
        # verifyPrice 已经打开过该链接，不能再建议「改用链接复核」。
        return (
            "该链接无法把规格标注换算成 purchase.unit，"
            "可改用页面标注的采购单位，或省略 purchase.unit 按整份规格购买后重新核价"
        )
    if request is not None and request.unit is not None:
        return (
            "候选均无法把规格标注换算成 purchase.unit，"
            "可改用页面标注的采购单位，或省略 purchase.unit 按整份规格购买后重试"
        )
    return _EMPTY_HINTS["quantity"]


def _sku_empty_hint(request: PurchaseRequirements | None) -> str:
    """未指定规格前缀时不建议该字段，避免指向没设置、且未必支持的参数。"""
    if request is not None and request.sku_option_prefix:
        return _EMPTY_HINTS["sku"]
    return "候选所选规格均不符合条件，可调整 purchase.sku 或放宽规格条件后重试"


_COVERAGE_ACTIONS = {
    "time_budget": "因时间预算用完未完成检索，可提高 purchase.timeout_seconds 后重试",
    "paused": "检索被暂停，调用 resumeSearch 续采后继续",
    "cancelled": "检索已取消，需重新发起检索",
    "manual_required": "需人工完成平台验证，完成后调用 resumeSearch 续采",
    "failed": "检索失败，可重试该平台，或用 verifyPrice 复核该平台候选链接",
    "adapter_not_registered": "未注册适配器，需先启用该平台适配器",
    # 扫到数量或页数上限就收尾时，已核实的最低价可能不是全部候选里的最低价。
    "limit": (
        "检索已按 scan_limit 商品数量上限结束，可能还有未扫到的候选，"
        "可提高 purchase.scan_limit 后重试"
    ),
    "max_pages": (
        "检索已按页数上限结束，可能还有未扫到的候选，可提高 purchase.max_pages 后重试"
    ),
}
_COVERAGE_ORDER = tuple(_COVERAGE_ACTIONS)

# 平台在中文建议里统一用 App 名称，避免同一句里出现 taobao 这类内部标识。
_PLATFORM_LABELS = {
    "taobao": "淘宝",
    "jd": "京东",
    "pdd": "拼多多",
    "douyin": "抖音",
    "xianyu": "闲鱼",
    "1688": "1688",
}


def _coverage_action(coverage: dict[str, PurchaseCoverage] | None) -> str | None:
    """平台未完成检索时说明真实阻塞原因，避免误报为未扫描到商品。"""
    if not coverage:
        return None
    blocked: dict[str, list[str]] = {}
    for platform, item in coverage.items():
        if item.stop_reason in _COVERAGE_ACTIONS:
            blocked.setdefault(item.stop_reason, []).append(platform)
    if not blocked:
        return None
    return "；".join(
        f"{'、'.join(_PLATFORM_LABELS.get(platform, platform) for platform in blocked[reason])}"
        f"：{_COVERAGE_ACTIONS[reason]}"
        for reason in _COVERAGE_ORDER
        if reason in blocked
    )


def _order_instruction(choice: PurchaseChoice, stock: int | None = None) -> str:
    """把已核实报价写成一次可直接照做的下单动作。"""
    head = "按已核实报价下单"
    # 跨平台检索时，只有店铺名不足以说明去哪个 App 下单，先把平台写出来。
    platform = _PLATFORM_LABELS.get(choice.platform or "", choice.platform)
    where = [label for label in (platform, choice.shop_name) if label]
    if where:
        head += f"（{'·'.join(where)}）"
    parts = []
    if choice.condition in ("new", "used"):
        # 页面写明的新旧状态直接影响下单判断，放在建议最前面。
        parts.append("商品为" + ("全新" if choice.condition == "new" else "二手"))
    else:
        # 页面未写明新旧时不能默认全新，二手或翻新的差价要在付款前确认。
        parts.append("页面未写明新旧状态，下单前请在详情页确认")
    if choice.sku_option:
        parts.append(f"选择「{choice.sku_option}」")
    elif choice.sku:
        parts.append("选择" + "、".join(f"「{value}」" for value in choice.sku.values()))
    quantity = f"购买 {choice.packages or 1} 件"
    if choice.unit is not None and choice.quantity is not None:
        # 规格是「12瓶/箱」这类组合包装时，写明每件有多少，避免把「2 件」当成 2 瓶。
        each = choice.quantity / choice.packages if choice.packages else None
        if each is not None and each != 1:
            quantity += f"（每件 {each:g} {choice.unit}，共 {choice.quantity:g} {choice.unit}"
        else:
            quantity += f"（共 {choice.quantity:g} {choice.unit}"
        if choice.over_supply:
            quantity += f"，其中超出需求 {choice.over_supply:g} {choice.unit}"
        quantity += "）"
    if stock is not None:
        quantity += f"；页面显示可购 {stock} 件"
    parts.append(quantity)
    if choice.confirmed_services:
        # 用户要求的售后条件已在详情页核实，下单前不必再去确认一遍。
        parts.append(
            "详情页确认支持" + "、".join(f"「{tag}」" for tag in choice.confirmed_services)
        )
    total = f"总价 ¥{choice.total:.2f}"
    region = f"，配送至 {choice.delivery_region}" if choice.delivery_region else ""
    if choice.shipping:
        total += f"（含运费 ¥{choice.shipping:.2f}{region}）"
    else:
        total += f"（包邮{region}）"
    if choice.applied_promotion:
        total += f"，已用优惠「{choice.applied_promotion}」减 ¥{choice.applied_discount:.2f}"
    if choice.unit is not None and choice.unit_price:
        digits = 2 if choice.unit_price >= 0.01 else 4
        total += f"，约合 ¥{choice.unit_price:.{digits}f}/{choice.unit}"
    if choice.conditional_totals:
        # 已核实总价之外还有需确认资格的更低价格时，直接写出价格和条件，
        # 免得用户按较高的总价付完才发现还能再省。
        label, amount = min(choice.conditional_totals.items(), key=lambda item: item[1])
        total += f"；若「{label}」资格可用则总价 ¥{amount:.2f}，需先确认资格"
        if len(choice.conditional_totals) > 1:
            total += f"（另有 {len(choice.conditional_totals) - 1} 个更低价格需确认资格）"
    parts.append(total)
    if choice.product_url:
        # 多卖家同款时只有店铺和规格仍可能点错商品，把已核实的商品链接一并给出。
        parts.append(f"商品链接 {choice.product_url}")
    return "：".join([head, "；".join(parts)])


def verified_next_action(
    choices: list[PurchaseChoice], stock: int | None, notes: str | None = None
) -> str:
    """已核实结果的唯一下一步：把首条报价写成可直接照做的动作，再附其余提示。"""
    instruction = _order_instruction(choices[0], stock)
    if len(choices) > 1:
        # 次低报价的平台、店铺和总价直接写进同一句，用户不必再翻 choices 才能比较。
        runner_up = choices[1]
        where = "·".join(
            label
            for label in (
                _PLATFORM_LABELS.get(runner_up.platform or "", runner_up.platform),
                runner_up.shop_name,
            )
            if label
        )
        quoted = f"{where} ¥{runner_up.total:.2f}" if where else f"¥{runner_up.total:.2f}"
        suffixes = []
        if runner_up.condition in ("new", "used") and runner_up.condition != choices[0].condition:
            # 新旧状态不同却只报价格，会把二手和全新放在一起比，写明状态再比较。
            suffixes.append("全新" if runner_up.condition == "new" else "二手")
        if runner_up.sku_option:
            # 次低报价也要写清点哪一项规格，用户才能不翻 choices 直接照着下单。
            suffixes.append(f"选择「{runner_up.sku_option}」")
        elif runner_up.sku:
            suffixes.append("选择" + "、".join(f"「{value}」" for value in runner_up.sku.values()))
        if runner_up.conditional_totals:
            # 次低报价还有需确认资格的更低价格时一并写出，否则只比已核实总价会看漏。
            label, amount = min(
                runner_up.conditional_totals.items(), key=lambda item: item[1]
            )
            suffixes.append(f"若「{label}」资格可用则 ¥{amount:.2f}")
        if suffixes:
            quoted += f"（{'；'.join(suffixes)}）"
        if len(choices) == 2:
            instruction += f"；另有 1 个已核实报价「{quoted}」，可按总价比较后再下单"
        else:
            instruction += (
                f"；另有 {len(choices) - 1} 个已核实报价，次低为「{quoted}」，"
                "可按总价比较后再下单"
            )
    return f"{instruction}；{notes}" if notes else instruction


def _cheaper_pending(
    pending: list[PurchaseCandidate],
    chosen_total: float | None,
    chosen_platform: str | None = None,
) -> tuple[str, float, str] | None:
    """待确认候选的价格低于已核实总价时，返回店铺、价格与口径，避免把当前报价当成最低价。"""
    if chosen_total is None:
        return None
    cheaper = []
    for item in pending:
        product = item.product
        # 只缺链接回验这类候选已有已核实总价，比列表展示价更可信。
        if product.actual_price is not None:
            price, basis = product.actual_price, "verified"
        elif product.display_price is not None:
            price, basis = product.display_price, "page"
        else:
            continue
        if 0 < price < chosen_total:
            cheaper.append((item, price, basis))
    if not cheaper:
        return None
    item, price, basis = min(
        cheaper, key=lambda candidate: (candidate[1], candidate[2] != "verified")
    )
    label = item.product.shop_name or item.product.title
    platforms = {candidate.product.platform for candidate in pending}
    if item.product.platform and (
        item.product.platform != chosen_platform or len(platforms) > 1
    ):
        # 跨平台检索时只写店铺名说明不了去哪个 App 复核，把平台写在店铺名之前。
        label = f"{_PLATFORM_LABELS.get(item.product.platform, item.product.platform)}·{label}"
    return label, price, basis


def result_next_action(
    status: str,
    pending: list[PurchaseCandidate],
    excluded: list[ExcludedItem],
    omitted: int = 0,
    choices_omitted: int = 0,
    coverage: dict[str, PurchaseCoverage] | None = None,
    request: PurchaseRequirements | None = None,
    stock_limit: float | None = None,
    budget_floor: float | None = None,
    conditional_floor: tuple[str, float] | None = None,
    chosen_total: float | None = None,
    chosen_platform: str | None = None,
    direct_verify: bool = False,
) -> str | None:
    """按整体结果给出唯一下一步，避免只留下逐项原因。"""
    hidden_choices = (
        f"已核实 {choices_omitted} 个可下单报价，但因 limit 未展示；提高 limit 后可获取"
        if choices_omitted
        else None
    )
    blocked = _coverage_action(coverage)
    filtered = _filtered_reason_labels(excluded)
    filtered_note = (
        f"；另有候选未通过本地筛选（{'、'.join(filtered)}），可放宽 filters 后重试"
        if filtered
        else ""
    )
    if status == "verified":
        cheaper = _cheaper_pending(pending, chosen_total, chosen_platform)
        if cheaper and cheaper[2] == "verified":
            cheaper_text = f"（其中「{cheaper[0]}」已核实总价 ¥{cheaper[1]:.2f}，低于该报价）"
        elif cheaper:
            cheaper_text = f"（其中「{cheaper[0]}」页面价 ¥{cheaper[1]:.2f} 低于该总价）"
        else:
            cheaper_text = ""
        return "；".join(
            note
            for note in (
                hidden_choices,
                (
                    # 已展示的待确认项同样要露出来，否则更便宜的候选可能被下单动作盖住；
                    # 价格更低时把店铺和价格写在同一句里，避免把当前报价当成最低价。
                    (
                        f"另有 {len(pending)} 个候选待确认"
                        + cheaper_text
                        + "，可按 pending 的 checks 复核后再比较"
                    )
                    if pending
                    else None
                ),
                (
                    f"另有 {omitted} 个待确认项因 limit 未展示；提高 limit 后可继续复核"
                    if omitted
                    else None
                ),
                (
                    # 更便宜的报价只差数量时给出可成交数量，避免用户以为已没有更低选择。
                    f"另有更便宜报价仅因库存不足未通过，页面最多可购 "
                    f"{stock_limit:g} {request.unit or '件'}，"
                    f"可将 purchase.quantity 调整为 {stock_limit:g} "
                    f"{request.unit or '件'}后重试"
                    if stock_limit is not None and request is not None
                    else None
                ),
                (
                    # 还有候选没核过价时，「最低已核实价」不等于扫到的全部候选最低。
                    # 设置了每页上限时，只提高 verify_limit 不一定能解锁这些候选。
                    "另有候选因核价次数用完未核价，"
                    + (
                        "提高 purchase.verify_per_page 或 verify_limit 后重试"
                        if request is not None and request.verify_per_page is not None
                        else "提高 verify_limit 后重试"
                    )
                    if coverage is not None
                    and any(item.verify_budget_exhausted for item in coverage.values())
                    else None
                ),
                # 已能下单时仍要说明哪个平台没检索完，避免把部分覆盖当成全平台比价。
                blocked,
                (
                    # 本地筛选挡掉的候选同样要露出来，否则「最低已核实价」像全量比价结果。
                    f"另有候选未通过本地筛选（{'、'.join(filtered)}），可放宽 filters 后重试"
                    if filtered
                    else None
                ),
            )
            if note
        ) or None
    if pending:
        actions = {item.next_action for item in pending if item.next_action}
        if len(actions) == 1 and all(item.next_action for item in pending):
            # 只有一个候选时「均」没有复数含义，直接说待确认。
            summary = (
                f"1 个候选待确认：{next(iter(actions))}"
                if len(pending) == 1
                else f"{len(pending)} 个候选均待确认：{next(iter(actions))}"
            )
        elif actions:
            summary = (
                f"有 {len(pending)} 个候选待确认，按 pending 各项的 next_action 与 checks 逐项复核"
            )
        else:
            summary = (
                f"有 {len(pending)} 个候选待确认，按 pending 各项的 checks 补齐证据后重新核价"
            )
        explained: set[str] = set()
        if stock_limit is not None and request is not None:
            # 只有待确认项时，库存不足的报价同样是可成交的选择，给出能直接重试的数量。
            unit = request.unit or "件"
            summary += (
                f"；另有候选页面最多可购 {stock_limit:g} {unit}，"
                f"可将 purchase.quantity 调整为 {stock_limit:g} {unit}后重试"
            )
            explained.add("stock")
        if budget_floor is not None:
            # 已核实总价只差预算时，同样给出要调整到的数值，别等下一轮才发现。
            summary += (
                f"；另有已核实总价 ¥{budget_floor:.2f} 的候选超出预算，"
                f"可将 purchase.max_total 调整为 {budget_floor:.2f} 或以上后重试"
            )
            explained.add("budget")
        if rejected_note := _rejected_note(excluded, explained):
            summary += rejected_note
        if omitted:
            summary += f"；另有 {omitted} 个待确认项因 limit 未展示"
        if hidden_choices:
            summary += f"；{hidden_choices}"
        summary += filtered_note
        if blocked:
            summary += f"；{blocked}"
        return summary
    if hidden_choices or omitted:
        notes = []
        if hidden_choices:
            notes.append(hidden_choices)
        if omitted:
            notes.append(
                f"已扫描到 {omitted} 个待确认候选，但因 limit 未展示；"
                "提高 limit 后重试，或按 verifyPrice 复核候选链接"
            )
        return "；".join(notes) + filtered_note
    counts = _purchase_reason_counts(excluded)
    if _only_mixed_stock_and_budget(excluded):
        # 两项都缺的候选单独调哪一项都成交不了，直接把两个可执行调整一起给出。
        # 库存与预算的观察值一并带出，避免「同时调整」没有可对照的数字。
        observed = [
            reason
            for item in excluded
            if item.reason.startswith("purchase:")
            for reason in (
                item.evidence_reasons.get("stock"),
                item.evidence_reasons.get("budget"),
            )
            if reason
        ]
        detail = f"（{'；'.join(dict.fromkeys(observed))}）" if observed else ""
        return (
            f"没有可下单候选：候选同时库存不足且超出预算{detail}，"
            "单独调低采购量或调高预算都不够；"
            "可同时调整 purchase.quantity 与 purchase.max_total 后重试，"
            "或改选同款其他规格、卖家"
            + filtered_note
            + (f"；另有 {blocked}" if blocked else "")
        )
    for key, _ in counts.most_common():
        if direct_verify and key in _DIRECT_EMPTY_HINTS:
            hint = _DIRECT_EMPTY_HINTS[key]
        elif key.startswith("service:"):
            # 售后条件是用户要求时，直接给出是哪个条件没被确认，且字段名要写对。
            tag = key.removeprefix("service:")
            if direct_verify:
                # 直链核价只有一个链接，改选商品只能换一个已写明该服务的链接。
                hint = (
                    f"该链接详情页未确认提供「{tag}」，可移除该售后条件后重新核价，"
                    "或换用明确标注该服务的商品链接"
                )
            else:
                hint = (
                    f"候选详情页均未确认提供「{tag}」，"
                    "可移除该售后条件后重试，或改选明确标注该服务的商品"
                )
        elif key == "stock":
            if stock_limit is not None:
                # 页面写明可购数量时，按采购单位直接给出能一次下单的数量。
                unit = request.unit if request is not None and request.unit else "件"
                hint = (
                    f"页面显示目标规格最多可购 {stock_limit:g} {unit}，"
                    f"可将 purchase.quantity 调整为 {stock_limit:g} {unit}后重试"
                )
            elif direct_verify:
                # 直链核价不能再换关键词重搜，只能改规格或数量后重新核价该链接。
                hint = (
                    "该链接的目标规格无货或库存不足，可改选同款其他规格后重新核价"
                    if request is None or request.quantity == 1
                    else "该链接的目标规格无货或库存不足，"
                    "可减少 purchase.quantity 或改选同款其他规格后重新核价"
                )
            else:
                hint = _EMPTY_STOCK_HINTS.get(
                    request is not None and request.quantity == 1, _EMPTY_HINTS[key]
                )
        elif key == "delivery":
            if direct_verify:
                # verifyPrice 只核这一个链接，换关键词无从执行，只能改收货地区后重核该链接。
                hint = (
                    "该链接未能确认可配送，可补充 purchase.region 后重新核价"
                    if request is None or request.region is None
                    else "该链接在目标地区不可配送，可更换 purchase.region 后重新核价"
                )
            else:
                hint = _EMPTY_DELIVERY_HINTS.get(
                    request is not None and request.region is None, _EMPTY_HINTS[key]
                )
        elif key == "quantity":
            hint = _quantity_empty_hint(request, direct_verify)
        elif key == "budget" and budget_floor is not None:
            # 已核实的最低总价就是能一次下单的预算，直接给出要调整到的数值。
            hint = (
                f"所有已核实候选都超出预算；已核实最低总价 ¥{budget_floor:.2f}，"
                f"可将 purchase.max_total 调整为 {budget_floor:.2f} 或以上后重试"
            )
            if conditional_floor is not None:
                # 需确认资格的更低总价也比预算高时，先确认资格比直接抬预算更省。
                label, amount = conditional_floor
                hint += (
                    f"；若「{label}」资格可用则 ¥{amount:.2f} 即可成交，"
                    "可先确认资格再按该价格重试"
                )
        elif key == "sku":
            hint = _sku_empty_hint(request)
        else:
            hint = _EMPTY_HINTS.get(key)
        if hint:
            # 缺货与超预算分别落在不同候选时，两个数值各是一条可成交路径，都要给出。
            extras: list[str] = []
            explained = {key}
            if key != "stock" and stock_limit is not None:
                unit = request.unit if request is not None and request.unit else "件"
                extras.append(
                    f"另有候选页面最多可购 {stock_limit:g} {unit}，"
                    f"可将 purchase.quantity 调整为 {stock_limit:g} {unit}后重试"
                )
                explained.add("stock")
            if key != "budget" and budget_floor is not None:
                extras.append(
                    f"另有已核实总价 ¥{budget_floor:.2f} 的候选超出预算，"
                    f"可将 purchase.max_total 调整为 {budget_floor:.2f} 或以上后重试"
                )
                explained.add("budget")
            return (
                f"没有可下单候选：{hint}"
                + "".join(f"；{extra}" for extra in extras)
                + _other_reason_note(counts, key, explained)
                + filtered_note
                + (f"；另有 {blocked}" if blocked else "")
            )
    if blocked:
        return f"没有可下单候选：{blocked}" + filtered_note
    if counts:
        return (
            "没有可下单候选：候选均在核价阶段未通过，可调整采购条件后重试" + filtered_note
        )
    if filtered:
        # 候选是被本地 filter 挡掉的，不能报成「未扫描到商品」让调用方重新检索。
        return (
            "没有可下单候选：候选均未通过本地筛选（"
            + "、".join(filtered)
            + "），可放宽 filters 后重试"
        )
    return "没有可下单候选：未扫描到匹配商品，可更换关键词或提高 scan_limit 与页数后重试"


def classify_purchase(
    products: list[Product],
    request: PurchaseRequirements,
    excluded: list[ExcludedItem],
    direct_verify: bool = False,
) -> tuple[list[Product], PurchaseResult]:
    required = ["identity", "sku", "stock", "delivery", "link", "total"]
    if request.unit is not None:
        required.append("quantity")
    if request.condition:
        required.append("condition")
    required.extend(f"service:{tag}" for tag in dict.fromkeys(request.service_tags))

    verified: list[Product] = []
    pending: list[PurchaseCandidate] = []
    budget_floor: float | None = None
    conditional_floor: tuple[str, float] | None = None
    stock_limit: float | None = None
    stock_price: float | None = None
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

    def confirmed_services(product: Product) -> list[str]:
        """用户要求的售后条件里详情页已确认的部分，直接写进下单动作。"""
        return [
            tag
            for tag in dict.fromkeys(request.service_tags)
            if (
                (evidence := product.purchase_evidence.get(f"service:{tag}")) is not None
                and evidence.status == "confirmed"
                and _fresh(evidence, now, request.evidence_max_age_seconds)
            )
        ]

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
        product.price_verified = False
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
        if "sku" in missing:
            product.specifications.pop("verified_sku_attributes", None)
            product.specifications.pop("verified_sku_option", None)
        if "delivery" in missing:
            product.specifications.pop("verified_delivery_region", None)
            product.shipping = None
        if "condition" in missing:
            product.specifications.pop("verified_condition", None)
        if any(key in missing for key in ("sku", "delivery", "total")):
            product.actual_price = None
            product.purchase_price = None
            product.unit_price = None
            if "total" not in missing:
                missing.append("total")
        if "link" not in missing and not _revalidatable_link(product):
            missing.append("link")
        affordable: list[tuple[float, str]] = []
        if "total" not in missing:
            if product.actual_price is None:
                missing.append("total")
            elif request.max_total is not None and product.actual_price > request.max_total:
                prices = product.purchase_price
                affordable = sorted(
                    (amount, label)
                    for label, amount in (prices.conditional_totals.items() if prices else [])
                    if amount <= request.max_total
                )
                if affordable:
                    missing.append("promotion_eligibility")
                else:
                    rejected.append("budget")
        if rejected:
            evidence_reasons = {
                key: _rejection_text(key, evidence) for key in rejected if key != "budget"
            }
            price = product.actual_price
            if "budget" in rejected:
                evidence_reasons["budget"] = (
                    f"已核实总价 ¥{product.actual_price:.2f} 超过预算 ¥{request.max_total:.2f}"
                )
            if rejected == ["budget"]:
                # 只差预算时，这个已核实总价就是调高预算后可直接成交的数值。
                if price is not None and (budget_floor is None or price < budget_floor):
                    budget_floor = price
                breakdown = product.purchase_price
                if breakdown is not None and breakdown.conditional_totals:
                    label, amount = min(
                        breakdown.conditional_totals.items(), key=lambda item: item[1]
                    )
                    if conditional_floor is None or amount < conditional_floor[1]:
                        # 需确认资格的更低总价也比预算高时，先确认资格比直接抬预算更省。
                        conditional_floor = (label, amount)
            elif rejected == ["stock"]:
                # 只差库存时，把页面可购的整包数换算成采购单位再作为可成交数量。
                value = product.specifications.get("observed_stock")
                breakdown = product.purchase_price
                per_package = (
                    breakdown.quantity / breakdown.packages
                    if breakdown is not None and breakdown.packages else None
                )
                if type(value) is int and per_package is not None and value > 0:
                    purchasable = value * per_package
                    if 0 < purchasable < request.quantity and (
                        stock_limit is None or purchasable > stock_limit
                    ):
                        stock_limit = purchasable
                        stock_price = product.actual_price
            excluded.append(
                ExcludedItem(
                    product_ref=product.source_ref,
                    title=product.title, reason="purchase:" + ",".join(rejected),
                    evidence_reasons=evidence_reasons,
                )
            )
        elif missing:
            stage = product.specifications.get("verification_stage")
            if product.specifications.get("verification_error"):
                stage = "verification_error"
            elif stale and all(key in stale or key == "total" for key in missing):
                stage = "evidence_stale"
            link_hint = _link_check_hint(product) if "link" in missing else None
            checks = {
                key: _check_text(
                    key, stale, evidence, request, link_hint if key == "link" else None
                )
                for key in missing
            }
            if (
                "total" in checks and "delivery" in checks
                and checks["total"] == checks["delivery"]
                and checks["delivery"].startswith("详情页配送地区为")
            ):
                # 配送证据只说明地区不一致时，总价不再重复同一句，
                # 只说明要等配送确定后重算；条件包邮等具体原因仍原样保留在两条核对项里。
                checks["total"] = "配送信息确定后才能核算总价；先按 delivery 的说明处理后重新核价"
            observed_total = evidence.get("total")
            if (
                "total" in missing and "total" not in stale
                and observed_total is not None and observed_total.status == "confirmed"
            ):
                labels = [
                    label for key, label in (("sku", "所选规格"), ("delivery", "配送信息"))
                    if key in stale
                ]
                if labels:
                    checks["total"] = (
                        f"{'、'.join(labels)}的证据已过期，原已核实总价需重新核定"
                    )
            if "promotion_eligibility" in missing and affordable:
                amount, label = affordable[0]
                checks["promotion_eligibility"] = (
                    f"确认「{label}」资格后总价为 ¥{amount:.2f}；满足条件后再按该价格下单"
                )
            if stage in (None, "evidence_collected"):
                # 详情已读完但证据不全时，在阶段说明后补充按缺口定制的动作。
                specific = _missing_action(
                    set(missing), request, product, direct_verify
                )
                note = _STAGE_ACTIONS.get(stage)
                if specific and note:
                    next_action = f"{note}：{specific}"
                elif specific:
                    # 具体动作只是证据说明（如「核实目标地区实际运费」）时，
                    # 补上补齐证据后如何继续，避免下一步停在状态描述上。
                    next_action = (
                        specific if "核价" in specific else f"{specific}，然后重新核价"
                    )
                else:
                    next_action = note
            else:
                next_action = _STAGE_ACTIONS.get(stage)
                if not _revalidatable_link(product) and stage in _STAGE_ACTIONS_NO_LINK:
                    # 没有链接时 verifyPrice 无从调用，改为重新检索定位卡片。
                    next_action = _STAGE_ACTIONS_NO_LINK[stage]
            pending.append(
                PurchaseCandidate(
                    product=product,
                    missing=missing,
                    stale=stale,
                    checks=checks,
                    verification_stage=stage,
                    next_action=next_action,
                )
            )
        else:
            product.price_verified = True
            verified.append(product)

    def supply_overage(product: Product) -> float:
        breakdown = product.purchase_price
        if breakdown is None or breakdown.unit is None:
            return 0.0
        return max(0.0, breakdown.quantity - request.quantity)

    verified.sort(
        key=lambda product: (
            product.actual_price or 0,
            -len(preferred(product)),
            # 同价且同等售后时，优先买整包后多出更少的规格，避免只为凑单多买。
            supply_overage(product),
            stable_key(product),
        )
    )
    if verified and stock_limit is not None and stock_price is not None:
        cheapest = verified[0].actual_price or 0
        if stock_price >= cheapest:
            # 已能下单且缺货报价并不更便宜时不提示，避免把更贵的选择说成更便宜。
            stock_limit = None
    def pending_price(item: PurchaseCandidate) -> float:
        product = item.product
        # 已核实总价比列表展示价可靠，缺失时再用页面价；两者都缺的排到同缺口数末尾。
        price = product.actual_price if product.actual_price is not None else product.display_price
        return price if price is not None else math.inf

    pending.sort(
        key=lambda item: (
            len(item.missing),
            pending_price(item),
            stable_key(item.product),
        )
    )

    def checked_at(product: Product):
        observed = [
            product.purchase_evidence[key].checked_at
            for key in required
            if key in product.purchase_evidence
            and product.purchase_evidence[key].checked_at is not None
        ]
        return min(observed) if observed else None

    def order_details(product: Product) -> dict:
        breakdown = product.purchase_price
        title = None if not product.title or _page_label_title(product.title) else product.title
        requested = (
            float(request.quantity)
            if breakdown is not None and breakdown.unit is not None
            else None
        )
        over_supply = (
            breakdown.quantity - requested
            if requested is not None and breakdown.quantity > requested
            else None
        )
        return {
            "title": title,
            "shop_name": product.shop_name,
            "condition": product.specifications.get("verified_condition"),
            "delivery_region": product.specifications.get("verified_delivery_region"),
            "sku": dict(product.specifications.get("verified_sku_attributes") or {}),
            "sku_option": product.specifications.get("verified_sku_option"),
            "packages": breakdown.packages if breakdown else None,
            "quantity": breakdown.quantity if breakdown else None,
            "requested_quantity": requested,
            # 只整包出售时会超出请求量，直接给出超出多少，避免按建议下单后才发现多买。
            "over_supply": over_supply,
            "unit": breakdown.unit if breakdown else None,
            "unit_price": (
                breakdown.unit_price
                if breakdown and breakdown.unit_price is not None
                else product.unit_price
            ),
            "shipping": breakdown.shipping if breakdown else product.shipping,
            "base_total": breakdown.base_total if breakdown else None,
            "applied_promotion": breakdown.applied_promotion if breakdown else None,
            "applied_discount": breakdown.applied_discount if breakdown else 0,
            "conditional_totals": breakdown.conditional_totals if breakdown else {},
        }

    def verified_product_id(product: Product) -> str | None:
        if product.product_id:
            return product.product_id
        if derived := product_id_from_url(product.platform, product.product_url):
            return derived
        identity = product.purchase_evidence.get("identity")
        return identity.observed if identity is not None else None

    choices = [
        PurchaseChoice(
            rank=rank,
            role="lowest_verified_price" if rank == 1 else "verified_alternative",
            total=product.actual_price or 0,
            platform=product.platform,
            product_id=verified_product_id(product),
            product_url=product.product_url,
            checked_at=checked_at(product),
            matching_preferences=preferred(product),
            confirmed_services=confirmed_services(product),
            **order_details(product),
        )
        for rank, product in enumerate(verified, 1)
    ]
    status = "verified" if verified else "pending" if pending else "empty"
    next_action = result_next_action(
        status, pending, excluded, request=request,
        stock_limit=stock_limit,
        budget_floor=budget_floor,
        conditional_floor=conditional_floor,
        chosen_total=choices[0].total if status == "verified" and choices else None,
        chosen_platform=choices[0].platform if status == "verified" and choices else None,
        direct_verify=direct_verify,
    )
    if status == "verified":
        # 已能一次下单时，把首条报价写成可直接照做的动作，再附上未展示项的提示。
        next_action = verified_next_action(
            choices, verified[0].specifications.get("purchase_stock"), next_action
        )
    return verified, PurchaseResult(
        status=status,
        pending=pending,
        choices=choices,
        next_action=next_action,
        budget_floor=budget_floor,
        stock_limit=stock_limit,
    )

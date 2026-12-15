from __future__ import annotations

import re
import unicodedata
from fractions import Fraction
from functools import lru_cache
from itertools import permutations
from typing import NamedTuple

from models.recommendation import PurchaseRequirements
from models.sku import SKU

_NUMBER = r"[0-9]{1,9}(?:\.[0-9]{1,3})?"
_UNIT = r"[a-zA-Z\u4e00-\u9fff]+"
_QUANTITY_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})(?:\s*[/／]\s*({_UNIT}))?\s*"
)
_SLASH_COMBO_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})?\s*"
)
_MIXED_SLASH_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})?\s*[/／]\s*({_UNIT})\s*"
)
_INNER_SLASH_CHAIN_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})"
    rf"\s*[/／]\s*({_UNIT})\s*"
)
_SPLIT_SLASH_PAIR_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s+({_NUMBER})\s*({_UNIT})"
    rf"\s*[/／]\s*({_UNIT})\s*"
)
_OUTER_INNER_BOX_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s+({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s*"
)
_BOX_FIRST_AMOUNT_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s+({_NUMBER})\s*({_UNIT})\s*"
)
# 「6瓶/箱 500ml×6」「12瓶/箱 500ml×12」把箱内件数与容量乘数各写了一遍。
_LAYERED_REPEAT = re.compile(
    rf"\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})\s*[/／]\s*(?P<box>{_UNIT})\s+"
    rf"(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT})\s*[×xX*＊]\s*(?P<again>{_NUMBER})\s*"
)
_LAYER_SPEC = re.compile(
    rf"^\s*{_NUMBER}\s*层\s*[×xX*＊]?\s*[^\d\s]{{0,4}}\s*(?={_NUMBER})"
    rf"|\s*[×xX*＊]\s*{_NUMBER}\s*层(?=\s*[×xX*＊]|\s+\d|$)"
)
_STANDALONE_LAYER = re.compile(
    rf"(?:^|\s){_NUMBER}\s*层(?:加厚|压花)?(?=\s|\d|$)"
)
_COMBO_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})\s*"
)
# 「5盒×100只/盒」「3卷×100只/卷」先写外层件数、再写每件内容，斜杠后又重复外层量词。
_OUTER_COUNT_THEN_INNER = re.compile(
    rf"^(?P<outer_count>{_NUMBER})\s*(?P<outer>{_UNIT})\s*[×xX*＊]\s*"
    rf"(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})\s*[/／]\s*(?P=outer)\s*$"
)
_COUNT_FIRST_LABEL = re.compile(rf"\s*({_NUMBER})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})\s*")
_COUNT_LAST_LABEL = re.compile(rf"\s*({_NUMBER})\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*")
_OUTER_INNER_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*({_NUMBER})\s*({_UNIT})\s*"
)
# 「2.5kg 5斤」「1.5L 1500ml」：同一格写了两种计量单位的等价数量。
_TWO_AMOUNTS = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s+({_NUMBER})\s*({_UNIT})\s*"
)
_COUNT_FIRST_SLASH_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s*"
)
_CHAIN_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})"
    rf"\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})\s*"
)
_SPACE_CHAIN_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s+({_NUMBER})\s*({_UNIT})\s+({_NUMBER})\s*({_UNIT})\s*"
)
_COUNT_CHAIN_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*({_NUMBER})\s*({_UNIT})\s*({_NUMBER})\s*({_UNIT})\s*"
)
_COUNT_THEN_BOX_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[/／]?\s*({_NUMBER})\s*({_UNIT})"
    rf"\s*[/／]\s*({_UNIT})\s*"
)
_INNER_BOX_FIRST_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})\s*"
)
# 「4片 1.44㎡/箱」：先写箱内片数，再写每箱覆盖面积，两者都按一箱读取。
# 「4片/箱 1.44㎡」把整箱写在前、面积写在后，同样按一箱读取。
_AREA_BOX_PIECES = re.compile(
    rf"^(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})"
    rf"(?:\s*[/／]\s*(?P<box1>{_UNIT}))?\s+"
    rf"(?P<amount>{_NUMBER})\s*(?P<area>{_UNIT})"
    rf"(?:\s*[/／]\s*(?P<box2>{_UNIT}))?$"
)
# 「1.44㎡/箱 4片」把每箱面积写在前、箱内片数写在后。
_AREA_BOX_AMOUNT_FIRST = re.compile(
    rf"^(?P<amount>{_NUMBER})\s*(?P<area>{_UNIT})"
    rf"(?:\s*[/／]\s*(?P<box1>{_UNIT}))?\s+"
    rf"(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})"
    rf"(?:\s*[/／]\s*(?P<box2>{_UNIT}))?$"
)
# 「600×600 4片/箱」省略毫米单位的瓷砖尺寸只是规格大小，不是件数。
_LEADING_BARE_DIMENSION = re.compile(
    r"^\s*[0-9]{3,4}\s*[×xX*＊]\s*[0-9]{3,4}(?![0-9a-zA-Z\u4e00-\u9fff])\s+(?=\d)"
)
# 「2.5㎡/卷」里的「㎡」「m²」经 NFKC 归一化后是「m2」，按平方米读取。
_AREA_MARK = re.compile(
    r"(?<=[0-9.])\s*(?P<unit>c?m)2(?![0-9a-zA-Z])", re.IGNORECASE
)
_CHAIN_BOX_LABEL = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[×xX*＊]\s*({_NUMBER})\s*({_UNIT})"
    rf"(?:\s*[×xX*＊]\s*|\s+)({_NUMBER})\s*({_UNIT})\s*[/／]\s*({_UNIT})\s*"
)
_TOTAL_AMOUNT_TAIL = re.compile(
    rf"^(?P<base>.+?)\s*[，,;；]?\s*(?:共|总|合计|总共)\s*"
    rf"(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})$"
)
_CARTON_TAIL_LABEL = re.compile(
    rf"^(?P<base>.+?)\s*[×xX*＊]?\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})$"
)
_BARE_TAIL_COUNT = re.compile(rf"^(?P<base>.+?)\s*[×xX*＊]\s*(?P<count>{_NUMBER})$")
_PAREN_TAIL_LABEL = re.compile(r"(?P<outer>[^()（）]+)[(（](?P<inner>[^()（）]*)[)）]")
_WHOLE_CARTON_PAREN = re.compile(rf"^(?:整箱|箱装)\s*装?\s*(?P<rest>{_NUMBER}.*)$")
_TOTAL_PREFIX = re.compile(r"^(?:共|总|合计|总共)\s*")
_TOTAL_COUNT_TAIL = re.compile(
    rf"^(?P<base>.+?)\s*[，,;；]?\s*(?:共|总|合计|总共)\s*"
    rf"(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})$"
)
_TOTAL_SEGMENT = re.compile(
    rf"(?:共|总|合计|总共)\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})"
)
_EACH_THEN_TOTAL = re.compile(
    rf"^每\s*(?P<per_unit>{_UNIT})\s*(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s*[，,;；]?\s*(?:共\s*)?(?P<total>{_NUMBER})\s*(?P=per_unit)$"
)
# 「每箱6瓶 2箱」「每片1.2g 100片」先写每件含量、再写同一量词的件数；
# 总件数前缀和标点不改变层级；末尾还可写外层件数，如「每片0.25g 24片 5盒」。
_EACH_THEN_COUNT = re.compile(
    rf"^每\s*(?P<per_unit>{_UNIT})\s*(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s*[，,;；]?\s*(?:(?:共|总|合计|总共)\s*)?"
    rf"(?P<count>{_NUMBER})\s*(?P=per_unit)"
    rf"(?:(?:\s+[，,;；]?\s*|\s*[，,;；]\s*)"
    rf"(?:(?:共|总|合计|总共)\s*)?"
    rf"(?P<outer_count>{_NUMBER})\s*(?P<outer_unit>{_UNIT}))?$"
)
# 「每袋20g 每盒10袋」「每袋20g 每盒10袋 每箱6盒」逐层说明每层内容量。
_EACH_CHAIN = re.compile(
    rf"^\s*每\s*(?P<unit1>{_UNIT})\s*(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT})"
    rf"(?:\s+[，,;；]?\s*|\s*[，,;；]\s*)每\s*"
    rf"(?P<unit2>{_UNIT})\s*(?P<count>{_NUMBER})\s*(?P<inner>{_UNIT})"
    rf"(?:(?:\s+[，,;；]?\s*|\s*[，,;；]\s*)每\s*"
    rf"(?P<unit3>{_UNIT})\s*(?P<count3>{_NUMBER})\s*(?P<inner2>{_UNIT}))?"
    rf"(?:(?:\s+[，,;；]?\s*|\s*[，,;；]\s*)每\s*"
    rf"(?P<unit4>{_UNIT})\s*(?P<count4>{_NUMBER})\s*(?P<inner3>{_UNIT}))?\s*$"
)
_TOTAL_THEN_EACH = re.compile(
    rf"^(?:共|总|合计|总共)\s*(?P<total>{_NUMBER})\s*(?P<per_unit>{_UNIT})"
    rf"\s*每\s*(?P=per_unit)\s*(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})$"
)
# 「(500g)×2」「（500ml）*6」把单件容量包在括号里再写件数。
_PAREN_AMOUNT_TIMES = re.compile(
    rf"^\s*[(（]\s*(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})\s*[)）]\s*"
    rf"[×xX*＊]\s*(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})?\s*$"
)
# 「2斤 500g×2袋」先写总量、再写组合件数，两者一致时按组合读取。
_TOTAL_THEN_COMBO = re.compile(
    rf"^(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})\s+(?P<combo>.+?[×xX*＊].+)$"
)
# 「500ml×12瓶 1箱 12瓶」末尾重复箱内件数只是复核，不再当成第二层件数。
_LAYERED_COUNT_REPEAT = re.compile(
    rf"^(?P<base>.+?[×xX*＊]\s*(?P<inner>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s+{_NUMBER}\s*(?:箱|件|提|桶)\s+)(?P<again>{_NUMBER})\s*(?P=unit)$"
)
# 「10kg 2袋 5kg/袋」先写总量、再写件数与每件容量。
_TOTAL_COUNT_PER = re.compile(
    rf"^(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})\s+(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})"
    rf"\s+(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[/／]\s*(?P=cunit)$"
)
# 「1kg 500g/袋 2袋」先写总量与每件容量，再写同一容器的件数。
_TOTAL_PER_COUNT = re.compile(
    rf"^(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})\s+"
    rf"(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[/／]\s*(?P<cunit>{_UNIT})"
    rf"\s+(?P<count>{_NUMBER})\s*(?P=cunit)$"
)
# 「500g 2袋 1kg」先写每件容量、再写件数与总量，总量一致时按件数换算。
_PER_COUNT_TOTAL = re.compile(
    rf"^(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s+(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})"
    rf"\s+(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})$"
)
# 总量、每件量与件数换序书写时，只要三项事实一致，读取结果就不应受语序影响。
_PER_SLASH_COUNT_TOTAL = re.compile(
    rf"^(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[/／]\s*(?P<cunit>{_UNIT})"
    rf"\s+(?P<count>{_NUMBER})\s*(?P=cunit)\s+(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})$"
)
_COUNT_PER_SLASH_TOTAL = re.compile(
    rf"^(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})\s+"
    rf"(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[/／]\s*(?P=cunit)"
    rf"\s+(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})$"
)
_COUNT_TOTAL_PER_SLASH = re.compile(
    rf"^(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})\s+(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})"
    rf"\s+(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[/／]\s*(?P=cunit)$"
)
_PER_SLASH_TOTAL_COUNT = re.compile(
    rf"^(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[/／]\s*(?P<cunit>{_UNIT})"
    rf"\s+(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})\s+(?P<count>{_NUMBER})\s*(?P=cunit)$"
)
_TOTAL_PER_COUNT_PATTERNS = (
    _TOTAL_COUNT_PER,
    _TOTAL_PER_COUNT,
    _PER_COUNT_TOTAL,
    _PER_SLASH_COUNT_TOTAL,
    _COUNT_PER_SLASH_TOTAL,
    _COUNT_TOTAL_PER_SLASH,
    _PER_SLASH_TOTAL_COUNT,
)
# 「500g×2袋 1kg」把袋装组合与总量写在同一格，总量一致时按组合件数换算。
_COMBO_WRITTEN_TOTAL = re.compile(
    rf"^(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})\s*[×xX*＊]\s*"
    rf"(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})\s+"
    rf"(?P<total>{_NUMBER})\s*(?P<tunit>{_UNIT})$"
)
# 「500g×2袋 500g/袋」「500g×2袋 0.5kg/袋」末尾复核每件含量。
_REPEATED_PER_UNIT = re.compile(
    rf"^(?P<base>.+?)\s+(?P<per>{_NUMBER})\s*(?P<punit>{_UNIT})"
    rf"\s*[/／]\s*(?P<cunit>{_UNIT})$"
)
# 「500g+500g」「1kg+500g」这类把两份数量相加写在同一个字段里。
_PLUS_AMOUNTS = re.compile(
    rf"\s*({_NUMBER})\s*({_UNIT})\s*[+＋]\s*({_NUMBER})\s*({_UNIT})\s*"
)
# 「50ml正装+15ml×2」把一份正装容量与按件数计的加购写在同一格相加。
_PLUS_TIMES = re.compile(
    rf"^(?P<first>.+?)\s*[+＋]\s*(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})\s*"
    rf"[×xX*＊]\s*(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})?\s*$"
)
_GIFT_TAIL = re.compile(
    r"\s*(?:[+＋]\s*)?(?:送赠品?|赠送|赠品?|附赠|加赠|送)\s*$"
)
# 「正装50ml 赠小样10ml×3」「洗发水500ml 赠护发素100ml」「500ml 赠100ml×2」
# 赠品说明（小样、旅行装、另一件商品）与赠品自身件数写在成交件后面时，
# 赠品一律不计入一份规格的成交件数。
_GIFT_AMOUNT_TAIL = re.compile(
    rf"\s*(?:[+＋]\s*)?(?:送赠品?|赠送|赠品?|附赠|加赠|送)\s*(?:同款\s*)?"
    rf"(?:[^\d\s+＋]{{1,6}}\s*)?{_NUMBER}\s*(?P<unit>{_UNIT})"
    rf"(?:\s*[×xX*＊]\s*{_NUMBER}\s*(?:{_UNIT})?)?\s*$"
)
# 「50ml+10ml赠品」「500g+100g小样」把赠品量写在成交件后面相加，
# 赠品那一份不计入成交件数。
_GIFT_ADDEND = re.compile(
    rf"^(?P<base>.+?)\s*[+＋]\s*{_NUMBER}\s*{_UNIT}\s*"
    rf"(?:赠品?|赠送|附赠|加赠|小样|试用装|旅行装)\s*$"
)
_DESCRIPTIVE_TAIL = re.compile(r"\s*[(（]([^()（）]*)[)）]\s*$")
# 「500ml×6瓶（赠1瓶）」「500ml×6瓶【赠1瓶】」整段括号只写赠品，不计入成交件数。
_GIFT_PAREN = re.compile(
    r"[(（【\[]\s*(?:赠品?|赠送|附赠|加赠|送)(?P<inner>[^()（）【】\[\]]*)[)）】\]]"
)
# 「500g 约20小包」「1kg 10袋左右」里的件数带约数，读不出准确件数，
# 但前面的精确包装量仍可用于换算。
_APPROXIMATE_TAIL = re.compile(
    rf"\s*(?:[，,;；、]\s*)?(?:约|大约|大概|近|多于|不少于|至少)\s*"
    rf"(?:{_NUMBER}|[一二两三四五六七八九十百]+)\s*[^\d\s]{{0,4}}\s*$"
    rf"|\s*(?:[，,；、,]\s*)?(?:{_NUMBER}|[一二两三四五六七八九十百]+)"
    rf"\s*[^\d\s]{{0,4}}(?:左右|上下)\s*$"
    rf"|\s*(?:[，,;；、]\s*)?(?:约|大约|大概)?\s*{_NUMBER}"
    rf"\s*[-~～－—至到]\s*{_NUMBER}\s*[^\d\s]{{0,4}}\s*$"
)
# 同一量词同时写了单份件数与整箱件数（「200抽×3盒 12盒/箱」）时，
# 读不出一份规格到底含多少件，需要说明矛盾点。
_PACK_CARTON_CONFLICT = re.compile(
    rf"(?:[×xX*＊]|\s)\s*(?P<inner>{_NUMBER})\s*(?P<unit>{_UNIT})\s+"
    rf"(?P<carton>{_NUMBER})\s*(?P=unit)\s*[/／]\s*(?P<box>箱|件|提|桶)"
)
# 「6瓶/箱 12瓶」把同一量词的每箱件数与单份件数倒序书写，同样是层级冲突。
_CARTON_PACK_CONFLICT = re.compile(
    rf"(?P<carton>{_NUMBER})\s*(?P<unit>{_UNIT})\s*[/／]\s*(?P<box>箱|件|提|桶)\s+"
    rf"(?P<inner>{_NUMBER})\s*(?P=unit)"
)
# 「900g 罐装」「750ml 瓶装」里的容器说明就是一份规格的一件容器；
# 「套装」「组」这类写法可能含多件，不在此列。
_CONTAINER_SUFFIX_UNITS = "瓶|罐|袋|桶|盒|包|听|坛|提|支|卷|板|排|筒|杯"
_CONTAINER_PACKAGING = re.compile(
    rf"(?:单)?(?P<unit>{_CONTAINER_SUFFIX_UNITS})装"
)
# 「750ml 瓶装 6瓶」「2.5L 坛装 1坛」把单件容量、容器与件数写在同一格。
_INLINE_CONTAINER_COUNT = re.compile(
    rf"^(?P<base>.+?)\s*(?P<unit>{_CONTAINER_SUFFIX_UNITS})装\s*"
    rf"(?P<count>{_NUMBER})\s*(?P=unit)$"
)
# 「双袋装」「双瓶装」是两件装，按「2袋装」「2瓶装」读取。
_DOUBLE_CONTAINER = re.compile(
    rf"(?<![一两二三四五六七八九十百千0-9])双(?=(?:{_CONTAINER_SUFFIX_UNITS})装)"
)
# 「50ml正装」「30ml简装」里紧跟计量单位的形态说明不改变容量；
# 「小样」「试用装」仍按赠品说明处理。
_AMOUNT_DESCRIPTOR = re.compile(
    rf"({_NUMBER}\s*(?:{_UNIT})?)\s*(?:正装|简装|裸装|补充装|替换装)"
)
# 「白色【2件装】」括号前只是款式说明，规格仍按括号里读取。
_PREFIXED_BRACKET = re.compile(
    r"(?P<prefix>[^【\[][^【\[]*?)[【\[](?P<inner>[^】\]]*)[】\]]"
)
_PREFIXED_ROUND_BRACKET = re.compile(
    r"^(?P<prefix>[^()（）\d]+)[(（](?P<inner>[^()（）]*)[)）]$"
)
_QUANTITY_ROUND_BRACKET = re.compile(
    r"^(?P<prefix>[^()（）]*\d[^()（）]*)[(（](?=[^()（）]*\d)"
    r"(?P<inner>[^()（）]*)[)）]$"
)
# 「12片装×4盒」里紧跟乘号的「装」只是包装说明，件数在前、盒数在后。
_PACKAGING_SUFFIX_BEFORE_TIMES = re.compile(
    rf"({_NUMBER}\s*(?:{_CONTAINER_SUFFIX_UNITS}|片|抽|只|张|块|颗|粒|枚|件|个|双|对|副))"
    rf"装(?=\s*[×xX*＊])"
)
# 「50只装 3包」「12支装 2盒」先写每包件数、再写包数，按每包件数乘包数读取。
_PACKAGED_COUNT = re.compile(
    rf"^(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})\s*装\s+"
    rf"(?P<packs>{_NUMBER})\s*(?P<outer>{_UNIT})$"
)
# 「买2送1」「第二件半价」这类捆绑促销把件数与送赠混在一起，读不出一份规格的实发件数。
_BUNDLE_NUMBER = rf"(?:{_NUMBER}|[一二两三四五六七八九十百]+)"
_BUNDLE_PROMOTION = re.compile(
    rf"买\s*{_BUNDLE_NUMBER}\s*送\s*{_BUNDLE_NUMBER}"
    rf"|第\s*{_BUNDLE_NUMBER}\s*件|满\s*{_BUNDLE_NUMBER}\s*件"
    rf"|拍\s*{_BUNDLE_NUMBER}\s*件?\s*发\s*{_BUNDLE_NUMBER}\s*件?"
)
# 「2件75折」「买2件8折」是按件打折的促销规则，不是一份规格的件数；
# 「第N件」「满N件」这类整件促销仍按捆绑促销说明处理。
_DISCOUNT_PROMOTION = re.compile(
    rf"(?<![第满])(?:买|拍)?\s*{_BUNDLE_NUMBER}\s*件\s*"
    r"(?:[0-9]{1,2}(?:\.[0-9])?\s*折|[一二三四五六七八九]折|半价)"
)
# 「500g 真空 2袋」「1kg 冷冻 4袋」中间的状态说明不是数量，去掉后按容量乘件数读取。
_FILLER_BETWEEN_AMOUNT_AND_COUNT = re.compile(
    rf"^(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})\s+(?P<filler>[^\d\s]{{1,6}})\s+"
    rf"(?P<count>{_NUMBER})\s*(?P<cunit>{_UNIT})$"
)
# 「500g 两袋」「500ml 六瓶」用汉语数字写件数。
# 「2盒 每盒10片」「两盒 每盒10片」把件数写在每件内容量前面。
# 「42码 2双装」开头的鞋码只说明尺码。
# 「2件包邮」「500g现货」末尾的促销与物流说明不是数量。
_TRAILING_NOISE = re.compile(
    rf"({_NUMBER}\s*{_UNIT})\s*"
    r"(?:顺丰包邮|包邮|现货|速发|特价|促销|正品|新款|爆款|热卖)\s*$"
)
_CN_DIGITS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_ZERO = "零"
_CN_MAGNITUDES = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_CN_NUMBER_CHARS = "".join(_CN_DIGITS) + _CN_ZERO + "".join(_CN_MAGNITUDES)
_CN_LEADING = re.compile(rf"^([{_CN_NUMBER_CHARS}]+)(?={_UNIT})")
# 「500g 两袋」「500ml 六瓶」用汉语数字写件数。
_CN_COUNT_AFTER_AMOUNT = re.compile(
    rf"^(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})\s*"
    rf"(?P<count>[{_CN_NUMBER_CHARS}]+)\s*(?P<cunit>{_UNIT})(?:装)?$"
)
# 「2盒 每盒10片」「两盒 每盒10片」把件数写在每件内容量前面。
_COUNT_BEFORE_EACH = re.compile(
    rf"^(?P<count>{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*(?P<unit>{_UNIT})\s+"
    rf"每\s*(?P<same>{_UNIT})\s*"
    rf"(?P<amount>{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*(?P<measure>{_UNIT})$"
)
# 「42码 2双装」开头的鞋码只说明尺码。
_SIZE_PREFIX = re.compile(rf"^{_NUMBER}\s*码\s+(?P<rest>.+)$")
# 「100抽三层」「100抽3层」把层数紧接在件数后面写，同样只是纸张说明。
_GLUED_LAYER = re.compile(
    rf"(?<=[\u4e00-\u9fff0-9a-zA-Z])\s*(?:{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*"
    rf"层(?:加厚|压花)?(?=\s|$)"
)
# 「3件套 两套」先写套装内容件数、再写套数。
_SET_MULTIPLE = re.compile(
    rf"^(?:{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*件套\s*"
    rf"(?P<count>{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*套$"
)
_JIN_LIANG = re.compile(
    rf"^(?P<jin>{_NUMBER}|[一二两三四五六七八九十]+)\s*斤\s*"
    rf"(?P<liang>{_NUMBER}|[一二三四五六七八九十两]+)\s*两\s*(?:装)?$"
)
# 「一斤二两 2袋」把斤两写法与件数写在同一格。
_JIN_LIANG_COUNT = re.compile(
    rf"^(?P<jin>{_NUMBER}|[一二两三四五六七八九十]+)\s*斤\s*"
    rf"(?P<liang>{_NUMBER}|[一二三四五六七八九十两]+)\s*两\s*"
    rf"(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})$"
)
_LABEL_KEYS = ("数量", "包装量", "净含量")
_EXTRA_AMOUNT_KEYS = (
    "规格", "商品规格", "长度", "尺寸", "线长", "重量", "净重", "容量", "包装", "装箱",
)

_UNITS: dict[str, tuple[str, int]] = {
    "mg": ("mass", 1),
    "毫克": ("mass", 1),
    "g": ("mass", 1000),
    "克": ("mass", 1000),
    "kg": ("mass", 1_000_000),
    "千克": ("mass", 1_000_000),
    "公斤": ("mass", 1_000_000),
    "斤": ("mass", 500_000),
    "市斤": ("mass", 500_000),
    "两": ("mass", 50_000),
    "ml": ("volume", 1),
    "毫升": ("volume", 1),
    "l": ("volume", 1000),
    "升": ("volume", 1000),
    "mm": ("length", 1),
    "毫米": ("length", 1),
    "cm": ("length", 10),
    "厘米": ("length", 10),
    "公分": ("length", 10),
    "m": ("length", 1000),
    "米": ("length", 1000),
    "cm2": ("area", 1),
    "平方厘米": ("area", 1),
    "m2": ("area", 10_000),
    "平方米": ("area", 10_000),
    "平米": ("area", 10_000),
}

# 一件商品按一个计量单位出售的量词：规格未标包装量时，一份规格就是一件。
_COUNT_UNITS = {
    "件", "个", "台", "套", "只", "张", "块", "条", "根", "支", "颗", "枚",
    "片", "瓶", "罐", "本", "袋", "盒", "包", "卷", "箱", "提", "桶", "捆",
    "组", "筒", "板", "排", "听", "坛", "抽", "中包", "双", "对", "粒", "杯",
    "顶", "把", "副", "棵", "株", "束", "串", "床", "辆", "部", "架", "扇", "节",
    "小包", "小袋", "册",
}

# 组合包装里用于计数的外层量词，例如「500张×3包」中的「3包」。
_MULTIPLIER_UNITS = {
    "件", "个", "套", "只", "包", "袋", "盒", "箱", "罐", "瓶", "桶", "提",
    "条", "支", "卷", "组", "捆", "筒", "板", "排", "听", "坛", "中包", "杯",
}

# 「12盒/箱（每盒500g）」括号里补的是每盒内容量。
_EACH_CONTAINER_CONTENT = re.compile(
    rf"每\s*(?P<unit>{'|'.join(sorted(_MULTIPLIER_UNITS, key=len, reverse=True))})"
    rf"\s*(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT})"
)

# 空格或乘号后面的汉语件数（「500g×2袋 两提」「500g 两袋 12盒/箱」）按阿拉伯数字读取。
_CN_TAIL_COUNT = re.compile(
    rf"(?<=[\s×xX*＊/／])(?P<count>[{_CN_NUMBER_CHARS}]+)\s*"
    rf"(?P<unit>{'|'.join(sorted(_COUNT_UNITS, key=len, reverse=True))})"
)
# 「每箱十二瓶 每瓶500ml」里每层容器前的汉语件数同样按阿拉伯数字读取。
_EACH_CN_COUNT = re.compile(
    rf"每\s*(?P<container>{'|'.join(sorted(_COUNT_UNITS, key=len, reverse=True))})\s*"
    rf"(?P<count>[{_CN_NUMBER_CHARS}]+)\s*"
    rf"(?P<inner>{'|'.join(sorted(_COUNT_UNITS, key=len, reverse=True))})"
)

# 「件」「个」这类按商品件数计数的单位，一份规格本身就是一件，
# 即使规格面板同时标注了净含量也不影响件数。
_ITEM_UNITS = {"件", "个", "套", "台", "只", "副", "支", "根", "条", "颗", "枚"}

# 「1.2g×100片」「6g×10丸」这类按每片计量再乘片数的写法，片数按件数读取。
_ITEM_FACTOR_UNITS = {"片", "颗", "枚", "块", "粒", "丸", "张"}

# 页面写了包装件数（如「24瓶」「2双装」「两件装」）却读不出包装层级时，不能按一份一件猜测。
# 「4件套」里的件数是套装内容，不是包装件数，不在此列。
_COUNT_STRUCTURE = re.compile(
    rf"(?:{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*(?:"
    rf"{'|'.join(sorted(_MULTIPLIER_UNITS | {'双', '对'}, key=len, reverse=True))}"
    rf")(?!套)"
)

# 变体字段里只有写成「2件装」「5双装」这类包装后缀时，才说明一份规格的件数；
# 「风扇数量：2个」「CUDA核心：3584个」写的是商品参数，不是包装件数。
_PACK_SUFFIX_COUNT = re.compile(
    rf"(?:{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*(?:"
    rf"{'|'.join(sorted(_MULTIPLIER_UNITS | {'双', '对'}, key=len, reverse=True))}"
    rf")装"
)

# 「显存：12GB 2张装」这类把规格与件数写在同一个字段的值，整段读不成包装量，
# 但结尾的「2张装」本身已写明件数；只在结尾命中且前置部分是显卡容量写法时读取，
# 避免把「风扇数量：2个装」这类商品参数当成一份规格的件数。
_BUNDLE_SUFFIX_ONLY = re.compile(
    rf"(?:{_NUMBER}|[{_CN_NUMBER_CHARS}]+)\s*(?:"
    rf"{'|'.join(sorted(_COUNT_UNITS, key=len, reverse=True))}"
    rf")装$"
)
_CAPACITY_TAIL = re.compile(r"(?:gb|tb|[0-9]\s*g)\s*$", re.IGNORECASE)
_APPROXIMATE_MARKERS = ("约", "大约", "大概", "左右", "近", "≈")

# 组合包装里明显处于外层的计量单位，用于判断「2盒×12瓶」的阅读顺序。
_OUTER_UNITS = {"箱", "盒", "提", "桶", "件"}

# 一箱装多件商品时，只有这些量词代表外层整箱，用于排列多个件数字段的上下层。
_CARTON_UNITS = {"箱", "件", "提", "桶", "条", "礼盒"}

# 写在标注末尾、可以代表一份整份规格的外层容器；中包常见于药品与抽纸。
_OUTERMOST_UNITS = _CARTON_UNITS | {"中包"}

# 「装箱」字段里只有「箱」「件」写的是购买箱数，桶、提仍可能是箱内件数。
_WHOLE_CARTON_UNIT_COUNTS = {"箱", "件"}

# 「盒装500ml×12瓶」「箱装500ml×12瓶」前缀写的是整份规格的容器。
_PACKAGING_PREFIX = re.compile(
    r"^(?P<unit>" + "|".join(sorted(_COUNT_UNITS, key=len, reverse=True)) + r")装(?=\s*\d)"
)

# 装箱字段只写箱内件数（如「装箱：12盒」）时，按每箱该件数读取。
_CARTON_KEY = "装箱"

# 包装容器由小到大的顺序，用于在多个件数字段同时出现时还原上下层。
_CONTAINER_RANK = {
    "片": 0, "颗": 0, "粒": 0, "丸": 0, "枚": 0, "抽": 0,
    "包": 1, "袋": 1, "瓶": 1, "罐": 1, "听": 1, "坛": 1, "卷": 1, "杯": 1,
    "支": 1, "筒": 1, "个": 1, "只": 1, "套": 1,
    "板": 2, "排": 2, "组": 2, "捆": 2, "中包": 2,
    "盒": 3,
    # 「条」既可按件计数的内层（服饰），也可是药品的整条外层（5盒/条）。
    "提": 4, "桶": 4, "条": 4,
    "箱": 5, "件": 5,
}

# 与包/盒这类包装量词一起出现时，代表商品小件的计数单位，始终在内层。
_PIECE_COUNT_UNITS = {
    "个", "只", "支", "条", "根", "颗", "枚", "片", "粒", "丸", "块", "张",
    "双", "对", "副", "把", "顶", "套", "本", "册", "节", "棵", "株", "束",
    "串", "床", "辆", "部", "架", "扇",
}


class _ParsedLabel(NamedTuple):
    """一份规格标注的单件量，以及可选的组合包装件数与整箱外层单位。"""

    text: str
    amount: Fraction
    unit: str
    count: int = 1
    pack_unit: str | None = None
    outer_unit: str | None = None
    outer_count: int = 1
    layers: tuple[tuple[str, int], ...] = ()

    @property
    def total(self) -> Fraction:
        return self.amount * self.count * self.outer_count


# 页面对同一层内容会用不同量词（「30颗/盒」与「30粒/盒」「10个」与「10只」），按同一量词换算。
_UNIT_ALIASES = {
    "粒": "颗", "丸": "颗", "个": "只", "根": "支", "枝": "支", "册": "本",
    # 「20小包」「10小袋」里的「小」只是包装大小的说明，件数仍按包、袋计。
    "小包": "包", "小袋": "袋",
}
# 「双」「对」按两只/两个计，按单只采购时不能少算一半。
_PAIR_UNITS = {"双": 2, "对": 2}
# 「副」可以是一双（手套），也可能是一整套（眼镜），按单只采购时不能直接乘二。
_PAIR_VARIANT_UNITS = {"副"}
# 按这些量词采购时，一份规格本身就是一件，页面写的其他件数不改变件数。
_WHOLE_SPEC_UNITS = {"件", "个", "套", "台"}


def _unit(value: str) -> tuple[str, int]:
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    normalized = _UNIT_ALIASES.get(normalized, normalized)
    return _UNITS.get(normalized, (normalized, 1))


def _is_multiplier(value: str) -> bool:
    return value.strip() in _MULTIPLIER_UNITS


def _positive_integer(value: str, minimum: int = 2) -> int | None:
    amount = Fraction(value)
    if amount.denominator != 1 or amount < minimum:
        return None
    return int(amount)


def _same_kind(first: str, second: str) -> bool:
    return _unit(first)[0] == _unit(second)[0]


_BAG_UNITS = {"包", "袋"}


def _bare_unit(value: str) -> str:
    """去掉全半角与空白差异后再比较量词写法。"""
    return unicodedata.normalize("NFKC", value).strip()


def _same_pack_unit(first: str, second: str) -> bool:
    """「包」「袋」在规格面板里通常指同一层包装，可按同一量词换算。"""
    if _same_kind(first, second):
        return True
    return (
        unicodedata.normalize("NFKC", first).strip() in _BAG_UNITS
        and unicodedata.normalize("NFKC", second).strip() in _BAG_UNITS
    )


def _expand_tail_parens(text: str) -> str | None:
    """把尾部括号并入标注：「500克(g)」是单位别名，「500g(2袋)」是包装件数。"""
    match = _PAREN_TAIL_LABEL.fullmatch(text)
    if match is None:
        return None
    outer = _TOTAL_PREFIX.sub("", match["outer"].strip()).strip().removesuffix("装").strip()
    inner = _TOTAL_PREFIX.sub("", match["inner"].strip()).removesuffix("装")
    amount = _QUANTITY_LABEL.fullmatch(outer)
    if not outer or not inner:
        return None
    if re.fullmatch(
        r"(?:19|20)\d{2}\s*年?\s*(?:新款|新版|新包装|升级款|升级版|版)", inner
    ):
        # 「500ml（2024新款）」括号称述款式年份，不是另一份数量。
        return outer
    if inner == "整箱":
        outer_label = _parse_label(outer)
        if outer_label is not None and outer_label.outer_unit is not None:
            # 「500ml/瓶×12瓶/箱（整箱）」已标注整箱，括号里的整箱只是复核说明。
            return outer
        # 「12瓶（整箱装）」「500ml×12瓶（整箱）」按整箱读取，箱内数量仍取括号前的标注。
        return f"{outer}整箱"
    if amount is not None:
        inner_quantity = _QUANTITY_LABEL.fullmatch(inner)
        if inner_quantity is not None:
            outer_label = _parse_label(outer)
            inner_label = _parse_label(inner)
            same_measure = _same_kind(inner_quantity[2], amount[2]) or (
                outer_label is not None
                and inner_label is not None
                and _physical_unit(inner_quantity[2])
                and _unit(outer_label.unit)[0] == _unit(inner_label.unit)[0]
            )
            if same_measure:
                # 括号里是同一计量的另一种写法：「500g/袋(500g)」「2.5kg/袋(5斤)」。
                if outer_label is None or inner_label is None:
                    return None
                if _canonical_total(outer_label) != _canonical_total(inner_label):
                    # 「500g(1kg)」总量对不上时保持待确认。
                    return None
                return outer
            # 括号里是「2袋」「6瓶」这类件数时，按「容量×件数」的组合包装读取。
            return f"{outer}×{inner}"
        if _physical_unit(inner) and _same_kind(inner, amount[2]):
            # 括号里只是同一计量单位的别名，例如「500克(g)」「1.5L(升)」。
            return outer
    if (whole := _WHOLE_CARTON_PAREN.fullmatch(inner)) is not None:
        # 「500ml×24瓶（整箱装2箱）」「500ml/瓶（整箱24瓶）」括号里写的是整箱与箱内件数。
        outer_label = _parse_label(outer)
        rest_label = _parse_label(whole["rest"].strip())
        if outer_label is not None and rest_label is not None:
            if _pack_count(rest_label) and rest_label.unit in _CARTON_UNITS:
                # 括号里写购买箱数时，按已标注的组合包装再乘该箱数。
                if outer_label.outer_unit is None:
                    return f"{outer}×{whole['rest'].strip()}"
            elif (
                rest_label.pack_unit is None
                and rest_label.count == 1
                and _is_multiplier(rest_label.unit)
                and (
                    rest_count := _positive_integer(
                        str(rest_label.amount), minimum=2
                    )
                )
                is not None
            ):
                if outer_label.count > 1:
                    # 括号外的件数必须与括号内的箱内件数一致才按整箱读取。
                    if outer_label.count == rest_count:
                        return f"{outer}整箱"
                elif outer_label.pack_unit is None or _same_pack_unit(
                    outer_label.pack_unit, rest_label.unit
                ):
                    return f"{outer}×{whole['rest'].strip()}整箱"
        return None
    outer_label = _parse_label(outer)
    inner_label = _parse_label(inner)
    if outer_label is None or inner_label is None:
        # 「12盒/箱（每盒500g）」括号里补的是每盒内容量，按「500g×12盒/箱」读取。
        return _expand_each_container(outer, inner)
    if _canonical_total(outer_label) != _canonical_total(inner_label):
        # 「500g×2袋(共1.2kg)」总量对不上时保持待确认，不能静默按一侧读取。
        if (
            _pack_count(inner_label)
            and inner_label.unit in _CARTON_UNITS
            and outer_label.count > 1
            and outer_label.outer_unit is None
        ):
            # 「500ml×12瓶（2箱）」括号里是整箱数，按组合包装继续读取。
            return f"{outer}×{inner}"
        if (
            _pack_count(inner_label)
            and outer_label.outer_unit is not None
            and outer_label.outer_count == 1
            and _same_kind(outer_label.outer_unit, inner_label.unit)
        ):
            # 「500ml×12瓶/箱（2箱）」括号里的箱数与已标整箱同类，按两箱读取。
            return f"{outer}×{inner}"
        if (
            inner_label.pack_unit is not None
            and outer_label.outer_unit is None
            and outer_label.pack_unit is not None
            and outer_label.count > 1
            and _same_pack_unit(outer_label.pack_unit, inner_label.unit)
            and inner_label.amount == outer_label.count
        ):
            # 「500g×2袋（2袋/盒）」括号里复核每盒袋数，一份规格就是一盒。
            return f"{outer}/{inner_label.pack_unit}"
        if (
            inner_label.pack_unit is None
            and inner_label.count == 1
            and outer_label.pack_unit is not None
            and outer_label.outer_unit is None
            and _same_pack_unit(outer_label.pack_unit, inner_label.unit)
            and inner_label.amount == outer_label.count
        ):
            # 「500g×2袋（2袋）」括号里只是复核已标的袋数，一份规格仍是 2 袋。
            return outer
        return None
    if inner_label.count > 1 or inner_label.outer_unit is not None:
        # 「1.5kg（500g×3袋）」外层是总量、括号内是包装组成，按组成读取。
        return inner
    # 「500g×2袋（共1kg）」括号内是总量，与标注一致时照常读取。
    return outer


def _expand_each_container(outer: str, inner: str) -> str | None:
    """「12盒/箱（每盒500g）」用括号里的每盒内容量补齐内层，返回可再解析的标注。"""
    match = _EACH_CONTAINER_CONTENT.fullmatch(inner)
    if match is None:
        return None
    outer_label = _parse_label(outer)
    content = _parse_label(f"{match['amount']}{match['measure']}")
    if outer_label is None or content is None or outer_label.pack_unit is None:
        return None
    if _unit(outer_label.unit)[0] in {"mass", "volume", "length"}:
        # 「500ml×12瓶/箱（每瓶500ml）」括号里只是复核每瓶容量，一致时按已标注读取。
        if not _same_pack_unit(outer_label.pack_unit, match["unit"]):
            return None
        amount_only = _ParsedLabel(outer_label.text, outer_label.amount, outer_label.unit)
        if _canonical_total(amount_only) != _canonical_total(content):
            return None
        return outer
    if (
        outer_label.outer_unit is not None
        or not _same_pack_unit(outer_label.unit, match["unit"])
    ):
        return None
    return f"{match['amount']}{match['measure']}×{outer}"


def _parse_mixed_slash(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「3包×500张/包」「500张×20包/箱」这类带斜杠的组合标注。"""
    left_unit, right_unit, box_unit = match[2], match[4], match[5]
    if right_unit is None:
        # 「500ml×6/箱」：外层箱内件数未标量词时只按箱与单件容量换算。
        count = _positive_integer(match[3])
        if count is None or _is_multiplier(left_unit):
            return None
        return _ParsedLabel(text, Fraction(match[1]), left_unit, count, None, box_unit)
    if _is_multiplier(left_unit) and not _is_multiplier(right_unit):
        # 「3包×500张/包」把件数写在前面，每件数量仍按斜杠后的包装单位标注。
        count = _positive_integer(match[1], minimum=1)
        if count is None:
            return None
        if _same_kind(left_unit, box_unit):
            return _ParsedLabel(text, Fraction(match[3]), right_unit, count, left_unit)
        if left_unit in _OUTER_UNITS:
            # 「3箱×500张/包」读不出每箱含几包，保持待确认。
            return None
        # 「6瓶×500g/箱」：件数在前、外箱在后，箱内是 6 瓶 500g。
        return _ParsedLabel(
            text, Fraction(match[3]), right_unit, count, left_unit, box_unit,
        )
    if _is_multiplier(right_unit) and not _is_multiplier(left_unit):
        # 「500张×20包/箱」：外层箱里含 20 包，每包 500 张。
        count = _positive_integer(match[3])
        if count is None:
            return None
        if _same_kind(right_unit, box_unit):
            return _ParsedLabel(text, Fraction(match[1]), left_unit, count, right_unit)
        return _ParsedLabel(
            text, Fraction(match[1]), left_unit, count, right_unit, box_unit,
        )
    if (
        _unit(left_unit)[0] in {"mass", "volume", "length"}
        and _bare_unit(right_unit) in _CONTENT_UNITS
        and _is_multiplier(box_unit)
    ):
        # 「0.25g×24粒/盒」：每粒剂量、盒内粒数与整盒写成一行。
        count = _positive_integer(match[3], minimum=1)
        if count is None:
            return None
        if _same_pack_unit(right_unit, box_unit):
            return _ParsedLabel(text, Fraction(match[1]), left_unit, count, right_unit)
        return _ParsedLabel(
            text, Fraction(match[1]), left_unit, count, right_unit, box_unit,
            layers=((right_unit, count), (box_unit, 1)),
        )
    return None


def _parse_slash_pair(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「500ml/瓶×12瓶/箱」「500张/包 20包/箱」这类每件量与整箱写法。"""
    amount, unit, per_unit, count_text, count_unit, box_unit = match.groups()
    if not _same_pack_unit(per_unit, count_unit):
        return None
    if count_unit not in _MULTIPLIER_UNITS or box_unit not in _MULTIPLIER_UNITS:
        return None
    if _same_pack_unit(count_unit, box_unit):
        return None
    count = _positive_integer(count_text, minimum=1)
    if count is None:
        return None
    return _ParsedLabel(text, Fraction(amount), unit, count, count_unit, box_unit)


def _parse_outer_inner_box(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「500张 20包/箱」与反序的「3张 2.4m/张」。"""
    amount, unit, count_text, pack_unit, box_unit = match.groups()
    if (
        _bare_unit(unit) in _CONTENT_UNITS
        and _unit(pack_unit)[0] in {"mass", "volume", "length", "area"}
        and _same_pack_unit(unit, box_unit)
    ):
        count = _positive_integer(amount, minimum=1)
        if count is not None:
            # 斜杠后的量词明确说明每件含量，不存在总重与片数的猜测。
            return _ParsedLabel(text, Fraction(count_text), pack_unit, count, unit)
    if _is_multiplier(unit):
        return None
    if not _is_multiplier(pack_unit) or not _is_multiplier(box_unit):
        return None
    if _same_pack_unit(pack_unit, box_unit):
        return None
    count = _positive_integer(count_text, minimum=1)
    if count is None:
        return None
    return _ParsedLabel(text, Fraction(amount), unit, count, pack_unit, box_unit)


def _parse_box_first_amount(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「12瓶/箱 500ml」：先写箱内件数与整箱，再用空格补单件容量。"""
    count_text, inner_unit, box_unit, amount, unit = match.groups()
    if not _is_multiplier(inner_unit) or not _is_multiplier(box_unit):
        return None
    if _is_multiplier(unit) or not _physical_unit(unit):
        return None
    if _same_pack_unit(inner_unit, box_unit):
        return None
    count = _positive_integer(count_text, minimum=1)
    if count is None:
        return None
    return _ParsedLabel(text, Fraction(amount), unit, count, inner_unit, box_unit)


def _small_count(text: str) -> int | None:
    """读取「一」「两」「十二」这类小数量，用于斤两组合标注。"""
    value = text.strip()
    chinese = _chinese_number(value)
    if chinese is not None:
        return chinese
    if re.fullmatch(_NUMBER, value):
        amount = Fraction(value)
        if amount.denominator == 1:
            return int(amount)
    return None


def _chinese_number(text: str) -> int | None:
    """把「一百二十」「两千零一十」这类汉语整数读成阿拉伯数字。"""
    value = text.strip()
    if not value:
        return None
    total = 0
    section = 0
    current: int | None = None
    for char in value:
        if char == _CN_ZERO:
            current = 0
            continue
        if char in _CN_DIGITS:
            if current:
                # 「一二」这类连写的个位数不是标准整数写法，保持待确认。
                return None
            current = _CN_DIGITS[char]
            continue
        magnitude = _CN_MAGNITUDES.get(char)
        if magnitude is None:
            return None
        if magnitude == 10000:
            section += current or 0
            if section == 0:
                return None
            total += section * magnitude
            section = 0
        else:
            section += (current if current is not None else 1) * magnitude
        current = None
    return total + section + (current or 0)


def _digitize_chinese(text: str) -> str | None:
    """「两袋装」「半斤」「一百二十抽」这类汉语数字换成阿拉伯数字后，再按通用规则解析。"""
    if text.startswith("半") and len(text) > 1:
        return f"0.5{text[1:]}"
    match = _CN_LEADING.match(text)
    if match is None:
        return None
    value = _chinese_number(match[1])
    if value is None or value < 1:
        return None
    rest = text[len(match[1]):]
    if (half := re.match(r"^(.{1,3})半(.*)$", rest)) is not None and half[1] in _UNITS:
        # 「一斤半」「两斤半」表示整数部分之后再带半斤。
        return f"{value + 0.5}{half[1]}{half[2]}"
    return f"{value}{rest}"


def _chain_order(
    parts: list[tuple[Fraction, str]], physical: int
) -> tuple[int | None, int | None]:
    """按容器大小与书写位置判断哪一段是内层包装、哪一段是整箱。"""
    first, second = [index for index in range(3) if index != physical]
    first_rank = _CONTAINER_RANK.get(_bare_unit(parts[first][1]))
    second_rank = _CONTAINER_RANK.get(_bare_unit(parts[second][1]))
    if first_rank is not None and second_rank is not None and first_rank != second_rank:
        # 「500ml×6提×4箱」同时出现两个容器时，小容器在内、大容器在外。
        return (first, second) if first_rank < second_rank else (second, first)
    if physical == 0:
        if parts[1][1] in _OUTER_UNITS or parts[2][1] not in _OUTER_UNITS:
            return None, None
        return 1, 2
    if physical == 2:
        if parts[0][1] in _OUTER_UNITS and parts[1][1] not in _OUTER_UNITS:
            return 1, 0
        if parts[1][1] in _OUTER_UNITS and parts[0][1] not in _OUTER_UNITS:
            return 0, 1
        return None, None
    # 含量写在中间时按书写顺序判断：外层量词在后，靠前的件数是内层包装。
    if parts[0][1] in _OUTER_UNITS and parts[2][1] not in _OUTER_UNITS:
        return 2, 0
    if parts[2][1] in _OUTER_UNITS and parts[0][1] not in _OUTER_UNITS:
        return 0, 2
    if parts[0][1] not in _OUTER_UNITS and parts[2][1] not in _OUTER_UNITS:
        return 0, 2
    return None, None


def _parse_chain(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「500g×2包×3箱」这类三级包装：一箱含 2 包、每包 500g。"""
    parts = [
        (Fraction(match[1]), match[2]),
        (Fraction(match[3]), match[4]),
        (Fraction(match[5]), match[6]),
    ]
    physical = [
        index
        for index, (_, unit) in enumerate(parts)
        if not _is_multiplier(unit) and _physical_unit(unit)
    ]
    if len(physical) > 1:
        # 「1.2g×100片×3瓶」里片数是每瓶内容件数，真正的计量单位只有克。
        measures = [index for index in physical if _bare_unit(parts[index][1]) in _UNITS]
        if len(measures) == 1:
            physical = measures
    if len(physical) != 1:
        # 「2提×3包×100只」全部按件计数、末尾写每包内容件数时，
        # 按容器大小把内容件数放回最内层，不能少算成一包。
        chain = [_ParsedLabel(text, value, unit) for value, unit in parts]
        ordered = _content_then_rank_chain(chain) or _content_then_rank_chain(
            list(reversed(chain))
        )
        if ordered is not None:
            return _layered_label(text, ordered)
        return None
    inner, outer = _chain_order(parts, physical[0])
    if inner is None or outer is None:
        # 含量位置与单位顺序读不出内层包装与外箱的对应关系时保持待确认。
        return None
    inner_count = _positive_integer(str(parts[inner][0]), minimum=1)
    outer_count = _positive_integer(str(parts[outer][0]), minimum=1)
    if inner_count is None or outer_count is None:
        return None
    if not _is_multiplier(parts[outer][1]):
        return None
    if not (
        _is_multiplier(parts[inner][1])
        or _bare_unit(parts[inner][1]) in _CONTENT_UNITS
    ):
        # 「1.2g×100片×3瓶」内层是每瓶片数这类内容件数，外层仍是真实容器。
        return None
    index = physical[0]
    return _ParsedLabel(
        text,
        parts[index][0],
        parts[index][1],
        inner_count,
        parts[inner][1],
        parts[outer][1],
        outer_count,
    )


def _parse_count_chain(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「1件12瓶500ml」：外层件数、内层件数、单件容量按书写顺序相乘。"""
    outer_text, outer_unit, inner_text, inner_unit, amount, unit = match.groups()
    if not _is_multiplier(outer_unit) or not _is_multiplier(inner_unit):
        return None
    if _is_multiplier(unit) or not _physical_unit(unit):
        return None
    if _same_pack_unit(outer_unit, inner_unit):
        return None
    outer_count = _positive_integer(outer_text, minimum=1)
    inner_count = _positive_integer(inner_text, minimum=1)
    if outer_count is None or inner_count is None:
        return None
    return _ParsedLabel(
        text, Fraction(amount), unit, inner_count, inner_unit, outer_unit, outer_count,
    )


def _parse_chain_box(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「500g×2袋 12盒/箱」：容量、内层件数、外层件数与整箱写在一起。"""
    amount, unit, inner_text, inner_unit, middle_text, middle_unit, box_unit = match.groups()
    if _is_multiplier(unit) or not _physical_unit(unit):
        return None
    if not (_is_multiplier(inner_unit) or _bare_unit(inner_unit) in _CONTENT_UNITS):
        # 内层是「24粒」「100片」这类内容件数时同样按每层件数连乘。
        return None
    if not _is_multiplier(middle_unit):
        return None
    if not _is_multiplier(box_unit):
        return None
    inner_count = _positive_integer(inner_text, minimum=1)
    middle_count = _positive_integer(middle_text, minimum=1)
    if inner_count is None or middle_count is None:
        return None
    if (
        _same_pack_unit(inner_unit, box_unit)
        or _same_pack_unit(middle_unit, box_unit)
    ):
        return None
    if _same_pack_unit(inner_unit, middle_unit):
        if _bare_unit(inner_unit) != _bare_unit(middle_unit):
            # 「10片×3包×20袋/箱」里包、袋是相邻两层，把内层件数折进单件量。
            return _ParsedLabel(
                text, Fraction(amount) * inner_count, unit, middle_count,
                middle_unit, box_unit, 1,
                (
                    (inner_unit, middle_count * inner_count),
                    (middle_unit, middle_count),
                    (box_unit, 1),
                ),
            )
        if inner_count == middle_count:
            # 「200抽×3盒 3盒/箱」两级件数一致，一份规格就是一整箱。
            return _ParsedLabel(
                text, Fraction(amount), unit, inner_count, inner_unit,
                box_unit, 1,
                ((inner_unit, inner_count), (box_unit, 1)),
            )
        return None
    # 中间一层折进内层件数，整箱仍按页面标注的箱读取。
    return _ParsedLabel(
        text, Fraction(amount), unit, inner_count * middle_count, inner_unit,
        box_unit, 1,
        (
            (inner_unit, inner_count * middle_count),
            (middle_unit, middle_count),
            (box_unit, 1),
        ),
    )


def _parse_layer_box_tail(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「12盒×2袋×500g/箱」：箱内两层件数写在单件容量前，按容器大小分层。"""
    first_text, first_unit, second_text, second_unit, amount, unit, box_unit = match.groups()
    if not _is_multiplier(first_unit) or not _is_multiplier(second_unit):
        return None
    if _is_multiplier(unit) or not _physical_unit(unit):
        return None
    if box_unit not in _CARTON_UNITS:
        return None
    if (
        _same_pack_unit(first_unit, second_unit)
        or _same_pack_unit(first_unit, box_unit)
        or _same_pack_unit(second_unit, box_unit)
    ):
        return None
    first_rank = _CONTAINER_RANK.get(_bare_unit(first_unit))
    second_rank = _CONTAINER_RANK.get(_bare_unit(second_unit))
    box_rank = _CONTAINER_RANK.get(_bare_unit(box_unit))
    if first_rank is None or second_rank is None or box_rank is None:
        return None
    if first_rank == second_rank or max(first_rank, second_rank) >= box_rank:
        # 两层写成同一量词，或箱内层数不小于整箱时读不出上下层，保持待确认。
        return None
    outer = (first_text, first_unit) if first_rank > second_rank else (second_text, second_unit)
    inner = (second_text, second_unit) if first_rank > second_rank else (first_text, first_unit)
    outer_count = _positive_integer(outer[0], minimum=1)
    inner_count = _positive_integer(inner[0], minimum=1)
    if outer_count is None or inner_count is None:
        return None
    return _ParsedLabel(
        text, Fraction(amount), unit, inner_count, inner[1], outer[1], outer_count,
        (
            (inner[1], inner_count * outer_count),
            (outer[1], outer_count),
            (box_unit, 1),
        ),
    )


def _parse_count_then_box(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「12瓶500ml/箱」「500ml/12瓶/箱」：箱内件数与单件容量写在整箱单位之前。"""
    first, first_unit, second, second_unit, box_unit = match.groups()
    if not _is_multiplier(box_unit):
        return None
    first_is_pack = _is_multiplier(first_unit)
    second_is_pack = _is_multiplier(second_unit)
    if first_is_pack and not second_is_pack and _physical_unit(second_unit):
        count_text, inner_unit, amount, unit = first, first_unit, second, second_unit
    elif second_is_pack and not first_is_pack and _physical_unit(first_unit):
        amount, unit, count_text, inner_unit = first, first_unit, second, second_unit
    else:
        return None
    if _same_pack_unit(inner_unit, box_unit):
        return None
    count = _positive_integer(count_text, minimum=1)
    if count is None:
        return None
    return _ParsedLabel(text, Fraction(amount), unit, count, inner_unit, box_unit)


def _parse_inner_box_first(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """解析「12袋/箱×500g」：先写箱内件数与整箱，再写单件容量。"""
    count_text, inner_unit, box_unit, amount, unit = match.groups()
    if not _is_multiplier(inner_unit) or not _is_multiplier(box_unit):
        return None
    if _is_multiplier(unit) or not _physical_unit(unit):
        return None
    if _same_pack_unit(inner_unit, box_unit):
        return None
    count = _positive_integer(count_text, minimum=1)
    if count is None:
        return None
    return _ParsedLabel(text, Fraction(amount), unit, count, inner_unit, box_unit)


def _parse_carton_tail(text: str, normalized: str) -> _ParsedLabel | None:
    """「500ml×12瓶/箱 2箱」：已标整箱的一侧再写购买箱数时，合并为多整箱。"""
    match = _CARTON_TAIL_LABEL.fullmatch(normalized)
    if match is None:
        return None
    base = _parse_label(match["base"].strip())
    if base is None:
        return None
    count = _positive_integer(match["count"], minimum=1)
    if count is None:
        return None
    if base.outer_unit is not None:
        if not _same_kind(base.outer_unit, match["unit"]):
            return None
        # 「20片/包 10包/盒 6盒/箱 2箱」末尾再写整箱数时，一份规格按该箱数放大，
        # 中间各层件数同步乘上箱数，按中间层采购时不能读不出件数。
        outer_total = base.outer_count * count
        layers = [(unit, frames * count) for unit, frames in base.layers]
        for index, (unit, _) in enumerate(layers):
            if _same_pack_unit(unit, base.outer_unit):
                layers[index] = (unit, outer_total)
                break
        else:
            layers.append((base.outer_unit, outer_total))
        return _ParsedLabel(
            text, base.amount, base.unit, base.count, base.pack_unit,
            base.outer_unit, outer_total, tuple(layers),
        )
    if base.pack_unit is not None and _same_pack_unit(base.pack_unit, match["unit"]):
        if base.count > 1:
            return None
        # 「12瓶/箱 6箱」已标箱内件数，末尾再写箱数时一份规格含该箱数。
        return _ParsedLabel(
            text, base.amount, base.unit, count, base.pack_unit,
        )
    if (
        base.pack_unit is None
        or match["unit"] not in _CARTON_UNITS
        or _same_pack_unit(base.pack_unit, match["unit"])
    ):
        return None
    # 「2.5kg/袋*4袋*5箱」：已标内层件数，末尾再写整箱数时作为外层包装。
    return _ParsedLabel(
        text, base.amount, base.unit, base.count, base.pack_unit,
        match["unit"], count,
    )


def _parse_bare_tail_count(text: str, normalized: str) -> _ParsedLabel | None:
    """「500g×2袋×12」末尾只写数量时，按同一包装层继续相乘。"""
    match = _BARE_TAIL_COUNT.fullmatch(normalized)
    if match is None:
        return None
    base = _parse_label(match["base"].strip())
    if base is None or base.pack_unit is None or base.outer_unit is not None:
        return None
    count = _positive_integer(match["count"], minimum=1)
    if count is None:
        return None
    return _ParsedLabel(
        text, base.amount, base.unit, base.count * count, base.pack_unit,
    )


def _parse_each_then_total(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """「每提10卷 共6提」：先写每层内容量，再写一份规格含几层。"""
    per_unit, unit = match["per_unit"], match["unit"]
    if not _is_multiplier(per_unit) or not _physical_unit(unit):
        return None
    if _same_pack_unit(per_unit, unit):
        return None
    count = _positive_integer(match["total"], minimum=1)
    amount = Fraction(match["amount"])
    if count is None or amount <= 0:
        return None
    return _ParsedLabel(text, amount, unit, count, per_unit)


_PREFIX_PERCENT = re.compile(rf"{_NUMBER}\s*%")
# 前缀里的尺寸（「日用240mm」「夜用420mm」）只是型号说明，不影响后面的包装量。
_PREFIX_LENGTH = re.compile(
    rf"{_NUMBER}\s*(?:毫米|厘米|公分|mm|cm|m)(?![a-zA-Z])"
)
# 「45×50cm」「30cm×40cm」这类尺寸前缀只说明规格大小，后面的包装量照常读取。
_PREFIX_DIMENSION = re.compile(
    rf"{_NUMBER}\s*(?:毫米|厘米|公分|mm|cm|m)?\s*[×xX*＊]\s*{_NUMBER}\s*"
    rf"(?:毫米|厘米|公分|mm|cm|m)(?![a-zA-Z])"
)
# 「2条装 90×200cm」「500g×2袋 40×40cm」末尾的尺寸同样只说明大小。
_SUFFIX_DIMENSION = re.compile(
    rf"\s*{_NUMBER}\s*(?:毫米|厘米|公分|mm|cm|m)?\s*[×xX*＊]\s*{_NUMBER}\s*"
    rf"(?:毫米|厘米|公分|mm|cm|m)\s*$"
)
# 「48×74cm 一对装」「30cm×40cm 5片装」开头的尺寸不在说明件数。
_LEADING_DIMENSION = re.compile(
    rf"^{_NUMBER}\s*(?:毫米|厘米|公分|mm|cm|m)?\s*[×xX*＊]\s*{_NUMBER}\s*"
    rf"(?:毫米|厘米|公分|mm|cm|m)(?![a-zA-Z])\s*"
)
# 「30cm×100m 3卷」是保鲜膜、胶带一类按宽×长标注的卷材，100m 是每卷长度。
_ROLL_DIMENSION = re.compile(
    rf"^(?P<width>{_NUMBER})\s*(?P<wunit>毫米|厘米|公分|mm|cm|m)\s*"
    rf"[×xX*＊]\s*(?P<length>{_NUMBER})\s*(?P<lunit>m|米)(?![a-zA-Z])\s*"
)
# 「一双装 260mm」「拖鞋 42码」「雨刷 24寸+16寸」末尾的尺码只说明规格大小，不是件数。
_SUFFIX_SIZE = re.compile(
    rf"\s*{_NUMBER}\s*(?:毫米|厘米|公分|mm|cm|寸|码|号)"
    rf"(?:\s*[+＋]\s*{_NUMBER}\s*(?:毫米|厘米|公分|mm|cm|寸|码|号))*\s*$"
)
# 前缀里的「5号」「7号」「4寸」「1/2寸」是电池、五金等商品的型号大小，不是件数。
_PREFIX_SIZE = re.compile(
    rf"(?<![\d/／]){_NUMBER}\s*(?:[/／]\s*{_NUMBER}\s*)?(?:号|寸)"
)
# 「120目 10张/包」里的砂纸目数只是型号参数，不是件数。
_PREFIX_MESH = re.compile(rf"(?<!\d){_NUMBER}\s*目")
# 「16K 40页 10本/包」「16开 40页 10本」里的开本与每本页数不是整包件数。
_PREFIX_PAPER_FORMAT = re.compile(
    rf"(?<![A-Za-z0-9]){_NUMBER}\s*(?:[Kk](?![A-Za-z])|开)"
)
# 「4B 30块/盒」里的铅笔硬度只是型号参数。
_PREFIX_LEAD_GRADE = re.compile(rf"(?<![\dA-Za-z]){_NUMBER}\s*[BbHh]{{1,2}}(?![A-Za-z])")
_PREFIX_PAGES = re.compile(rf"(?<!\d){_NUMBER}\s*页")
# 「1段 400g」「2段 900g」里的段数是奶粉的适用阶段，不是件数。
_PREFIX_STAGE = re.compile(rf"(?<!\d){_NUMBER}\s*段")
# 「4.8级 200个/盒」里的强度等级不是件数。
_PREFIX_GRADE = re.compile(rf"(?<!\d){_NUMBER}\s*级")
# 「2人 1顶 帐篷」里的人数是容量说明，不是件数。
_PREFIX_CAPACITY = re.compile(rf"(?<!\d){_NUMBER}\s*人")
# 「1.5匹 1台」「大1.5匹 1台」里的匹数是空调制冷量，台数按后面的标注读取。
_PREFIX_HORSEPOWER = re.compile(
    rf"(?<!\d)(?:大|小)?{_NUMBER}\s*(?:匹|[Pp](?![A-Za-z])|HP|hp)"
)
# 「2.5平方 100米 电线」里的截面积只是型号，长度按后面的标注读取。
_PREFIX_AREA = re.compile(rf"(?<!\d){_NUMBER}\s*平方(?:毫米|厘米|米)?")
# 「205/55R16 4条」里的轮胎规格只是型号，条数按后面的标注读取。
_PREFIX_TIRE = re.compile(
    rf"(?<![\d/]){_NUMBER}\s*[/／]\s*{_NUMBER}\s*[Zz]?[Rr]\s*{_NUMBER}"
)
# 「304不锈钢 M6×30 50个/盒」里的材质牌号不是件数。
_PREFIX_MATERIAL = re.compile(
    rf"(?<!\d){_NUMBER}\s*(?:不锈钢|碳钢|黄铜|锰钢|合金钢|钛钢)"
)
# 「70g 500张/包」「A4 80g 500张/包」里的纸张克重不是整包重量，件数按后面的标注读取。
_PREFIX_AMOUNT = re.compile(
    rf"{_NUMBER}\s*(?:毫克|千克|公斤|毫升|毫米|厘米|kg|mg|ml|mm|cm|g|克|升|l|米|m)"
)
_PREFIX_AMOUNT_START = re.compile(rf"{_NUMBER}\s*{_UNIT}")
# 「5米/卷 12V」「220V 8W」里的电压、功率只是电气参数，不是包装量。
_ELECTRIC_SPEC = re.compile(
    rf"(?<![A-Za-z0-9]){_NUMBER}\s*(?:mAh|Ah|mA|Hz|V|W|A)(?![A-Za-z])",
    re.IGNORECASE,
)
_ELECTRIC_TAIL = re.compile(
    rf"(?:\s+{_NUMBER}\s*(?:mAh|Ah|mA|Hz|V|W|A)(?![A-Za-z]))+\s*$",
    re.IGNORECASE,
)
# 「A4 500张/包」「M6×20 100个/盒」「USB3.0 0.5米 3条」开头的型号不算数量，去掉后仍按包装量读取。
_PREFIX_MODEL = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,6}|[φΦØø])\d{1,4}(?:\.\d+)*"
    r"(?:\s*[×xX*＊]\s*\d{1,4})?"
)
# 「12色 1盒」里的色数是配色数量，不是件数。
_PREFIX_COLOR = re.compile(rf"(?<!\d)({_NUMBER})\s*色")


def _parse_prefixed_label(text: str, normalized: str) -> _ParsedLabel | None:
    """「75%酒精500ml×24瓶」这类把商品名写在规格前的标注，去掉前缀后按标注读取。"""
    for match in _PREFIX_AMOUNT_START.finditer(normalized):
        if match.start() == 0:
            continue
        prefix = normalized[: match.start()].strip()
        remainder = _PREFIX_DIMENSION.sub("", _PREFIX_PERCENT.sub("", prefix))
        remainder = _PREFIX_LENGTH.sub("", remainder)
        remainder = _PREFIX_MODEL.sub("", remainder)
        remainder = _ELECTRIC_SPEC.sub("", remainder)
        remainder = _PREFIX_SIZE.sub("", remainder)
        remainder = _PREFIX_STAGE.sub("", remainder)
        remainder = _PREFIX_GRADE.sub("", remainder)
        remainder = _PREFIX_CAPACITY.sub("", remainder)
        remainder = _PREFIX_HORSEPOWER.sub("", remainder)
        remainder = _PREFIX_AREA.sub("", remainder)
        remainder = _PREFIX_TIRE.sub("", remainder)
        remainder = _PREFIX_MATERIAL.sub("", remainder)
        # 「120目」「4寸」「16K 40页」「12色」只是规格参数，件数仍按后面的标注读取。
        remainder = _PREFIX_MESH.sub("", remainder)
        remainder = _PREFIX_PAGES.sub("", remainder)
        remainder = _PREFIX_LEAD_GRADE.sub("", remainder)
        remainder = _PREFIX_PAPER_FORMAT.sub("", remainder)
        remainder = _PREFIX_COLOR.sub("", remainder)
        # 只去掉单独成词的克重说明，「500g×」这类接包装层的数量仍算数字前缀。
        remainder = " ".join(
            token for token in remainder.split()
            if not _PREFIX_AMOUNT.fullmatch(token)
        )
        if (
            not prefix
            or re.search(r"\d", remainder)
            or any(word in prefix for word in _APPROX_WORDS)
        ):
            # 前缀里除浓度百分比与尺寸外还夹着数字，或带「约」「每包」这类约数说明时，
            # 前后数量关系读不出，保持待确认。
            continue
        inner = _parse_label(normalized[match.start():].strip())
        if inner is not None and any(
            (amount := _QUANTITY_LABEL.fullmatch(token)) is not None
            and _physical_unit(amount[2])
            and _unit(amount[2])[0] == _unit(inner.unit)[0]
            for token in prefix.split()
        ):
            # 前缀与后面写着同一类计量时，不能丢掉前一段再按后一段换算。
            continue
        if (
            (color := _PREFIX_COLOR.fullmatch(prefix)) is not None
            and inner is not None
            and _bare_unit(inner.unit) in _COUNT_UNITS
            and inner.amount.denominator == 1
        ):
            # 「12色 1盒」里的色数是配色数量，按「12色/盒」读取，不把一盒当成一支。
            return _ParsedLabel(
                text, Fraction(color[1]), "色", int(inner.amount), _bare_unit(inner.unit)
            )
        if inner is not None and (
            _physical_unit(inner.unit) or _bare_unit(inner.unit) in _CONTENT_UNITS
        ):
            return _ParsedLabel(text, *inner[1:])
    return None


def _written_total_matches(chain: re.Match[str]) -> bool:
    """「500g 2袋 1kg」末尾写的是总量，与每件容量乘件数一致时不再当成第三层。"""
    count = _positive_integer(chain[3], minimum=1)
    if count is None:
        return False
    per_kind, per_scale = _unit(chain[2])
    total_kind, total_scale = _unit(chain[6])
    return (
        per_kind == total_kind
        and _known_amount_unit(chain[2])
        and _known_amount_unit(chain[6])
        and Fraction(chain[1]) * per_scale * count
        == Fraction(chain[5]) * total_scale
    )


def _roll_length_label(text: str, normalized: str) -> _ParsedLabel | None:
    """「30cm×100m 3卷」里的 100m 是每卷长度，按「3卷×100m」读取。"""
    match = _ROLL_DIMENSION.match(normalized)
    if match is None or match["wunit"].casefold() in {"m", "米"}:
        # 「1.5m×2m 2条」是两个边长，不能把 2m 当成每件长度。
        return None
    tail = normalized[match.end():].strip()
    base = _parse_label(tail) if tail else None
    if (
        base is None
        or base.amount.denominator != 1
        or base.amount < 1
        or _bare_unit(base.unit) not in {"卷", "筒"}
    ):
        return None
    return _ParsedLabel(
        text, Fraction(match["length"]), match["lunit"], int(base.amount),
        base.unit, base.pack_unit, base.outer_count,
    )


def _has_written_outer_count(text: str, outer_unit: str) -> bool:
    """总量前的规格是否已经明确写了购买箱数，而非只写每箱内容量。"""
    normalized = unicodedata.normalize("NFKC", text)
    if "整箱" in normalized:
        return True
    for part in _JOINED_SEPARATOR.split(normalized):
        for chunk in _CHAIN_SEPARATOR.split(part):
            for segment in _SPACE_SEPARATOR.split(chunk):
                match = _QUANTITY_LABEL.fullmatch(segment.strip())
                if (
                    match is not None
                    and match[3] is None
                    and _same_pack_unit(match[2], outer_unit)
                ):
                    return True
    return False


def _each_chain_with_outer_count(normalized: str) -> str | None:
    """把逐层说明中任意位置的购买箱数移到末尾，避免与总量重复连乘。"""
    if "每" not in normalized or _EACH_CHAIN.fullmatch(normalized) is not None:
        return None
    segments = [
        segment.strip()
        for part in _JOINED_SEPARATOR.split(normalized)
        for chunk in _CHAIN_SEPARATOR.split(part)
        for segment in _SPACE_SEPARATOR.split(chunk)
        if segment.strip()
    ]
    for index, segment in enumerate(segments):
        match = _QUANTITY_LABEL.fullmatch(segment)
        if match is None or match[3] is not None:
            continue
        candidate = " ".join(segments[:index] + segments[index + 1 :])
        if _EACH_CHAIN.fullmatch(candidate) is None:
            continue
        base = _parse_label(candidate)
        if (
            base is not None
            and base.outer_unit is not None
            and _same_pack_unit(base.outer_unit, match[2])
        ):
            return f"{candidate} {match[1]}{match[2]}"
    return None


def _total_chain_parts(normalized: str) -> tuple[str, re.Match[str]] | None:
    """拆出总量或总件数与其余每层说明，供换序解析和冲突复核共用。"""
    total = _TOTAL_SEGMENT.search(normalized)
    if total is None:
        return None
    before = normalized[: total.start()].rstrip(" \t，,;；")
    after = normalized[total.end() :].lstrip(" \t，,;；")
    chain = " ".join(part for part in (before, after) if part)
    each_chain = _EACH_CHAIN.fullmatch(chain) is not None
    if not each_chain and (reordered := _each_chain_with_outer_count(chain)) is not None:
        chain = reordered
        each_chain = True
    if not each_chain and (
        "/" not in chain or _parse_folded_chain(chain, chain) is None
    ):
        return None
    return chain, total


# 「RTX3060 12G 双风扇」里的型号与显存说明是哪款显卡，不是克数。
_GPU_MODEL = re.compile(r"(?:RTX|GTX|RX)\s*\d{3,4}\s*(?:Ti|SUPER|S)?(?![A-Za-z0-9])", re.I)
_GPU_MEMORY = re.compile(r"(?<!\d)\d{1,2}\s*G(?:B)?(?![A-Za-z0-9])", re.I)


def _strip_gpu_description(text: str) -> str:
    """显卡型号与显存容量不参与包装量换算，「12G」不能读成 12 克。"""
    if _GPU_MODEL.search(text) is None:
        return text
    stripped = _GPU_MODEL.sub("", text)
    stripped = _GPU_MEMORY.sub("", stripped)
    return re.sub(r"\s+", " ", stripped).strip()


# 同一规格文本会被多层解析分支反复回退重试，缓存只依赖文本的结果可避免指数级重复解析。
@lru_cache(maxsize=4096)
def _parse_label(label: str) -> _ParsedLabel | None:
    """解析「500g」「500张/包」「500张×3包」「2×500g」这类单件标注。"""
    text = label.strip()
    normalized = unicodedata.normalize("NFKC", text)
    normalized = _strip_gpu_description(normalized)
    # 「2.5㎡/卷」「1.44m²/箱」归一化后是「m2」，按平方米读取。
    normalized = _AREA_MARK.sub(
        lambda match: "平方厘米" if match["unit"].casefold() == "cm" else "平方米",
        normalized,
    )
    # 「500g 双袋装」「双瓶装 500ml」是两件装，按「2袋装」读取。
    normalized = _DOUBLE_CONTAINER.sub("2", normalized)
    # 「2件包邮」「500g现货」末尾的促销与物流说明只说明发货与促销，不是件数。
    normalized = _TRAILING_NOISE.sub(r"\1", normalized)
    if (
        (discount := _DISCOUNT_PROMOTION.search(normalized)) is not None
        and discount.end() == len(normalized)
    ):
        # 「500ml×6瓶 2件9折」末尾的按件打折规则不改变已标的一份规格件数。
        normalized = normalized[: discount.start()].strip()
    if (
        (filled := _FILLER_BETWEEN_AMOUNT_AND_COUNT.fullmatch(normalized)) is not None
        and not re.search(r"[装箱盒罐瓶袋桶提件套组整]", filled["filler"])
    ):
        # 「500g 真空 2袋」中间的状态说明不是数量，按「500g 2袋」读取；
        # 「900g 罐装 3段」「24瓶 整箱装 550ml」里的包装与整箱说明仍要保留。
        normalized = (
            f"{filled['amount']}{filled['unit']} "
            f"{filled['count']}{filled['cunit']}"
        )
    # 「50ml正装」「30ml简装」紧跟计量单位的形态说明不改变容量。
    normalized = _AMOUNT_DESCRIPTOR.sub(r"\1", normalized)
    # 「2副手套」「1副眼镜」末尾的商品名不改变按「副」标注的件数；
    # 按单只采购时仍由「副」的歧义规则保持待确认。
    normalized = re.sub(
        rf"^({_NUMBER}\s*副)\s*(?:手套|眼镜)$", r"\1", normalized
    )
    if _EACH_CN_COUNT.search(normalized) is not None:
        # 「每箱十二瓶 每瓶500ml」里每层容器前的汉语件数按阿拉伯数字读取。
        normalized = _EACH_CN_COUNT.sub(
            lambda match: (
                f"每{match['container']}{_chinese_number(match['count'])}{match['inner']}"
                if (_chinese_number(match["count"]) or 0) >= 1
                else match[0]
            ),
            normalized,
        )
    if _CN_TAIL_COUNT.search(normalized) is not None:
        # 「500g×2袋 两提」「0.5g×12片 两板」「500g 两袋 12盒/箱」里的汉语件数按阿拉伯数字读取。
        normalized = _CN_TAIL_COUNT.sub(
            lambda match: (
                f"{_chinese_number(match['count'])}{match['unit']}"
                if (_chinese_number(match["count"]) or 0) >= 1
                else match[0]
            ),
            normalized,
        )
    # 括号里只写赠品时不计入成交件数；促销规则仍保留并转待确认。
    # 必须在款式括号提取之前处理，否则会把括号内的赠品当成主规格。
    normalized = _GIFT_PAREN.sub(
        lambda match: (
            ""
            if not re.search(r"买|拍|满|第|折|减", match["inner"])
            else match[0]
        ),
        normalized,
    )
    # 「白色【2件装】」「黑色（2件装）」括号前只是款式说明，按括号里的规格读取。
    if (
        (
            bracket := _PREFIXED_BRACKET.fullmatch(normalized)
            or _PREFIXED_ROUND_BRACKET.fullmatch(normalized)
        )
        is not None
        and re.search(r"\d", bracket["inner"])
    ):
        prefix = bracket["prefix"].strip()
        if re.search(r"\d", prefix) and _parse_label(prefix) is not None:
            # 主规格与括号都含数量时，只接受可合并、重复一致或总量一致的解释。
            return _parse_joined_labels(text, f"{prefix}；{bracket['inner']}")
        normalized = bracket["inner"].strip()
    # 「12片装×4盒」「80抽装×3包」里的「装」只是包装说明，去掉后按件数乘包装读取。
    normalized = _PACKAGING_SUFFIX_BEFORE_TIMES.sub(r"\1", normalized)
    if (paren_times := _PAREN_AMOUNT_TIMES.fullmatch(normalized)) is not None:
        # 「(500g)×2」把单件容量包在括号里再写件数，按「500g×2」读取。
        normalized = (
            f"{paren_times['amount']}{paren_times['unit']}×"
            f"{paren_times['count']}{paren_times['cunit'] or ''}"
        )
    # 「500ml×12瓶+开瓶器」里附加的配件不含数量，去掉后按已标的瓶数读取；
    # 带数字的「+赠品200g」仍保持待确认，避免把赠品量算进成交件数。
    if re.search(r"\d", normalized):
        normalized = re.sub(r"\s*[+＋]\s*[^\d+＋]*$", "", normalized).strip()
    # 「1斤半」「2斤半」按 1.5 斤、2.5 斤读取。
    normalized = _HALF_JIN.sub(
        lambda match: f"{float(match['jin']) + 0.5:g}斤", normalized
    )
    if (check := _LAYER_PAREN_CHECK.fullmatch(normalized)) is not None:
        base = _parse_label(check["base"])
        per_count = _positive_integer(check["per"], minimum=1)
        box_count = _positive_integer(check["boxes"], minimum=1)
        if (
            base is not None
            and per_count is not None
            and box_count is not None
            and base.pack_unit is not None
            and _same_pack_unit(base.pack_unit, check["unit"])
            and base.count == per_count * box_count
        ):
            # 「500g×12袋（2袋/盒×6盒）」括号里的分层件数与已标注袋数一致时按 12 袋读取。
            return _ParsedLabel(text, *base[1:])
    # 「10kg 装 1袋」把「装」单独成词时只是包装说明，前面的容量照常读取。
    normalized = re.sub(
        rf"({_NUMBER}\s*{_UNIT})\s+装(?=\s|\d|$)", r"\1装", normalized
    )
    if (stage := _TRAILING_STAGE.search(normalized)) is not None:
        inner = _parse_label(normalized[: stage.start()])
        if inner is not None and _physical_unit(inner.unit):
            # 「400g 1罐 1段」「900g 罐装 3段」末尾的段数是奶粉适用阶段，不是件数。
            return _ParsedLabel(text, *inner[1:])
    if (spec := _TRAILING_SPEC_AMOUNT.search(normalized)) is not None:
        if (
            _physical_unit(spec["unit"])
            and _unit(spec["unit"])[0] in {"mass", "volume"}
        ):
            inner = _parse_label(normalized[: spec.start()])
            if (
                inner is not None
                and _bare_unit(inner.unit) in _CONTENT_UNITS
                and (inner.pack_unit is not None or inner.outer_unit is not None)
            ):
                # 「500张/包 5包/箱 70g」「500张 1包 70g」末尾的克重是纸张规格，
                # 不能当成整包重量乘件数，也不能据此静默放大成吨级的量。
                return _ParsedLabel(text, *inner[1:])
    # 「2条装 90×200cm」末尾的尺寸只说明规格大小，去掉后按前面的包装量读取。
    if (
        (dimensionless := _SUFFIX_DIMENSION.sub("", normalized).strip())
        and dimensionless != normalized.strip()
        and re.search(r"\d", dimensionless)
    ):
        normalized = dimensionless
    # 「48×74cm 一对装」开头与「一双装 260mm」末尾的尺寸只说明大小。
    if (
        (leading := _LEADING_DIMENSION.match(normalized)) is not None
        and normalized[leading.end():].strip()
    ):
        if (rolled := _roll_length_label(text, normalized)) is not None:
            # 「30cm×100m 3卷」的 100m 是每卷长度，去掉尺寸会丢掉可按米采购的量。
            return rolled
        normalized = normalized[leading.end():].strip()
    # 「600×600 4片/箱」省略单位的瓷砖尺寸同样只是规格大小。
    if (bare := _LEADING_BARE_DIMENSION.match(normalized)) is not None:
        normalized = normalized[bare.end():].strip()
    if (
        (size := _SUFFIX_SIZE.search(normalized)) is not None
        and normalized[: size.start()].strip()
    ):
        normalized = normalized[: size.start()].strip()
    # 「净重10kg（毛重11kg）」「500g×2袋（毛重1.1kg）」括号里的快递毛重不是标称量。
    normalized = re.sub(
        rf"\s*[(（]\s*毛重\s*[:：]?\s*{_NUMBER}\s*{_UNIT}\s*[)）]\s*$", "", normalized
    )
    if re.search(rf"净重\s*[:：]?\s*{_NUMBER}", normalized) and (
        gross := re.search(rf"毛重\s*[:：]?\s*{_NUMBER}\s*{_UNIT}", normalized)
    ):
        # 「毛重2kg 净重1.5kg」写在同一格时，商品净重才是换算依据。
        normalized = (
            normalized[: gross.start()] + normalized[gross.end():]
        ).strip(" ，,;；")
    normalized = re.sub(
        r"^(?:净含量|含量|规格|重量|净重|毛重|包装|容量|数量)\s*[:：]?\s*(?=\d)", "", normalized
    )
    if re.search(
        rf"(?:净含量|含量|规格|重量|净重|毛重|包装量|包装|容量|数量|装箱|整箱数量)"
        rf"\s*[:：]?\s*(?={_NUMBER})",
        normalized,
    ):
        # 「净含量：500ml 规格：1×12瓶」把两个字段写在同一格时按两段标注读取。
        normalized = re.sub(
            rf"\s*(?:净含量|含量|规格|重量|净重|毛重|包装量|包装|容量|数量|装箱|整箱数量)"
            rf"\s*[:：]?\s*(?={_NUMBER})",
            "；",
            normalized,
        ).lstrip("；").strip()
    # 「50ml+10ml赠品」最后一份相加的是赠品，成交件仍按前面的量读取。
    if (addend := _GIFT_ADDEND.match(normalized)) is not None:
        if _parse_label(addend["base"]) is not None:
            normalized = addend["base"].strip()
    normalized = _GIFT_TAIL.sub("", normalized)
    if (gift := _GIFT_AMOUNT_TAIL.search(normalized)) is not None:
        base = normalized[: gift.start()].strip()
        base_label = _parse_label(base) if base else None
        base_unit = (
            base_label.pack_unit or base_label.unit if base_label is not None else None
        )
        # 「赠1袋同款」的量词会被整体读成「袋同款」，按去掉说明后的量词比较。
        gift_unit = gift["unit"].removesuffix("同款")
        if base_label is not None and (
            (base_unit is not None and _same_pack_unit(base_unit, gift_unit))
            or _bare_unit(gift_unit) in _COUNT_UNITS
        ):
            # 赠品与成交件（含每包内层件）用同一量词，或赠品只写赠送的容器件数时，
            # 只是额外赠送，不改变一份规格的件数。
            normalized = base
        elif base_label is not None:
            # 赠品换成另一套计量单位（「500g×2袋+赠品200g」）时，读不出赠品量
            # 是不是成交内容的一部分，不能把赠品量当成一份规格。
            return None
    if (
        (electric := _ELECTRIC_TAIL.search(normalized)) is not None
        and normalized[: electric.start()].strip()
    ):
        # 「5米/卷 12V」「5号 4粒装 1.5V」末尾的电压、功率只是电气参数。
        normalized = normalized[: electric.start()].strip()
    # 「净含量：500ml 整箱：12瓶」把整箱字段用空格接在净含量后面时按两段标注读取。
    normalized = re.sub(r"(?<=\S)\s+整箱\s*[:：]\s*(?=\d)", "；整箱", normalized)
    per_box = re.fullmatch(rf"每箱\s*装?\s*(?P<inner>{_NUMBER}.*)", normalized)
    if (
        per_box is not None
        and re.fullmatch(rf"{_NUMBER}\s*{_UNIT}", per_box["inner"].strip())
        and not re.search("[每单]", per_box["inner"])
    ):
        # 「每箱24瓶」说明每箱件数，按「24瓶/箱」读取；
        # 「每箱12瓶 每瓶500ml」还有第二段每件容量，交给逐层解析。
        normalized = f"{per_box['inner'].strip()}/箱"
    if "±" in normalized:
        # 「500g±5g」「500g±5%」「500g（±5g）」里的公差只是误差说明，按标称量读取。
        normalized = re.sub(
            rf"\s*[±]\s*{_NUMBER}\s*(?:%|{_UNIT})?", "", normalized
        ).strip()
        normalized = re.sub(r"[(（]\s*[)）]", "", normalized).strip()
        normalized = re.sub(r"[(（]\s*$", "", normalized).strip()
    # 「500g 固形物≥60%」「500g（固形物≥60%）」里的占比只是成分说明，净含量按前面的标注读取。
    normalized = re.sub(
        rf"\s*[(（]?\s*[^\d\s()（）]{{0,8}}\s*(?:≥|>=|＞|>)\s*{_NUMBER}\s*%\s*[)）]?\s*$",
        "",
        normalized,
    ).strip()
    normalized = re.sub(r"[×xX*＊]\s*(?=[(（])", "", normalized)
    normalized = re.sub(r"(?<=[(（])[×xX*＊]\s*", "", normalized)
    # 「500ml 1×24瓶」「1×24瓶 500ml」里的「1×」只声明一件，件数按后面的标注读取。
    normalized = re.sub(r"(?<=\S)\s+1\s*[×xX*＊]\s*(?=\d)", "×", normalized)
    normalized = re.sub(r"^1\s*[×xX*＊]\s*(?=\d)", "", normalized)
    # 「/整箱」本身就是在说整箱，按「/箱」读取，避免外层量词写成「整箱」而核价失败。
    normalized = re.sub(r"[/／]\s*整箱装?", "/箱", normalized)
    # 「2袋×整箱」末尾直接写整箱时，按整箱容器读取。
    normalized = re.sub(r"[×xX*＊]\s*整箱$", "整箱", normalized)
    # 「2袋装×3箱」里的「装」只是包装说明，不影响件数。
    normalized = re.sub(
        r"(?<=[袋包盒瓶罐桶提箱件斤两克升a-zA-Z])装(?=[×xX*＊])", "", normalized
    )
    # 「整箱装12瓶500ml」里的「整箱装」只是整箱说明，按「整箱」读取。
    normalized = re.sub(r"^整箱装(?=\d|\s)", "整箱", normalized)
    # 「12瓶整箱装」末尾的「整箱装」同样按整箱读取。
    normalized = re.sub(r"整箱装$", "整箱", normalized)
    # 「10斤/箱 5箱装」「500ml×24瓶/箱 2箱装」末尾的「N箱装」写的是购买箱数。
    normalized = re.sub(rf"({_NUMBER})\s*箱装$", r"\1箱", normalized)
    if boxed := re.fullmatch(
        rf"({_NUMBER})\s*箱\s*[/／]\s*({_NUMBER})\s*({_UNIT})", normalized
    ):
        # 「1箱/24瓶」先写整箱再写箱内件数，按「1箱24瓶」读取。
        normalized = f"{boxed[1]}箱{boxed[2]}{boxed[3]}"
    # 「24瓶整箱装550ml」「24瓶 整箱装 550ml」把整箱说明写在件数与单件容量之间，
    # 移到前面按「整箱装 24瓶 550ml」读取，按箱采购时一件规格就是一整箱。
    normalized = re.sub(
        rf"({_NUMBER}\s*{_UNIT})\s*整箱装\s*(?={_NUMBER})", r"整箱装 \1 ", normalized
    )
    # 「1件装12瓶500ml」里的「装」只是包装说明，件数与单件容量仍按后面标注读取。
    normalized = re.sub(r"(?<=[件个套只台])(装)(?=\d)", "", normalized)
    if "层" in normalized:
        stripped = _LAYER_SPEC.sub("", normalized)
        if "层" in stripped:
            # 「100抽三层」「100抽3层」层数紧接在件数后面时同样只是纸张说明。
            stripped = _GLUED_LAYER.sub(" ", stripped)
        if "层" in stripped:
            # 「20包/箱 3层 100抽」「100抽×24包 3层」里单独写的层数同样只是纸张说明。
            stripped = _STANDALONE_LAYER.sub(" ", stripped)
        stripped = re.sub(r"\s{2,}", " ", stripped).strip()
        if stripped != normalized and stripped:
            # 「3层×100抽×6包」「3层100抽×24包」里的层数只是纸张说明，
            # 件数仍按其余标注换算，不能少算成一份一件。
            normalized = stripped
    if normalized.startswith(("(", "（")) and normalized.endswith((")", "）")):
        # 「(500g×2袋)」这类整体包在括号里的规格，去掉外层括号继续读取。
        normalized = normalized[1:-1].strip()
    if normalized.startswith("【") and normalized.endswith("】"):
        # 「【500g×2袋】」这类用方头括号包起来的规格，去掉括号继续读取。
        normalized = normalized[1:-1].strip()
    elif normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1].strip()
    if whole_box := re.fullmatch(rf"({_NUMBER})\s*整箱", normalized):
        # 「2整箱」按 2 箱读取。
        normalized = f"{whole_box[1]}箱"
    elif boxed := re.fullmatch(
        rf"整箱\s*[×xX*＊]\s*({_NUMBER})", normalized
    ):
        normalized = f"{boxed[1]}箱"
    elif boxed := re.fullmatch(
        rf"(.+?)\s*整箱\s*[×xX*＊]\s*({_NUMBER})", normalized
    ):
        # 「12瓶整箱×2」把整箱数并到组合标注里，按「12瓶×2箱」读取。
        normalized = f"{boxed[1].strip()}×{boxed[2]}箱"
    elif boxed := re.fullmatch(
        rf"(.+?)\s*整箱\s*({_NUMBER})\s*({_UNIT})", normalized
    ):
        # 「500ml整箱6瓶」把整箱写在单件容量与箱内件数之间，按「500ml×6瓶/箱」读取。
        normalized = f"{boxed[1].strip()}×{boxed[2]}{boxed[3]}/箱"
    # 「12瓶 整箱」把整箱说明用空格隔开时按「12瓶整箱」读取。
    normalized = re.sub(r"\s+整箱$", "整箱", normalized)
    if (repeated := _LAYERED_COUNT_REPEAT.match(normalized)) is not None:
        if Fraction(repeated["inner"]) == Fraction(repeated["again"]):
            # 「500ml×12瓶 1箱 12瓶」末尾重复的箱内件数与已标件数一致，只是复核。
            normalized = repeated["base"].strip()
    if (repeated_per := _REPEATED_PER_UNIT.fullmatch(normalized)) is not None:
        base = _parse_label(repeated_per["base"].strip())
        if (
            base is not None
            and base.pack_unit is not None
            and re.search(r"[×xX*＊]", repeated_per["base"])
        ):
            base_kind, base_scale = _unit(base.unit)
            per_kind, per_scale = _unit(repeated_per["punit"])
            if (
                base_kind == per_kind
                and base.amount * base_scale
                == Fraction(repeated_per["per"]) * per_scale
                and _same_pack_unit(base.pack_unit, repeated_per["cunit"])
            ):
                # 末尾只是用同一计量复核每件含量，组合件数仍按前面的标注读取。
                return _ParsedLabel(text, *base[1:])
    if (reordered := _each_chain_with_outer_count(normalized)) is not None:
        normalized = reordered
    if (total_parts := _total_chain_parts(normalized)) is not None:
        chain, total_count = total_parts
        if (
            total_count.end() < len(normalized)
            and (
                _is_multiplier(total_count["unit"])
                or _bare_unit(total_count["unit"]) in _COUNT_UNITS
                or _physical_unit(total_count["unit"])
            )
        ):
            # 总量或总件数写在每层说明之前或中间时，移到末尾复用同一一致性校验。
            counted = _parse_label(f"{chain} {total_count.group(0)}")
            if counted is None:
                # 已识别的层级链与总量冲突时，不能再让兜底路径重复连乘。
                return None
            return _ParsedLabel(text, *counted[1:])
    if (total_lead := _TOTAL_LEAD_AMOUNT.fullmatch(normalized)) is not None:
        if (lead_label := _total_lead_label(text, total_lead)) is not None:
            return lead_label
    if (box_check := _BOX_CHECK_TAIL.fullmatch(normalized)) is not None:
        if (checked := _box_check_label(text, box_check)) is not None:
            return checked
    if (count_first := _EACH_COUNT_THEN_CONTENT.fullmatch(normalized)) is not None:
        outer, inner = count_first["outer"], count_first["inner"]
        count = _positive_integer(count_first["count"], minimum=1)
        measure_kind = _unit(count_first["measure"])[0]
        if (
            count is not None
            and _is_multiplier(outer)
            and (
                _bare_unit(inner) in _COUNT_UNITS
                or _bare_unit(inner) in _MULTIPLIER_UNITS
            )
            and not _same_pack_unit(outer, inner)
            and _same_pack_unit(inner, count_first["same"])
            and measure_kind in {"mass", "volume", "length"}
        ):
            # 「每箱12瓶 每瓶500ml」箱内件数与每瓶容量分开写时按件数乘容量读取。
            return _ParsedLabel(
                text, Fraction(count_first["amount"]), count_first["measure"],
                count, inner, outer, 1,
                ((inner, count), (outer, 1)),
            )
    if (each_chain := _EACH_CHAIN.fullmatch(normalized)) is not None:
        same_layers = (
            _same_pack_unit(each_chain["inner"], each_chain["unit1"])
            and (
                each_chain["unit3"] is None
                or _same_pack_unit(each_chain["inner2"], each_chain["unit2"])
            )
            and (
                each_chain["unit4"] is None
                or _same_pack_unit(each_chain["inner3"], each_chain["unit3"])
            )
        )
        if same_layers:
            # 「每袋20g 每盒10袋」按「20g×10袋/盒」读取，逐层连乘。
            rewritten = (
                f"{each_chain['amount']}{each_chain['measure']}"
                f"×{each_chain['count']}{each_chain['inner']}/{each_chain['unit2']}"
            )
            if each_chain["unit3"] is not None:
                rewritten += (
                    f"×{each_chain['count3']}{each_chain['inner2']}"
                    f"/{each_chain['unit3']}"
                )
            if each_chain["unit4"] is not None:
                rewritten += (
                    f"×{each_chain['count4']}{each_chain['inner3']}"
                    f"/{each_chain['unit4']}"
                )
            normalized = rewritten
            if (
                each_chain["unit3"] is not None
                and each_chain["unit4"] is None
                and _bare_unit(each_chain["unit3"]) not in _OUTERMOST_UNITS
            ):
                # 三层明确写到盒时，一份规格就是这一盒；普通斜杠链仍保留原有限制。
                normalized += f"×1{each_chain['unit3']}"
        else:
            segments = re.split(
                r"(?:\s*[，,;；]\s*|\s+)(?=每\s*)", normalized.strip()
            )
            for ordered in permutations(segments):
                candidate = " ".join(ordered)
                ordered_chain = _EACH_CHAIN.fullmatch(candidate)
                if ordered_chain is None:
                    continue
                ordered_layers = (
                    _same_pack_unit(ordered_chain["inner"], ordered_chain["unit1"])
                    and (
                        ordered_chain["unit3"] is None
                        or _same_pack_unit(ordered_chain["inner2"], ordered_chain["unit2"])
                    )
                    and (
                        ordered_chain["unit4"] is None
                        or _same_pack_unit(ordered_chain["inner3"], ordered_chain["unit3"])
                    )
                )
                if not ordered_layers:
                    continue
                ordered_label = _parse_label(candidate)
                if ordered_label is not None:
                    # 字段顺序不影响明确层级；只在有限排列中选择可衔接的正序链。
                    return _ParsedLabel(text, *ordered_label[1:])
            return None
    if (total_combo := _TOTAL_THEN_COMBO.fullmatch(normalized)) is not None:
        total_label = _parse_label(
            f"{total_combo['total']}{total_combo['tunit']}"
        )
        combo_label = _parse_label(total_combo["combo"])
        if (
            total_label is not None
            and combo_label is not None
            and _physical_unit(total_combo["tunit"])
        ):
            total_value = _canonical_total(total_label)
            combo_value = _canonical_total(combo_label)
            if total_value == combo_value:
                # 「2斤 500g×2袋」同时写了总量与组合，两者一致时按组合件数读取。
                return _ParsedLabel(text, *combo_label[1:])
            if total_value[1] == combo_value[1]:
                # 「500g 1kg×2」总量与组合件数对不上，读不出一份规格的真实容量。
                return None
    if area_tail := _CARTON_TAIL_LABEL.fullmatch(normalized):
        area_base = _parse_label(area_tail["base"].strip())
        if area_base is not None and _unit(area_base.unit)[0] == "area":
            # 面积与片数已按一箱读取时，末尾箱数只放大箱数，不能重复乘片数。
            if carton := _parse_carton_tail(text, normalized):
                return carton
    if space_chain := _SPACE_CHAIN_LABEL.fullmatch(normalized):
        chain_units = (space_chain[2], space_chain[4], space_chain[6])
        if all(
            _is_multiplier(unit) or _physical_unit(unit) for unit in chain_units
        ):
            # 「500g 2袋 12盒」这类用空格分隔的三级包装，按「×」组合标注读取；
            # 「220V 5米 2卷」里的电压不是数量，交给型号前缀处理。
            written_total = _written_total_matches(space_chain)
            indexes = (1, 3) if written_total else (1, 3, 5)
            normalized = "×".join(
                f"{space_chain[index]}{space_chain[index + 1]}" for index in indexes
            )
    if "=" in normalized:
        left, _, right = normalized.partition("=")
        left_label = _parse_label(left.strip())
        if (
            left_label is None
            or left_label.amount != 1
            or (left_label.unit not in _MULTIPLIER_UNITS and left_label.unit != "份")
            or not right.strip()
        ):
            return None
        # 「1件=500g×2袋」「1箱=12瓶×500ml」左侧只声明一份规格的容器，数量按右侧读取。
        normalized = right.strip()
    if expanded := _expand_tail_parens(normalized):
        normalized = expanded
    elif (tail := _DESCRIPTIVE_TAIL.search(normalized)) is not None:
        description = tail[1].strip().removesuffix("装")
        if (
            description
            and not _physical_unit(description)
            and (
                not re.search(r"\d", description)
                or description.startswith(("约", "大约", "大概"))
            )
        ):
            # 「（赠品）」「（新包装）」「（约5-6个）」这类说明不影响包装量，
            # 去掉后继续读数量。
            normalized = normalized[: tail.start()].strip()
    if (approx := _APPROXIMATE_TAIL.search(normalized)) is not None:
        base = normalized[: approx.start()].strip()
        if base and _parse_label(base) is not None:
            # 「500g 约20小包」「1kg 10袋左右」里的件数带约数时不按该件数换算，
            # 但前面的精确包装量仍能回答按重量、按容量采购的数量。
            normalized = base
    if (each := _EACH_CONTAINER_TAIL.search(normalized)) is not None:
        base = normalized[: each.start()].strip()
        base_label = _parse_label(base) if base else None
        if (
            base_label is not None
            and base_label.pack_unit is not None
            and _same_pack_unit(base_label.pack_unit, each["unit"])
        ):
            kind, scale = _unit(each["measure"])
            base_kind, base_scale = _unit(base_label.unit)
            if (
                kind == base_kind
                and Fraction(each["amount"]) * scale == base_label.amount * base_scale
            ):
                # 「500ml×6瓶 每瓶500ml」与前面的标注一致，按已标件数读取。
                return _ParsedLabel(text, *base_label[1:])
            return None
        if (merged := _each_container_label(text, base_label, each)) is not None:
            # 「12瓶/箱 每瓶500ml」把箱内件数与每瓶容量分开写，按件数乘容量读取。
            return merged
    if (lead := _EACH_CONTAINER_LEAD.match(normalized)) is not None:
        rest = _parse_label(lead["rest"].strip())
        if (merged := _each_container_label(text, rest, lead)) is not None:
            # 「每瓶500ml 12瓶/箱」把每瓶容量写在件数前，同样按件数乘容量读取。
            return merged
    if (plus := _PLUS_AMOUNTS.fullmatch(normalized)) is not None:
        left_number, left_unit, right_number, right_unit = plus.groups()
        kind, scale = _unit(left_unit)
        right_kind, right_scale = _unit(right_unit)
        if kind != right_kind:
            # 「500g+500ml」把重量与容量相加，读不出单件数量。
            return None
        left_amount = Fraction(left_number) * scale
        right_amount = Fraction(right_number) * right_scale
        if left_amount == right_amount:
            # 「500g+500g」写的是两份同量商品，一份规格含两件。
            return _ParsedLabel(text, Fraction(left_number), left_unit, 2)
        return _ParsedLabel(text, (left_amount + right_amount) / scale, left_unit)
    if (plus_times := _PLUS_TIMES.fullmatch(normalized)) is not None:
        first_label = _parse_label(plus_times["first"])
        part_kind, part_scale = _unit(plus_times["unit"])
        if (
            first_label is not None
            and first_label.pack_unit is None
            and first_label.outer_unit is None
            and first_label.count == 1
            and part_kind == _unit(first_label.unit)[0]
            and part_kind in {"mass", "volume", "length"}
            and (
                plus_times["cunit"] is None
                or _unit(plus_times["cunit"])[0] == part_kind
            )
        ):
            first_scale = _unit(first_label.unit)[1]
            subtotal = Fraction(plus_times["amount"]) * Fraction(plus_times["count"])
            total = (
                first_label.total * first_scale + subtotal * part_scale
            ) / first_scale
            # 「50ml正装+15ml×2」一份规格含正装与按件数计的加购，成交容量是两者之和。
            return _ParsedLabel(text, total, first_label.unit)
    if re.search(r"[+＋]", normalized):
        parts = re.split(r"\s*[+＋]\s*", normalized)
        if len(parts) >= 2 and all(parts):
            added = [_parse_label(part) for part in parts]
            if all(label is not None for label in added):
                first = added[0]
                kind = _unit(first.unit)[0]
                first_scale = _unit(first.unit)[1]
                same_kind = all(
                    _unit(label.unit)[0] == kind for label in added[1:]
                )
                total = sum(
                    (
                        label.total * _unit(label.unit)[1]
                        for label in added
                    ),
                    Fraction(0),
                ) / first_scale
                if same_kind and all(
                    label.pack_unit is None
                    and label.outer_unit is None
                    and label.count == 1
                    and not label.layers
                    for label in added
                ):
                    # 「50ml+15ml+10ml」只写了同计量单位的总量，逐项相加即可。
                    return _ParsedLabel(text, total, first.unit)
                if (
                    kind in {"mass", "volume", "length"}
                    and same_kind
                    and all(
                        label.pack_unit is not None
                        and label.outer_unit is None
                        and not label.layers
                        and _same_pack_unit(first.pack_unit, label.pack_unit)
                        for label in added
                    )
                ):
                    count = sum(label.count for label in added)
                    # 不同单件容量不能伪写成平均每件量；保留总量和明确的容器总件数。
                    return _ParsedLabel(
                        text, total, first.unit, layers=((first.pack_unit, count),)
                    )
    if (repeat := _LAYERED_REPEAT.fullmatch(normalized)) is not None:
        # 「6瓶/箱 500ml×6」箱内件数与容量乘数一致时按整箱读取。
        if Fraction(repeat["count"]) == Fraction(repeat["again"]):
            merged = _parse_label(
                f"{repeat['amount']}{repeat['measure']}×{repeat['count']}"
                f"{repeat['unit']}/{repeat['box']}"
            )
            if merged is not None and _physical_unit(merged.unit):
                return merged
    if (total := _TOTAL_COUNT_TAIL.fullmatch(normalized)) is not None:
        # 「500g/袋 共3袋」这类在末尾补总件数的写法，按每袋容量乘总袋数读取。
        base = total["base"].strip()
        base_label = _parse_label(base)
        count = _positive_integer(total["count"], minimum=1)
        if (
            base_label is not None
            and _same_kind(base_label.unit, total["unit"])
            and Fraction(total["count"]) == base_label.total
        ):
            # 「8袋/盒 3盒 共24袋」「10片/盒 3盒/箱 2箱 共60片」末尾总量与已标层数换算一致。
            return _ParsedLabel(text, *base_label[1:])
        if (
            base_label is not None
            and base_label.pack_unit is not None
            and base_label.outer_unit is None
            and not base.startswith("整箱")
            and not base.endswith("整箱")
            and total["unit"] in _MULTIPLIER_UNITS
            and (
                base_label.count == 1
                and _same_pack_unit(base_label.pack_unit, total["unit"])
                or base_label.count > 1
                and not _same_pack_unit(base_label.pack_unit, total["unit"])
            )
            and count is not None
        ):
            # 「每片500g 3片 共2盒」改写成现有每件规格加外层件数结构，
            # 由 _EACH_THEN_COUNT 校验容器层级；其他组合仍按乘号链解析。
            separator = " " if base.startswith("每") else "×"
            normalized = f"{base}{separator}{count}{total['unit']}"
        elif (
            base_label is not None
            and base_label.pack_unit is not None
            and base_label.outer_unit is None
            and count is not None
            and base_label.count == count
            and _same_pack_unit(base_label.pack_unit, total["unit"])
        ):
            # 「500g×2袋 共2袋」末尾总袋数与标注一致，按标注读取。
            return _ParsedLabel(
                text, base_label.amount, base_label.unit, base_label.count,
                base_label.pack_unit,
            )
        elif (
            base_label is not None
            and base_label.pack_unit is not None
            and base_label.outer_unit is None
            and count is not None
            and _same_pack_unit(base_label.unit, total["unit"])
            and _bare_unit(base_label.pack_unit) in _CARTON_UNITS
            and (per_case := base_label.amount * base_label.count) > 0
            and count % per_case == 0
        ):
            # 「6卷/提 共30卷」「24包/箱 共120包」按总量折算成外层件数。
            return _ParsedLabel(
                text, base_label.amount, base_label.unit,
                int(count / per_case), base_label.pack_unit,
            )
        elif (
            base_label is not None
            and base_label.outer_unit is not None
            and count is not None
        ):
            layer_totals = _complete_layer_totals(base_label)
            matched = [
                layer_count
                for unit, layer_count in layer_totals
                if _same_pack_unit(unit, total["unit"])
            ]
            if len(matched) == 1:
                layer_total = matched[0]
                if count == layer_total:
                    # 已写购买箱数时，总件数只能复核各层，不能覆盖箱数。
                    return _ParsedLabel(text, *base_label[1:])
                if (
                    base_label.outer_count == 1
                    and not _has_written_outer_count(base, base_label.outer_unit)
                    and count % layer_total == 0
                ):
                    # 未写购买箱数时，任意一层的总件数都可按整数倍反推并同步各层。
                    ratio = count // layer_total
                    layers = tuple(
                        (unit, layer_count * ratio)
                        for unit, layer_count in layer_totals
                    )
                    return _ParsedLabel(
                        text, base_label.amount, base_label.unit, base_label.count,
                        base_label.pack_unit, base_label.outer_unit,
                        base_label.outer_count * ratio, layers,
                    )
    if (total_amount := _TOTAL_AMOUNT_TAIL.fullmatch(normalized)) is not None:
        # 「500g×12袋 共6000g」末尾补的总量与标注换算一致时按标注读取。
        base = total_amount["base"].strip()
        base_label = _parse_label(base)
        if base_label is not None and _physical_unit(total_amount["unit"]):
            stated = Fraction(total_amount["amount"]) * _unit(total_amount["unit"])[1]
            base_kind = _unit(base_label.unit)[0]
            if base_kind not in {"mass", "volume", "length", "area"}:
                # 「20小包 共500g」只写了件数与总量时，按总量平摊到每件。
                pieces = base_label.total
                if (
                    base_label.count == 1
                    and base_label.pack_unit is None
                    and base_label.outer_unit is None
                    and pieces.denominator == 1
                    and pieces >= 2
                ):
                    return _ParsedLabel(
                        text, Fraction(total_amount["amount"]) / pieces,
                        total_amount["unit"], int(pieces), base_label.unit,
                    )
                return None
            if _unit(total_amount["unit"])[0] != base_kind:
                # 同数值的不同计量维度不能互相复核，例如 1500g 与 1500ml。
                return None
            canonical = _canonical_total(base_label)[0]
            if stated != canonical:
                if (
                    (
                        _EACH_CHAIN.fullmatch(base) is not None
                        or ("/" in base and bool(base_label.layers))
                    )
                    and base_label.outer_unit is not None
                    and base_label.outer_count == 1
                    and not _has_written_outer_count(base, base_label.outer_unit)
                    and canonical > 0
                ):
                    ratio = stated / canonical
                    if ratio.denominator == 1 and ratio >= 1:
                        counted = _parse_label(
                            f"{base} 共{ratio}{base_label.outer_unit}"
                        )
                        if counted is not None:
                            # 总量是每盒总量的整数倍时，复用外层件数解析同步放大各层。
                            return _ParsedLabel(text, *counted[1:])
                # 总量不能折算成整数外层时保持待确认，不按任一侧静默换算。
                return None
            return _ParsedLabel(text, *base_label[1:])
    if (jin_liang := _JIN_LIANG.fullmatch(normalized)) is not None:
        # 「一斤二两」「两斤八两」按 1 斤 10 两换算成斤，支持克、斤、两核价。
        jin = _small_count(jin_liang["jin"])
        liang = _small_count(jin_liang["liang"])
        if jin is not None and liang is not None and jin >= 1 and 1 <= liang < 10:
            return _ParsedLabel(text, Fraction(jin * 10 + liang, 10), "斤")
    if (jin_count := _JIN_LIANG_COUNT.fullmatch(normalized)) is not None:
        # 「一斤二两 2袋」按每袋一斤二两乘袋数换算。
        count = _positive_integer(jin_count["count"], minimum=1)
        jin = _small_count(jin_count["jin"])
        liang = _small_count(jin_count["liang"])
        if (
            count is not None
            and jin is not None
            and liang is not None
            and jin >= 1
            and 1 <= liang < 10
            and (_is_multiplier(jin_count["unit"]) or _physical_unit(jin_count["unit"]))
        ):
            return _ParsedLabel(
                text, Fraction(jin * 10 + liang, 10), "斤", count, jin_count["unit"],
            )
    if (set_multiple := _SET_MULTIPLE.fullmatch(normalized)) is not None:
        count = (
            _positive_integer(set_multiple["count"], minimum=1)
            if re.fullmatch(_NUMBER, set_multiple["count"])
            else _chinese_number(set_multiple["count"])
        )
        if count is not None and count >= 1:
            # 「3件套 两套」写的是两套每套三件的规格，一份规格就是这两套。
            return _ParsedLabel(text, Fraction(count), "套")
    if (cn_count := _CN_COUNT_AFTER_AMOUNT.fullmatch(normalized)) is not None:
        count = _chinese_number(cn_count["count"])
        if (
            count is not None
            and count >= 1
            and _physical_unit(cn_count["unit"])
            and _bare_unit(cn_count["cunit"]) in _COUNT_UNITS
        ):
            # 「500g 两袋」「500g两袋」用汉语数字写件数时按容量乘件数读取。
            normalized = (
                f"{cn_count['amount']}{cn_count['unit']} "
                f"{count}{cn_count['cunit']}"
            )
    if (before_each := _COUNT_BEFORE_EACH.fullmatch(normalized)) is not None:
        count = (
            _positive_integer(before_each["count"], minimum=1)
            if re.fullmatch(_NUMBER, before_each["count"])
            else _chinese_number(before_each["count"])
        )
        amount = (
            _positive_integer(before_each["amount"], minimum=1)
            if re.fullmatch(_NUMBER, before_each["amount"])
            else _chinese_number(before_each["amount"])
        )
        if (
            count is not None
            and amount is not None
            and _same_pack_unit(before_each["unit"], before_each["same"])
        ):
            # 「2盒 每盒10片」把件数写在每件内容量前，按「每盒10片 2盒」读取。
            normalized = (
                f"每{before_each['unit']}{amount}"
                f"{before_each['measure']} {count}{before_each['unit']}"
            )
    if (sized := _SIZE_PREFIX.fullmatch(normalized)) is not None:
        inner = _parse_label(sized["rest"].strip())
        if inner is not None and _physical_unit(inner.unit):
            # 「42码 2双装」开头的鞋码只说明尺码，包装件数按后面读取。
            return _ParsedLabel(text, *inner[1:])
    if (digitized := _digitize_chinese(normalized)) is not None:
        inner = _parse_label(digitized)
        if inner is not None and _physical_unit(inner.unit):
            return _ParsedLabel(
                text, inner.amount, inner.unit, inner.count, inner.pack_unit,
                inner.outer_unit, inner.outer_count,
            )
    if (inline := _INLINE_CONTAINER_COUNT.fullmatch(normalized)) is not None:
        # 「750ml 瓶装 6瓶」「2.5L 坛装 1坛」把单件容量、容器与件数写在同一格。
        inner = _parse_label(inline["base"].strip())
        count = _positive_integer(inline["count"], minimum=1)
        if (
            inner is not None
            and count is not None
            and inner.count == 1
            and inner.pack_unit is None
            and inner.outer_unit is None
            and _unit(inner.unit)[0] in {"mass", "volume", "length"}
        ):
            return _ParsedLabel(text, inner.amount, inner.unit, count, inline["unit"])
    if normalized.endswith("装") and not normalized.endswith(("整箱装", "箱装")):
        # 「10片装」「3件装」「500张*3包装」这类以「装」结尾的规格按去掉该字后的数量读取。
        inner = _parse_label(normalized[: -1])
        if inner is not None and (
            _physical_unit(inner.unit) or _bare_unit(inner.unit) in _CONTENT_UNITS
        ):
            if (
                inner.count == 1
                and inner.pack_unit is None
                and inner.outer_unit is None
                and _unit(inner.unit)[0] in {"mass", "volume", "length"}
                and (container := _CONTAINER_PACKAGING.search(normalized)) is not None
                and container.end() == len(normalized)
            ):
                # 「900g 罐装」「750ml 单瓶装」里的容器说明是一份规格的一件容器。
                return _ParsedLabel(
                    text, inner.amount, inner.unit, 1, container["unit"]
                )
            return inner
    if (container := _CONTAINER_PACKAGING.fullmatch(normalized)) is not None:
        # 「900g 罐装」「750ml 瓶装」里的容器说明是一份规格的一件容器，
        # 单件容量另在别的字段标注时按「容量×1件」合并。
        return _ParsedLabel(text, 1, container["unit"])
    if (single := _SINGLE_CONTAINER_TAIL.fullmatch(normalized)) is not None:
        # 「1L 单瓶」「5kg 单袋」里的「单X」说明一份规格就是一件容器。
        inner = _parse_label(single["base"])
        if (
            inner is not None
            and inner.count == 1
            and inner.pack_unit is None
            and inner.outer_unit is None
            and _unit(inner.unit)[0] in {"mass", "volume", "length"}
        ):
            return _ParsedLabel(text, inner.amount, inner.unit, 1, single["unit"])
    if normalized.startswith(("整箱", "箱装")) or normalized.endswith(("整箱", "箱装")):
        # 「整箱12瓶」「12瓶整箱」「500ml×12瓶 箱装」表示一份规格就是一整箱，
        # 箱内数量按标注读取。
        leading = normalized.startswith(("整箱", "箱装"))
        inner = _parse_label((normalized[2:] if leading else normalized[:-2]).strip())
        if inner is not None and _physical_unit(inner.unit):
            if inner.outer_unit is not None:
                # 「整箱装 12瓶/箱 500ml」已标整箱，前缀只是重复说明。
                if _same_pack_unit(inner.outer_unit, "箱"):
                    return _ParsedLabel(text, *inner[1:])
                # 「500g×2袋×6盒 整箱」在已标中层外再套一整箱。
                layers = _layer_totals(inner)
                return _ParsedLabel(
                    text, inner.amount, inner.unit,
                    inner.count * inner.outer_count, inner.pack_unit,
                    "箱", 1, (*layers, ("箱", 1)),
                )
            return _wrap_whole(text, inner, "箱")
    if (packed := _PACKAGING_PREFIX.match(normalized)) is not None:
        # 「盒装500ml×12瓶」前缀写的是整份规格的容器，一份规格就是一整盒，
        # 盒内件数与单件容量仍按后面的标注读取，不能少算成一瓶。
        packed_unit = packed["unit"]
        inner = _parse_label(normalized[packed.end():].strip())
        if inner is not None and _physical_unit(inner.unit):
            if inner.pack_unit is not None and _same_pack_unit(inner.pack_unit, packed_unit):
                # 「袋装500g×2袋」前缀只是重复说明，按已标注读取。
                return _ParsedLabel(text, *inner[1:])
            if (
                (
                    _bare_unit(packed_unit) in _PAIR_UNITS
                    or _bare_unit(packed_unit) in _PAIR_VARIANT_UNITS
                )
                and _pack_count(inner)
                and _bare_unit(inner.unit) in _COUNT_UNITS
            ):
                # 「双装 5包」「对装 4包」先写每包装一双/一对、再写外层包装数，
                # 件数是外层包装数，不能把整份规格当成一双。
                return _ParsedLabel(
                    text, Fraction(1), packed_unit, int(inner.amount), inner.unit,
                )
            return _wrap_whole(text, inner, packed_unit)
    for area_pattern in (_AREA_BOX_PIECES, _AREA_BOX_AMOUNT_FIRST):
        area = area_pattern.fullmatch(normalized)
        if area is None:
            continue
        count = _positive_integer(area["count"], minimum=1)
        area_unit = _unit(area["area"])
        boxes = {box for box in (area["box1"], area["box2"]) if box}
        if (
            count is not None
            and area["cunit"] in _COUNT_UNITS
            and area_unit[0] == "area"
            and len(boxes) <= 1
            and all(box in _OUTERMOST_UNITS for box in boxes)
        ):
            # 「4片 1.44㎡/箱」「1.44㎡/箱 4片」都写在同一格时，单件面积按一箱平摊。
            return _ParsedLabel(
                text, Fraction(area["amount"]) / count, area["area"], count,
                area["cunit"], boxes.pop() if boxes else None, 1,
            )
    if _SET_COUNT.fullmatch(normalized) is not None:
        # 「4件套」「十件套」里的件数是套装内容，一份规格仍是一套。
        return _ParsedLabel(text, Fraction(1), "套")
    if match := _QUANTITY_LABEL.fullmatch(normalized):
        return _ParsedLabel(text, Fraction(match[1]), match[2], 1, match[3])
    if match := _CHAIN_LABEL.fullmatch(normalized):
        return _parse_chain(text, match)
    if match := _CHAIN_BOX_LABEL.fullmatch(normalized):
        # 「500g×2袋 12盒/箱」把内层件数、外层件数与整箱写在一行。
        if boxed := _parse_chain_box(text, match):
            return boxed
        # 「12盒×2袋×500g/箱」把箱内两层件数写在容量前面。
        if layered := _parse_layer_box_tail(text, match):
            return layered
    if match := _COUNT_CHAIN_LABEL.fullmatch(normalized):
        # 「1件12瓶500ml」「1箱12瓶500ml」把外层件数写在最前面。
        if counted := _parse_count_chain(text, match):
            return counted
    if match := _COUNT_THEN_BOX_LABEL.fullmatch(normalized):
        # 「12瓶500ml/箱」「500ml/12瓶/箱」把箱内件数与单件容量写在整箱单位之前。
        if counted := _parse_count_then_box(text, match):
            return counted
    if match := _INNER_BOX_FIRST_LABEL.fullmatch(normalized):
        # 「12袋/箱×500g」先写箱内件数与整箱，再写单件容量。
        if boxed := _parse_inner_box_first(text, match):
            return boxed
    if match := _SLASH_COMBO_LABEL.fullmatch(normalized):
        # 「500张/包×3包」按每包数量乘包装件数换算。
        pack_unit, outer_unit = match[3], match[5]
        if outer_unit is not None and not _same_pack_unit(pack_unit, outer_unit):
            return None
        count = _positive_integer(match[4], minimum=1)
        if count is None:
            return None
        return _ParsedLabel(text, Fraction(match[1]), match[2], count, pack_unit)
    if match := _MIXED_SLASH_LABEL.fullmatch(normalized):
        if mixed := _parse_mixed_slash(text, match):
            return mixed
    if match := _INNER_SLASH_CHAIN_LABEL.fullmatch(normalized):
        # 「20包/箱 500张/包」这类外层写在前面的标注留给逐层连乘读取。
        if pair := _parse_slash_pair(text, match):
            return pair
    if match := _SPLIT_SLASH_PAIR_LABEL.fullmatch(normalized):
        if pair := _parse_slash_pair(text, match):
            return pair
    if match := _OUTER_INNER_BOX_LABEL.fullmatch(normalized):
        if boxed := _parse_outer_inner_box(text, match):
            return boxed
    if match := _BOX_FIRST_AMOUNT_LABEL.fullmatch(normalized):
        # 「12瓶/箱 500ml」先写箱内件数与整箱，再用空格补单件容量。
        if boxed := _parse_box_first_amount(text, match):
            return boxed
    if match := _COUNT_FIRST_SLASH_LABEL.fullmatch(normalized):
        # 「2×500g/袋」：件数在前，单件容量与包装单位写在后面。
        count = _positive_integer(match[1], minimum=1)
        if count is None:
            return None
        if match[4] in _CARTON_UNITS:
            # 「24×500ml/箱」的「/箱」写的是整份规格就是一整箱，不是箱内件数。
            return _ParsedLabel(
                text, Fraction(match[2]), match[3], count, None, match[4], 1,
            )
        return _ParsedLabel(text, Fraction(match[2]), match[3], count, match[4])
    if (nested := _OUTER_COUNT_THEN_INNER.fullmatch(normalized)) is not None:
        count = _positive_integer(nested["outer_count"], minimum=1)
        if (
            count is not None
            and _is_multiplier(nested["outer"])
            and not _same_pack_unit(nested["outer"], nested["unit"])
        ):
            # 「5盒×100只/盒」按每盒 100 只、共 5 盒读取，斜杠后的重复量词是外层。
            return _ParsedLabel(
                text, Fraction(nested["amount"]), nested["unit"], count,
                nested["outer"],
            )
    if match := _COMBO_LABEL.fullmatch(normalized):
        first = (Fraction(match[1]), match[2])
        second = (Fraction(match[3]), match[4])
        if _is_multiplier(first[1]) and not _is_multiplier(second[1]):
            amount, factor = second, first
        elif _is_multiplier(second[1]) and not _is_multiplier(first[1]):
            amount, factor = first, second
        elif _is_multiplier(first[1]) and _is_multiplier(second[1]):
            # 「12瓶×2箱」「2盒×12瓶」：两种量词都按件计数时，外层单位决定顺序。
            if _unit(first[1])[0] == _unit(second[1])[0]:
                return None
            first_piece = _bare_unit(first[1]) in _PIECE_COUNT_UNITS
            second_piece = _bare_unit(second[1]) in _PIECE_COUNT_UNITS
            first_rank = _CONTAINER_RANK.get(_bare_unit(first[1]))
            second_rank = _CONTAINER_RANK.get(_bare_unit(second[1]))
            if first_piece != second_piece:
                # 「3包×20只」小件在内层，包在外层，不能按书写顺序把包当内容件数。
                amount, factor = (first, second) if first_piece else (second, first)
            elif (
                first_rank is not None
                and second_rank is not None
                and first_rank != second_rank
            ):
                amount, factor = (
                    (second, first) if first_rank > second_rank else (first, second)
                )
            elif first[1] in _OUTER_UNITS and second[1] not in _OUTER_UNITS:
                amount, factor = second, first
            else:
                amount, factor = first, second
        elif first[1] in _ITEM_FACTOR_UNITS and _physical_unit(second[1]):
            # 「1.2g×100片」按每片 1.2g 共 100 片读取。
            amount, factor = second, first
        elif second[1] in _ITEM_FACTOR_UNITS and _physical_unit(first[1]):
            amount, factor = first, second
        else:
            return None
        count = _positive_integer(str(factor[0]), minimum=1)
        if count is None:
            return None
        return _ParsedLabel(text, amount[0], amount[1], count, factor[1])
    if match := _COUNT_FIRST_LABEL.fullmatch(normalized):
        if _unit(match[3])[0] == "length":
            # 「45×50cm」「20×30cm」是商品尺寸，不是每份件数，不能当作包装量。
            return None
        count = _positive_integer(match[1])
        if count is None:
            return None
        return _ParsedLabel(text, Fraction(match[2]), match[3], count)
    if match := _COUNT_LAST_LABEL.fullmatch(normalized):
        count = _positive_integer(match[3])
        if count is None:
            return None
        return _ParsedLabel(text, Fraction(match[1]), match[2], count)
    if (packaged := _PACKAGED_COUNT.fullmatch(normalized)) is not None:
        pieces = _positive_integer(packaged["count"], minimum=1)
        packs = _positive_integer(packaged["packs"], minimum=1)
        if (
            pieces is not None
            and packs is not None
            and _bare_unit(packaged["cunit"]) in _COUNT_UNITS
            and packaged["outer"] in _MULTIPLIER_UNITS | _CARTON_UNITS
            and not _same_pack_unit(packaged["cunit"], packaged["outer"])
        ):
            # 「50只装 3包」按每包 50 只、共 3 包读取，不能把包数当成单件数量。
            return _ParsedLabel(
                text, Fraction(pieces), packaged["cunit"], packs, packaged["outer"],
            )
    if match := _OUTER_INNER_LABEL.fullmatch(normalized):
        first_unit = match[2].removesuffix("装")
        second_unit = match[4]
        first_count = _positive_integer(match[1], minimum=1)
        second_count = _positive_integer(match[3], minimum=1)
        if (
            first_unit in _CONTENT_UNITS
            and second_unit in _MULTIPLIER_UNITS
            and first_count
            and second_count
            and not _same_pack_unit(first_unit, second_unit)
        ):
            # 「12只 3包」「100抽 5包」前面写每包内容件数、后面写包数，
            # 按内容件数乘包数读取，不能把内容件数当成外层件数。
            return _ParsedLabel(
                text, Fraction(match[1]), first_unit, second_count, second_unit
            )
        if (
            first_unit in _ITEM_UNITS
            and first_count == 1
            and _physical_unit(second_unit)
        ):
            # 「1件6瓶」把外层一件写成前面，单件数量写在后面。
            return _ParsedLabel(text, Fraction(match[3]), second_unit, first_count, first_unit)
        if second_unit in _ITEM_UNITS and _physical_unit(first_unit) and second_count:
            # 「6瓶2件」把单件数量写在前面，外层件数写在后面。
            return _ParsedLabel(text, Fraction(match[1]), first_unit, second_count, second_unit)
        if first_unit in _MULTIPLIER_UNITS and _physical_unit(second_unit) and first_count:
            if second_unit in _MULTIPLIER_UNITS and second_count:
                first_rank = _CONTAINER_RANK.get(_bare_unit(first_unit))
                second_rank = _CONTAINER_RANK.get(_bare_unit(second_unit))
                if first_rank is None or second_rank is None or first_rank == second_rank:
                    # 两层容器大小相同或读不出大小时，分不清谁在外面。
                    return None
                if first_rank > second_rank:
                    # 「2盒 12瓶」外层容器写在前面。
                    return _ParsedLabel(
                        text, Fraction(match[3]), second_unit, first_count, first_unit
                    )
                # 「12瓶 3盒」箱内件数写在前面。
                return _ParsedLabel(
                    text, Fraction(match[1]), first_unit, second_count, second_unit
                )
            # 「2包500张」：两个量词都按包装计数时以开头的件数为准。
            return _ParsedLabel(text, Fraction(match[3]), second_unit, first_count, first_unit)
        if (
            second_unit in _MULTIPLIER_UNITS
            or (
                _unit(first_unit)[0] == "length"
                and second_unit in _CONTENT_UNITS
            )
        ) and _physical_unit(first_unit) and second_count:
            # 「500g 2袋」「2.4m 3张」：单件计量在前、件数在后。
            # 重量加片数可能是总重，只有长度能明确按每件长度连乘。
            return _ParsedLabel(text, Fraction(match[1]), first_unit, second_count, second_unit)
    if match := _TWO_AMOUNTS.fullmatch(normalized):
        if _physical_unit(match[2]) and _physical_unit(match[4]):
            first = _ParsedLabel(text, Fraction(match[1]), match[2])
            second = _ParsedLabel(text, Fraction(match[3]), match[4])
            if _canonical_total(first) != _canonical_total(second):
                # 「2.5kg 4斤」两个计量对不上时保持待确认，不按任一侧静默换算。
                return None
            # 「2.5kg 5斤」「1.5L 1500ml」同格写了两种等价计量，按前一种换算。
            return first
    if joined := _parse_joined_labels(text, normalized):
        return joined
    if carton := _parse_carton_tail(text, normalized):
        # 「500ml×12瓶/箱 2箱」按每箱标注再乘购买箱数读取。
        return carton
    if tail := _parse_bare_tail_count(text, normalized):
        # 「500g×2袋×12」末尾只写数量时按同一包装层继续相乘。
        return tail
    if each := _EACH_THEN_TOTAL.fullmatch(normalized):
        # 「每提10卷 共6提」先写每层内容量、再写一份规格含几层。
        if counted := _parse_each_then_total(text, each):
            return counted
    if (each_count := _EACH_THEN_COUNT.fullmatch(normalized)) is not None:
        per_unit = each_count["per_unit"]
        outer_unit = each_count["outer_unit"]
        per_rank = _CONTAINER_RANK.get(_bare_unit(per_unit))
        outer_rank = (
            _CONTAINER_RANK.get(_bare_unit(outer_unit))
            if outer_unit is not None else None
        )
        count = _positive_integer(each_count["count"], minimum=1)
        outer_count = _positive_integer(each_count["outer_count"] or "1", minimum=1)
        amount = Fraction(each_count["amount"])
        if (
            count is not None
            and outer_count is not None
            and amount > 0
            and (per_unit in _COUNT_UNITS or per_unit in _MULTIPLIER_UNITS)
            and (
                _physical_unit(each_count["unit"])
                or each_count["unit"] in _COUNT_UNITS
            )
            and not _same_pack_unit(per_unit, each_count["unit"])
            and (
                outer_unit is None
                or (
                    _is_multiplier(outer_unit)
                    and not _same_pack_unit(per_unit, outer_unit)
                    and (
                        _bare_unit(per_unit) in _CONTENT_UNITS
                        or (
                            per_rank is not None
                            and outer_rank is not None
                            and per_rank < outer_rank
                        )
                    )
                )
            )
        ):
            # 「每箱6瓶 2箱」按每箱件数乘箱数；「每片1.2g 100片」按每片剂量乘片数。
            if outer_unit is not None:
                # 「每片0.25g 24片 5盒」再保留片外的盒层，不按一盒或一片猜测。
                return _ParsedLabel(
                    text, amount, each_count["unit"], count, per_unit,
                    outer_unit, outer_count,
                    ((per_unit, count * outer_count), (outer_unit, outer_count)),
                )
            return _ParsedLabel(
                text, amount, each_count["unit"], count, per_unit,
            )
    if each := _TOTAL_THEN_EACH.fullmatch(normalized):
        # 「共12包 每包500张」把总件数写在前面时同样按层数换算。
        if counted := _parse_each_then_total(text, each):
            return counted
    for pattern in _TOTAL_PER_COUNT_PATTERNS:
        total_count = pattern.fullmatch(normalized)
        if total_count is None:
            continue
        total_kind, total_scale = _unit(total_count["tunit"])
        per_kind, per_scale = _unit(total_count["punit"])
        count = _positive_integer(total_count["count"], minimum=1)
        if (
            total_kind == per_kind
            and _known_amount_unit(total_count["punit"])
            and count is not None
            and Fraction(total_count["total"]) * total_scale
            == Fraction(total_count["per"]) * per_scale * count
        ):
            # 三项事实换序不影响结果；总量与每件量乘件数一致时才按该件数读取。
            return _ParsedLabel(
                text, Fraction(total_count["per"]), total_count["punit"],
                count, total_count["cunit"],
            )
    if combo_total := _COMBO_WRITTEN_TOTAL.fullmatch(normalized):
        per_kind, per_scale = _unit(combo_total["punit"])
        total_kind, total_scale = _unit(combo_total["tunit"])
        count = _positive_integer(combo_total["count"], minimum=1)
        if (
            per_kind == total_kind
            and _known_amount_unit(combo_total["punit"])
            and count is not None
            and Fraction(combo_total["per"]) * per_scale * count
            == Fraction(combo_total["total"]) * total_scale
        ):
            # 「500g×2袋 1kg」袋装组合与末尾总量一致时按两袋读取。
            return _ParsedLabel(
                text, Fraction(combo_total["per"]), combo_total["punit"],
                count, combo_total["cunit"],
            )
    if folded := _parse_folded_chain(text, normalized):
        # 「500g/袋，2袋/盒，12盒/箱」按每层件数连乘、整箱收尾读取。
        return folded
    if (stripped := _TRAILING_NOTE.sub("", normalized)) != normalized:
        inner = _parse_label(stripped)
        if inner is not None and (
            _physical_unit(inner.unit)
            or inner.pack_unit is not None
            or inner.count > 1
        ):
            # 「500g×2袋 真空装」末尾的包装说明不带数量，去掉后照常换算；
            # 「16GB×2条 内存」的容量型号不是已知单位，但条数已写明。
            return _ParsedLabel(text, *inner[1:])
    if (model := _TRAILING_MODEL.search(normalized)) is not None:
        inner = _parse_label(normalized[: model.start()])
        if inner is not None and _physical_unit(inner.unit):
            # 「500张/包 5包/箱 A4纸」末尾的纸张型号不是件数，包装量照常读取。
            return _ParsedLabel(text, *inner[1:])
    if prefixed := _parse_prefixed_label(text, normalized):
        # 「75%酒精500ml×24瓶」「维达120抽×6包」这类前置商品名不影响后面的包装量。
        return prefixed
    return None


_JOINED_SEPARATOR = re.compile(r"\s*[；;，,]\s*")
_CHAIN_SEPARATOR = re.compile(r"\s*[×xX*＊]\s*")
_SPACE_SEPARATOR = re.compile(r"\s+")
_TRAILING_NOTE = re.compile(r"\s+[^\d\s]+$")
# 「500张/包 5包/箱 A4纸」「500张 1包 16K纸」末尾的型号只说明规格型号。
_TRAILING_MODEL = re.compile(
    r"\s+(?:[A-Za-z]{1,6}\d{1,4}(?:\.\d+)*|\d{1,3}\s*[Kk](?![A-Za-z]))"
    r"[^\d\s]{0,4}$"
)
# 「1L 单瓶」「5kg 单袋」里的「单X」说明一份规格就是一件容器。
_SINGLE_CONTAINER_TAIL = re.compile(
    rf"^(?P<base>.+?)\s*单(?P<unit>{_CONTAINER_SUFFIX_UNITS})$"
)
# 「400g 1罐 1段」「900g 罐装 3段」末尾的段数是奶粉的适用阶段，不是件数。
_TRAILING_STAGE = re.compile(
    rf"\s*(?:适用|适合)?\s*(?:{_NUMBER}|[一二三四五六七八九十]+)\s*段(?:奶粉|装)?$"
)
# 「500张/包 5包/箱 70g」末尾的克重是纸张规格，不是整包重量。
_TRAILING_SPEC_AMOUNT = re.compile(rf"\s+(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})$")
# 「500g×12袋（2袋/盒×6盒）」括号里的分层件数与已标注袋数可以互相核对。
_LAYER_PAREN_CHECK = re.compile(
    rf"^(?P<base>.+?)\s*[(（]\s*(?P<per>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s*[/／]\s*(?P<box>{_UNIT})\s*[×xX*＊]\s*(?P<boxes>{_NUMBER})\s*(?P=box)\s*[)）]$"
)
# 「1斤半」「两斤半」按 1.5 斤、2.5 斤读取。
_HALF_JIN = re.compile(rf"(?P<jin>{_NUMBER})\s*斤半")
# 「4件套」「十件套」里的件数是套装内容，一份规格仍是一套。
_SET_COUNT = re.compile(rf"^(?:{_NUMBER}|[一二两三四五六七八九十]+)\s*件套$")


def _parse_folded_chain(text: str, normalized: str) -> _ParsedLabel | None:
    """「500g/袋，2袋/盒，12盒/箱」这类多层标注按每层件数连乘，整箱收尾。"""
    segments: list[str] = []
    for part in _JOINED_SEPARATOR.split(normalized):
        for chunk in _CHAIN_SEPARATOR.split(part):
            segments.extend(segment for segment in _SPACE_SEPARATOR.split(chunk) if segment.strip())
    if not 2 <= len(segments) <= 5:
        return None
    label = _folded_chain_label(text, segments)
    if label is not None:
        return label
    # 「20包/箱 500张/包」把外层写在前面时，倒过来仍能按逐层件数连乘。
    return _folded_chain_label(text, list(reversed(segments)))


def _ordered_by_slash_chain(labels: list[_ParsedLabel]) -> list[_ParsedLabel] | None:
    """按斜杠写明的层间关系排序：「100只/包×6包/提×4提/箱」由内到外还原。"""
    remaining = list(labels)
    starts = [
        label
        for label in remaining
        if not any(
            other is not label
            and other.pack_unit is not None
            and _same_pack_unit(other.pack_unit, label.unit)
            for other in remaining
        )
    ]
    if len(starts) != 1:
        return None
    ordered = [starts[0]]
    remaining.remove(starts[0])
    while remaining:
        current = ordered[-1]
        if current.pack_unit is None:
            return None
        matched = [
            label for label in remaining if _same_pack_unit(current.pack_unit, label.unit)
        ]
        if len(matched) > 1:
            # 「包」「袋」同义时，优先选与斜杠后量词写法完全一致的那一层。
            exact = [
                label for label in matched
                if _bare_unit(label.unit) == _bare_unit(current.pack_unit)
            ]
            if len(exact) == 1:
                matched = exact
        if len(matched) != 1:
            return None
        ordered.append(matched[0])
        remaining.remove(matched[0])
    return ordered


def _content_then_slash_chain(labels: list[_ParsedLabel]) -> list[_ParsedLabel] | None:
    """「100只 3包/提 2提」先写每包内容件数、再用斜杠写明外层，把内容件数放在最内层。"""
    if len(labels) < 3:
        return None
    head = labels[0]
    if head.pack_unit is not None or _bare_unit(head.unit) not in _CONTENT_UNITS:
        return None
    if _positive_integer(str(head.amount), minimum=1) is None:
        return None
    if labels[1].pack_unit is None or not _is_multiplier(labels[1].unit):
        # 后一段没有用斜杠写明包是更外层的件数时，读不出这些内容件数属于哪一层。
        return None
    rest = _ordered_by_slash_chain(labels[1:])
    if rest is None or len(rest) != len(labels) - 1:
        return None
    return [head, *rest]


def _content_then_rank_chain(labels: list[_ParsedLabel]) -> list[_ParsedLabel] | None:
    """「2提×3包×100只」先写外层、末尾写每包内容件数时，按容器大小把内容件数放回最内层。"""
    if len(labels) < 3:
        return None
    head = labels[0]
    rest = labels[1:]
    if head.pack_unit is not None or _bare_unit(head.unit) not in _CONTENT_UNITS:
        return None
    if _positive_integer(str(head.amount), minimum=1) is None:
        return None
    if any(not _is_multiplier(label.unit) or label.pack_unit is not None for label in rest):
        return None
    ranks = [_CONTAINER_RANK.get(_bare_unit(label.unit)) for label in rest]
    if any(rank is None for rank in ranks):
        return None
    if any(
        previous >= current
        for previous, current in zip(ranks, ranks[1:], strict=False)
    ):
        # 相邻两层容器大小相同或倒序时读不出上下层，保持待确认。
        return None
    return [head, *rest]


def _folded_chain_label(text: str, segments: list[str]) -> _ParsedLabel | None:
    labels: list[_ParsedLabel] = []
    for segment in segments:
        match = _QUANTITY_LABEL.fullmatch(segment.strip())
        if match is None:
            return None
        labels.append(
            _ParsedLabel(segment.strip(), Fraction(match[1]), match[2], 1, match[3])
        )
    physical = [index for index, label in enumerate(labels) if not _is_multiplier(label.unit)]
    if len(physical) == 1 and _physical_unit(labels[physical[0]].unit):
        if (ordered := _ordered_by_slash_chain(labels)) is not None:
            # 斜杠已写明相邻层关系时，购买箱数写在前面或中间也不改变包装组成。
            return _layered_label(text, ordered)
        base = labels[physical[0]]
        layers = [label for index, label in enumerate(labels) if index != physical[0]]
    elif len(physical) == 2:
        # 「24粒/盒 0.25g/粒」：一处写每粒剂量、另一处写盒内粒数，按内容层衔接。
        first, second = (labels[index] for index in physical)
        for amount_label, count_label in ((first, second), (second, first)):
            count = _positive_integer(str(count_label.amount), minimum=1)
            if (
                len(labels) == 2
                and _physical_unit(amount_label.unit)
                and amount_label.pack_unit is not None
                and count_label.pack_unit is not None
                and count is not None
                and _same_pack_unit(amount_label.pack_unit, count_label.unit)
            ):
                return _ParsedLabel(
                    text, amount_label.amount, amount_label.unit, count,
                    count_label.unit, count_label.pack_unit, 1,
                    (
                        (count_label.unit, count),
                        (count_label.pack_unit, 1),
                    ),
                )
        measured = [
            label for label in (first, second)
            if _unit(label.unit)[0] in {"mass", "volume", "length"}
        ]
        counted = [
            label for label in (first, second) if _bare_unit(label.unit) in _CONTENT_UNITS
        ]
        if len(measured) != 1 or len(counted) != 1:
            return None
        if (
            _unit(measured[0].unit)[0] == "mass"
            and measured[0].pack_unit is None
            and counted[0].pack_unit is not None
            and _bare_unit(counted[0].unit) in {"张", "抽"}
            and len(labels) > 2
        ):
            paper_layers = [
                label for label in labels
                if label is not measured[0] and label is not counted[0]
            ]
            if (paper := _layered_label(text, [counted[0], *paper_layers])) is not None:
                # 「70g 500张/包 5包/箱」的克重是纸张规格，不参与整箱张数换算。
                return paper
        # 「0.35g×12片×2板/盒×5盒/中包」：剂量与内容件数各占一段，后面继续按层连乘。
        base = measured[0]
        layers = [counted[0]] + [
            label for label in labels if label is not base and label is not counted[0]
        ]
    elif not physical:
        # 每层都写斜杠时按斜杠关系还原上下层；否则按容器大小由内到外。
        ordered = _ordered_by_slash_chain(labels)
        if ordered is None:
            ordered = _content_then_slash_chain(labels)
        if ordered is None:
            ordered = _content_then_rank_chain(labels)
        if ordered is None:
            # 「6提/箱×12卷/提」全部按件计数时，最小容器就是单件量，其余按容器大小由内到外。
            ranks = [_CONTAINER_RANK.get(_bare_unit(label.unit)) for label in labels]
            if any(rank is None for rank in ranks) or len(set(ranks)) != len(ranks):
                return None
            ordered = [label for _, label in sorted(zip(ranks, labels, strict=True))]
        return _layered_label(text, ordered)
    else:
        return None
    return _layered_label(text, [base, *layers])


def _layered_label(text: str, ordered: list[_ParsedLabel]) -> _ParsedLabel | None:
    """按由内到外的层叠标注生成一份规格：最内层是单件量，其余各层写件数。"""
    base, layers = ordered[0], ordered[1:]
    if not layers or any(
        not _is_multiplier(label.unit)
        and not (index == 0 and _bare_unit(label.unit) in _CONTENT_UNITS)
        for index, label in enumerate(layers)
    ):
        return None
    outermost = layers[-1].pack_unit or layers[-1].unit
    if layers[-1].pack_unit is not None and outermost not in _OUTERMOST_UNITS:
        # 「500g/袋，2袋/盒」把盒写成分母时无法确定是否为一整箱，保持待确认。
        return None
    units = [_bare_unit(label.unit) for label in layers]
    if len(set(units)) != len(units) or _same_pack_unit(layers[0].unit, outermost):
        return None
    if base.pack_unit is not None and not _same_pack_unit(base.pack_unit, layers[0].unit):
        return None
    for previous, current in zip(layers, layers[1:], strict=False):
        if previous.pack_unit is not None:
            if not _same_pack_unit(previous.pack_unit, current.unit):
                return None
            # 「3包/袋」这类斜杠写法已写明这一层是下一层的件数，
            # 即使「包」「袋」同义也能按层连乘。
            continue
        if _same_pack_unit(previous.unit, current.unit):
            # 相邻两层是「包」「袋」这类同义量词时读不出各自件数。
            return None
    count = 1
    outer_count = 1
    factors: list[int] = []
    for index, layer in enumerate(layers):
        factor = _positive_integer(str(layer.amount), minimum=1)
        if factor is None:
            return None
        factors.append(factor)
        if index == len(layers) - 1 and layer.pack_unit is None:
            # 末尾直接写整箱数（如「×4箱」）时，一份规格含该箱数。
            outer_count = factor
        else:
            count *= factor
    last = layers[-1]
    running = factors[-1] if last.pack_unit is None else factors[-1] * outer_count
    layer_counts = [(last.unit, running)]
    for layer, factor in zip(reversed(layers[:-1]), reversed(factors[:-1]), strict=True):
        running *= factor
        layer_counts.append((layer.unit, running))
    layer_counts.reverse()
    return _ParsedLabel(
        text, base.amount, base.unit, count, layers[0].unit, outermost, outer_count,
        tuple(layer_counts),
    )


def _parse_joined_labels(text: str, normalized: str) -> _ParsedLabel | None:
    """「500ml；12瓶/箱」「500g×2袋，共1kg」这类把多重标注写在同一字段里。"""
    parts = [part for part in _JOINED_SEPARATOR.split(normalized) if part.strip()]
    if len(parts) != 2:
        return None
    if any(_is_whole_box_text(part) for part in parts):
        other = parts[0] if _is_whole_box_text(parts[1]) else parts[1]
        label = _parse_label(other.strip())
        if label is not None and _physical_unit(label.unit):
            # 「500ml×24瓶；整箱装」另一段只说明按整箱出售，箱内件数仍按标注读取。
            wrapped = _mark_whole_box(label)
            return _ParsedLabel(text, *wrapped[1:])
        return None
    first = _parse_label(_TOTAL_PREFIX.sub("", parts[0]))
    second = _parse_label(_TOTAL_PREFIX.sub("", parts[1]))
    if first is None or second is None:
        return None
    merged = _merge_pack_count_labels([first, second])
    if len(merged) == 1:
        return _ParsedLabel(text, *merged[0][1:])
    if _canonical_total(first) == _canonical_total(second):
        # 两侧写的是同一总量（如「500g×2袋，共1kg」），取标注更详细的一侧。
        detailed = first if first.count > 1 or first.outer_unit is not None else second
        return _ParsedLabel(text, *detailed[1:])
    return None


def is_count_unit(value: str | None) -> bool:
    """按件计数的量词（张、件、台…）；这类采购单位不需要再从规格里换算单件数量。"""
    if value is None:
        return False
    return unicodedata.normalize("NFKC", value).strip().casefold() in _COUNT_UNITS


def _physical_unit(value: str | None) -> bool:
    """规格字段只有带计量单位时才当作包装量，避免把「12GB」当成单件数量。"""
    if value is None:
        return False
    unit = unicodedata.normalize("NFKC", value).strip().casefold()
    return unit in _UNITS or unit in _COUNT_UNITS


_APPROX_WORDS = (
    "一件装", "大约", "大概", "每件", "每个", "每包", "每盒", "每箱", "每桶",
    "每袋", "每瓶", "单个", "单件", "左右", "上下", "以内", "以上", "约", "起", "每",
)
_QUANTITY_LIKE = re.compile(
    rf"{_NUMBER}(?:\s*[-–—~～至到]\s*{_NUMBER})?\s*({_UNIT})"
    rf"(?:\s*[/／×xX*＊]\s*{_NUMBER}\s*(?:{_UNIT})?)*"
)
# 「30cm×40cm」「220mm×118mm×40mm」每段都带同一长度单位的乘积只是商品尺寸。
_DIMENSION_PART = re.compile(
    rf"{_NUMBER}\s*(?P<unit>毫米|厘米|公分|mm|cm|m)(?![a-zA-Z])"
)


def _pure_dimension(text: str) -> bool:
    """整体只写长宽高时只是尺寸，不能当作包装件数；混写不同单位仍按未标注处理。"""
    stripped = re.sub(
        r"^(?:尺寸|规格|长度|线长)\s*[:：]\s*", "", text.strip()
    )
    parts = [part.strip() for part in re.split(r"\s*[×xX*＊]\s*", stripped)]
    if len(parts) < 2:
        return False
    units = set()
    for part in parts:
        match = _DIMENSION_PART.fullmatch(part)
        if match is None:
            return False
        units.add(match["unit"].casefold())
    return len(units) == 1


def _approximate_unit(value: str) -> bool:
    """「500张左右」「300抽上下」里的量词带约数修饰，不能当作准确单件数量。"""
    unit = unicodedata.normalize("NFKC", value).strip()
    return any(word in unit for word in _APPROX_WORDS)


# 「约1.2kg」「500g左右」「约242mm」整格只写了一个带约数的计量值。
_APPROXIMATE_MEASURE = re.compile(rf"^\s*{_NUMBER}\s*(?P<unit>{_UNIT})\s*$")
_APPROX_STRIP = re.compile(r"大约|大概|左右|上下|以内|以上|约")


def _approximate_measure_only(text: str) -> bool:
    """约数只修饰重量或尺寸时是商品规格说明，读不出的是件数而非这份规格的件数。"""
    stripped = _APPROX_STRIP.sub("", unicodedata.normalize("NFKC", text)).strip()
    match = _APPROXIMATE_MEASURE.fullmatch(stripped)
    return match is not None and match["unit"].strip().casefold() in _UNITS


def _added_quantity_structure(text: str) -> bool:
    """相加的多段都写了数量时，读不出求和规则也不能回退成一份一件。"""
    normalized = _AMOUNT_DESCRIPTOR.sub(
        r"\1", unicodedata.normalize("NFKC", text)
    )
    parts = re.split(r"\s*[+＋]\s*", normalized)
    if len(parts) < 2:
        return False
    quantity_parts = 0
    for part in parts:
        amounts = re.finditer(rf"{_NUMBER}\s*(?P<unit>{_UNIT})", part)
        if any(_physical_unit(match["unit"]) for match in amounts):
            quantity_parts += 1
    return quantity_parts >= 2


def _quantity_like(label: str) -> bool:
    """额外规格字段整段就是在描述数量时，读不出包装量不能按一份一件猜测。"""
    text = unicodedata.normalize("NFKC", label).strip()
    text = re.sub(r"^(?:净含量|含量|规格|重量|包装|容量|数量)\s*[:：]\s*", "", text)
    # 「500g×2袋（赠品）」「500g×2袋+赠品200g」里的说明或赠品不改变已标出的数量结构。
    if (tail := _DESCRIPTIVE_TAIL.search(text)) is not None:
        description = tail[1].strip().removesuffix("装")
        if not _physical_unit(description):
            text = text[: tail.start()].strip()
    text = re.sub(r"\s*[+＋].*$", "", text)
    changed = True
    # 「约500张装」末尾的「装」只是包装说明，去掉后再判断整段是否在写数量。
    trim_words = (*_APPROX_WORDS, "装")
    while changed:
        changed = False
        for word in trim_words:
            if text.startswith(word):
                text = text[len(word):].strip()
                changed = True
                break
        for word in trim_words:
            if text.endswith(word):
                text = text[: -len(word)].strip()
                changed = True
                break
    if _pure_dimension(text):
        return False
    match = _QUANTITY_LIKE.fullmatch(text)
    return match is not None and _physical_unit(match[1])


def _pack_count(label: _ParsedLabel) -> bool:
    """整数量词才是包装件数，例如「3包」「20瓶/箱」；「1件」也按一件处理。"""
    return (
        label.count == 1
        and label.amount.denominator == 1
        and label.amount >= 1
        and _is_multiplier(label.unit)
    )


def _carton_count_label(label: _ParsedLabel) -> _ParsedLabel | None:
    """「装箱：12盒」只写箱内件数时按「12盒/箱」读取，避免一整箱被当成一盒。"""
    if label.outer_unit is not None or label.pack_unit is not None:
        return None
    if not _pack_count(label) or label.unit in _WHOLE_CARTON_UNIT_COUNTS:
        # 「装箱：2箱」「装箱：1件」写的是购买箱数，不是箱内件数。
        return None
    return _parse_label(f"{label.text}/箱")


_WHOLE_BOX_TEXT = {"整箱", "整箱装", "箱装"}


# 「500ml×6瓶 每瓶500ml」末尾用「每瓶」复核每件内容量，与前面标注一致时照常读取。
_EACH_CONTAINER_TAIL = re.compile(
    rf"\s*(?:每|单)\s*(?P<unit>{_UNIT})\s*(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT})\s*$"
)
# 「每瓶500ml 12瓶/箱」把每件容量写在件数前面。
_EACH_CONTAINER_LEAD = re.compile(
    rf"^(?:每|单)\s*(?P<unit>{_UNIT})\s*(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT})\s+"
    rf"(?P<rest>.+)$"
)
# 「每箱12瓶 每瓶500ml」先写箱内件数、再补每件容量。
_EACH_COUNT_THEN_CONTENT = re.compile(
    rf"^每\s*(?P<outer>{_UNIT})\s*(?P<count>{_NUMBER})\s*(?P<inner>{_UNIT})"
    rf"(?:\s+[，,;；]?\s*|\s*[，,;；]\s*)每\s*"
    rf"(?P<same>{_UNIT})\s*(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT})\s*$"
)
# 「500g/袋 整箱装」把整箱说明写在同一条标注末尾。
_WHOLE_BOX_SUFFIX = re.compile(r"整箱(?:装)?\s*[)）]?\s*$")


def _each_container_label(
    text: str, base: _ParsedLabel | None, each: re.Match[str]
) -> _ParsedLabel | None:
    """「12瓶/箱 每瓶500ml」按箱内件数乘每件容量读取，件数量词须与每件量词一致。"""
    if base is None or base.count != 1 or base.outer_unit is not None:
        return None
    if base.pack_unit is None or not _is_multiplier(base.pack_unit):
        return None
    if not _same_pack_unit(base.unit, each["unit"]):
        return None
    if _is_multiplier(each["measure"]) or not _physical_unit(each["measure"]):
        return None
    count = _positive_integer(str(base.amount), minimum=1)
    if count is None:
        return None
    return _ParsedLabel(
        text, Fraction(each["amount"]), each["measure"], count,
        base.unit, base.pack_unit, 1,
        ((base.unit, count), (base.pack_unit, 1)),
    )


# 「共5斤 500g/袋」先写总量、再写每件规格，可折算出件数。
_TOTAL_LEAD_AMOUNT = re.compile(
    rf"^(?:共|总|合计|总共)\s*(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"(?:\s+[，,;；]?\s*|\s*[，,;；]\s*)(?P<spec>.+)$"
)
# 「500g*5袋 2.5kg/箱」后一段用整箱总量复核袋数与单袋容量。
_BOX_CHECK_TAIL = re.compile(
    rf"^(?P<base>.+?)\s+(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s*[/／]\s*(?P<box>{_UNIT})$"
)
# 「一箱24瓶 12瓶/排」先写整箱件数，再写箱内分排件数；能整除时整箱数才是成交件数。
_BOX_RANK_TOTAL = re.compile(
    rf"^(?:整箱|一箱|1\s*箱)\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})\s+"
    rf"(?P<inner>{_NUMBER})\s*(?P=unit)\s*[/／]\s*(?:排|层|组|列)$"
)
# 「整箱24瓶」与「24瓶/箱」同义，统一按每箱件数读取，才能继续识别后面的总箱数。
_BOXED_QUANTITY = re.compile(
    rf"^(?:整箱|一箱)\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})$"
)
# 「整箱24瓶 共2箱 12瓶/排」再补一句箱内分排；分排件数整除每箱件数时只保留整箱与总箱数。
# 「整箱24瓶 共2箱 4排/箱」把每箱分排数写在斜杠前，同样只是箱内摆放说明；
# 末尾还可再写容量（如「… 500ml」），容量不参与成交件数换算。
_RANK_UNITS = r"排|层|组|列"
_BOXED_TOTAL_WITH_RANK = re.compile(
    rf"^(?:整箱|一箱)\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s*[，,；;]?\s*共?\s*(?P<total>{_NUMBER})\s*箱\s+"
    rf"(?:(?P<inner>{_NUMBER})\s*(?P=unit)\s*[/／]\s*(?P<rank>{_RANK_UNITS})"
    rf"|(?P<ranks>{_NUMBER})\s*(?P<rank2>{_RANK_UNITS})\s*[/／]\s*箱)"
    rf"(?:\s+(?P<amount>{_NUMBER})\s*(?P<measure>{_UNIT}))?$"
)
# 以「整箱24瓶」开头的字段写的是每箱件数，后面再写总箱数不构成矛盾。
_BOXED_STATEMENT = re.compile(rf"^(?:整箱|一箱)\s*{_NUMBER}")
# 总箱数写在分排说明后面（「整箱24瓶 4排/箱 2箱」）或整箱写法前面时，
# 先统一挪回整箱件数之后，分排与容量说明再按固定顺序读取。
_BOXED_HEAD = re.compile(rf"(?:整箱|一箱)\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})")
_BOX_TOTAL_PHRASE = re.compile(
    rf"(?:共|总|合计|总共)?\s*(?P<total>{_NUMBER})\s*箱装?"
)
_BOXED_RANK_INNER = re.compile(
    rf"(?P<inner>{_NUMBER})\s*(?P<unit>{_UNIT})\s*[/／]\s*(?:排|层|组|列)"
)
_BOXED_RANK_PER_BOX = re.compile(
    rf"(?P<ranks>{_NUMBER})\s*(?:排|层|组|列)\s*(?:装|[/／]\s*箱)?"
)
# 「4排×6瓶/箱」「6瓶×4排/箱」把每箱分排数与每排件数写成一个组合，
# 只有乘起来正好等于每箱件数时才只是箱内摆放说明。
_BOXED_RANK_PAIR = re.compile(
    rf"(?P<ranks>{_NUMBER})\s*(?:排|层|组|列)\s*[×xX*＊]\s*"
    rf"(?P<inner>{_NUMBER})\s*(?P<unit>{_UNIT})\s*(?:[/／]\s*箱)?"
)
_BOXED_RANK_PAIR_REVERSED = re.compile(
    rf"(?P<inner>{_NUMBER})\s*(?P<unit>{_UNIT})\s*[×xX*＊]\s*"
    rf"(?P<ranks>{_NUMBER})\s*(?:排|层|组|列)\s*(?:[/／]\s*箱)?"
)
# 「满2箱减20元」「买2箱减20元」「2箱立减20元」只是整箱购买的价格促销，
# 不改变一份规格的件数；促销门槛与总箱数是两件事，不能当成第二个箱数。
_BOXED_PRICE_PROMO = re.compile(
    rf"(?:[，,；;、]\s*)?"
    rf"(?:(?:满|买|拍)\s*{_NUMBER}\s*箱\s*(?:减|立减|优惠|享)"
    rf"|(?<![共总]){_NUMBER}\s*箱\s*立减|立减|优惠券?减|直降)\s*{_NUMBER}\s*元"
    rf"|(?:[，,；;、]\s*)?满减$"
)
# 去掉分排说明后只剩乘号、加号等分隔符时，不构成新的说明。
_BOXED_SEPARATORS = re.compile(r"[×xX*＊+＋\s，,、；;.·]+")
# 整箱说明旁另标的「净重12kg」「总重8kg」说的是整份规格的重量，
# 不能按单件容量乘以件数；写成「净重500g/瓶」「净重500g×2袋」才是单件量。
_BOXED_WEIGHT_CONTEXT = re.compile(
    rf"(?:(?:整箱|一箱)\s*{_NUMBER}|{_NUMBER}\s*{_UNIT}\s*[/／]\s*箱)"
)
_BOXED_WEIGHT_TOTAL = re.compile(
    rf"(?:毛重|净重|重量|总重)\s*[:：]?\s*{_NUMBER}\s*{_UNIT}"
    rf"(?!\s*[/／×xX*＊]|\s*(?:每|单))"
)
_BOXED_PHYSICAL_AMOUNT = re.compile(
    rf"{_NUMBER}\s*(?:平方厘米|平方米|毫升|千克|厘米|毫米|kg|mg|ml|mL|cm|mm|g|L|l|升|克|斤|两|米|㎡|m2)"
)
_BOXED_REST_PUNCT = re.compile(r"[，,、；;：:（）()【】\[\]]+")
# 「整箱24瓶 共2箱」先写每箱件数、再写购买箱数，改成「24瓶/箱 共2箱」读取；
# 末尾仍可写容量等说明，例如「整箱24瓶 共2箱 500ml」。
_BOXED_WITH_TOTAL = re.compile(
    rf"^(?:整箱|一箱)\s*(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})"
    rf"\s*[，,；;]?\s*共?\s*(?P<total>{_NUMBER})\s*箱"
    rf"(?P<tail>(?:\s*\S+)*)$"
)


def _total_lead_label(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """「共5斤 500g/袋」按总量除以每件容量折算出件数。"""
    spec_label = _parse_label(match["spec"].strip())
    if spec_label is None:
        return None
    if spec_label.pack_unit is None and spec_label.outer_unit is None:
        # 「共500g 20小包」先写总量、再写件数时，按总量平摊到每件。
        pieces = spec_label.total
        if (
            _bare_unit(spec_label.unit) in _COUNT_UNITS
            and spec_label.count == 1
            and pieces.denominator == 1
            and pieces >= 2
            and _unit(match["unit"])[0] in {"mass", "volume", "length", "area"}
        ):
            return _ParsedLabel(
                text, Fraction(match["amount"]) / pieces, match["unit"],
                int(pieces), spec_label.unit,
            )
        return None
    if spec_label.outer_unit is not None:
        return None
    spec = match["spec"].strip()
    if spec.startswith("每") and (
        match["unit"] in _MULTIPLIER_UNITS
        or _same_pack_unit(spec_label.pack_unit, match["unit"])
    ):
        # 前置总件数与后置写法等价，复用同一外层件数及同层总量一致性校验。
        counted = _parse_label(f"{spec} 共{match['amount']}{match['unit']}")
        if counted is not None:
            return _ParsedLabel(text, *counted[1:])
    kind, scale = _unit(match["unit"])
    spec_kind, spec_scale = _unit(spec_label.unit)
    if kind != spec_kind:
        return None
    total = Fraction(match["amount"]) * scale
    per_pack = spec_label.total * spec_scale
    if per_pack <= 0 or total % per_pack != 0:
        return None
    ratio = total / per_pack
    if ratio.denominator != 1 or ratio < 1:
        return None
    count = spec_label.count * int(ratio)
    return _ParsedLabel(
        text, spec_label.amount, spec_label.unit, count, spec_label.pack_unit,
    )


def _box_check_label(text: str, match: re.Match[str]) -> _ParsedLabel | None:
    """「500g*5袋 2.5kg/箱」整箱总量与袋数换算一致时按整箱读取。"""
    if _bare_unit(match["box"]) not in _CARTON_UNITS:
        return None
    base = _parse_label(match["base"].strip())
    if base is None or base.pack_unit is None or base.outer_unit is not None:
        return None
    kind, scale = _unit(match["unit"])
    base_kind, base_scale = _unit(base.unit)
    if kind != base_kind:
        return None
    if Fraction(match["amount"]) * scale != base.total * base_scale:
        return None
    return _ParsedLabel(
        text, base.amount, base.unit, base.count, base.pack_unit, match["box"], 1,
    )


def _is_whole_box_text(text: str) -> bool:
    """「整箱」「整箱装」这类字段值只说明这份规格按整箱出售。"""
    return unicodedata.normalize("NFKC", text).strip() in _WHOLE_BOX_TEXT


def _is_whole_box_key(base: str) -> bool:
    """字段名本身在说整箱（如「整箱数量」「每箱」「装箱数」）时，一份规格就是一整箱。"""
    return any(word in base for word in ("整箱", "每箱", "装箱"))


def _whole_box_without_layers(sku: SKU, labels: list[_ParsedLabel]) -> bool:
    """页面只写「整箱装」、没写任何包装层时，箱内件数仍然未知。"""
    if any(label.outer_unit is not None or label.count > 1 for label in labels):
        # 「500g/袋 整箱装」只写出一份装一袋、按整箱出售，箱内袋数仍然未知。
        single_wrap = (
            len(labels) == 1
            and labels[0].count == 1
            and labels[0].outer_unit is not None
            and labels[0].outer_count == 1
            and _bare_unit(labels[0].outer_unit) in _CARTON_UNITS
            and _bare_unit(labels[0].pack_unit or "") not in _CARTON_UNITS
        )
        if not single_wrap:
            return False
    if any(
        label.pack_unit is not None
        and _bare_unit(label.pack_unit) in _CARTON_UNITS
        for label in labels
    ):
        # 「12瓶/箱」这类斜杠写法已经说明整箱件数。
        return False
    return any(
        isinstance(raw, str)
        and (
            _is_whole_box_text(raw)
            or _WHOLE_BOX_SUFFIX.search(unicodedata.normalize("NFKC", raw))
        )
        for raw in sku.attributes.values()
    )


def _mark_whole_box(label: _ParsedLabel) -> _ParsedLabel:
    """已说明整箱时，含多件内层包装的一份规格就是一整箱。"""
    if label.outer_unit is not None or label.count <= 1:
        return label
    if label.pack_unit is None:
        # 「净含量：250ml×24」「包装：整箱」只写件数、容器量词未知时按「件」计数，
        # 与同一格写「250ml×24 整箱」一致，按箱采购时不能读不出件数。
        return _wrap_whole(label.text, label, "箱")
    if label.pack_unit in _CARTON_UNITS:
        # 「装箱：2箱」写的是购买箱数，不是箱内件数，保持按箱计数。
        return label
    wrapped = label._replace(outer_unit="箱", outer_count=1)
    return wrapped._replace(layers=_layer_totals(wrapped))


def _wrap_whole(text: str, label: _ParsedLabel, unit: str) -> _ParsedLabel:
    """把「整箱」「盒装」这类整份容器说明套在已解析的标注外。"""
    if label.pack_unit is not None:
        pack_unit, count, outer_unit = label.pack_unit, label.count, unit
    elif label.count > 1:
        # 「24×500ml」只写件数、容器量词未知时按「件」计数，
        # 不能把件数当成外层容器数。
        pack_unit, count, outer_unit = "件", label.count, unit
    else:
        pack_unit, count, outer_unit = unit, label.count, None
    wrapped = _ParsedLabel(
        text, label.amount, label.unit, count, pack_unit, outer_unit,
    )
    return wrapped._replace(layers=_layer_totals(wrapped))


def _layer_totals(label: _ParsedLabel) -> tuple[tuple[str, int], ...]:
    """组合标注里每层在一份规格中的件数，从内到外；读不出层数时返回空。"""
    if label.layers:
        return label.layers
    if label.pack_unit is None or label.outer_unit is None:
        return ()
    return (
        (label.pack_unit, label.count * label.outer_count),
        (label.outer_unit, label.outer_count),
    )


def _complete_layer_totals(label: _ParsedLabel) -> tuple[tuple[str, int], ...]:
    """总量复核需要完整的内外层；部分旧解析路径只保存了其中一段。"""
    layers = list(_layer_totals(label))
    if label.pack_unit is not None and not any(
        _same_pack_unit(unit, label.pack_unit) for unit, _ in layers
    ):
        layers.insert(0, (label.pack_unit, label.count * label.outer_count))
    if label.outer_unit is not None and not any(
        _same_pack_unit(unit, label.outer_unit) for unit, _ in layers
    ):
        layers.append((label.outer_unit, label.outer_count))
    return tuple(layers)


def _attach_pack_count(
    base: _ParsedLabel, extra: _ParsedLabel
) -> _ParsedLabel | None:
    """把一个件数字段并到容量标注上：先并内层包装，再并外层整箱。"""
    if (
        _unit(base.unit)[0] == "area"
        and base.outer_unit is None
        and extra.pack_unit is None
        and extra.outer_unit is None
        and _bare_unit(extra.unit) in _COUNT_UNITS
        and _bare_unit(extra.unit) not in _CARTON_UNITS
    ):
        # 「包装：1.44㎡/箱」与「规格：4片」拆成两个字段时，片数按同一箱读取。
        return _combine_pack_count(base, extra)
    if base.outer_unit is not None:
        if (
            extra.outer_unit is None
            and _same_kind(base.outer_unit, extra.unit)
        ):
            if base.outer_count == int(extra.amount):
                # 重复写同一外层件数（如「500g 2袋 12盒」与「12盒」）时按已标注读取。
                return base
            if base.outer_count == 1:
                # 「12瓶/箱」已标注箱内件数，再标「2箱」时说明一份规格含两箱。
                if extra.outer_count > 1:
                    # 「6盒/箱×2」读不出箱数与盒数的对应关系，保持待确认。
                    return None
                layers = [
                    (unit, count * int(extra.amount))
                    for unit, count in _layer_totals(base)
                ]
                if extra.pack_unit is not None:
                    # 「12瓶/盒」与「6盒/箱」拆成两个字段时，箱数写在最外层。
                    layers.append((extra.pack_unit, extra.outer_count))
                return _ParsedLabel(
                    f"{base.text}×{extra.text}", base.amount, base.unit,
                    base.count, base.pack_unit, base.outer_unit,
                    base.outer_count * int(extra.amount), tuple(layers),
                )
        return None
    if base.pack_unit is None:
        return _combine_pack_count(base, extra)
    if _same_pack_unit(base.pack_unit, extra.unit):
        if base.count > 1:
            if extra.amount == 1 and extra.text.endswith("装"):
                # 「500g×2袋」与「包装：袋装」同时出现时，后者只是重复说明容器。
                return base
            if (
                extra.amount == base.count
                and extra.pack_unit in _CARTON_UNITS
                and base.outer_unit is None
            ):
                # 「500ml×6瓶」与「整箱装6瓶」箱内件数一致时按一整箱读取。
                return _ParsedLabel(
                    f"{base.text}×{extra.text}", base.amount, base.unit,
                    base.count, base.pack_unit, extra.pack_unit, 1,
                    ((base.pack_unit, base.count), (extra.pack_unit, 1)),
                )
            # 「500张×3包」已标件数，再写「20包」时读不出是替换还是叠加。
            return None
        return _combine_pack_count(base, extra)
    base_rank = _CONTAINER_RANK.get(_bare_unit(base.pack_unit))
    extra_rank = _CONTAINER_RANK.get(_bare_unit(extra.unit))
    if (
        extra.pack_unit is not None
        and extra.pack_unit in _CARTON_UNITS
        and extra_rank is not None
        and (
            (base_rank is not None and base_rank < extra_rank)
            # 「0.25g×24粒」与「装箱：10盒」的内层是内容件数，盒可以套在外层。
            or (base_rank is None and _bare_unit(base.pack_unit) in _CONTENT_UNITS)
        )
    ):
        # 「500g×2袋」与「12盒/箱」分两个字段时，盒在袋外、箱在盒外。
        count = base.count * int(extra.amount)
        return _ParsedLabel(
            f"{base.text}×{extra.text}", base.amount, base.unit, count,
            base.pack_unit, extra.pack_unit, extra.outer_count,
            (
                (base.pack_unit, count * extra.outer_count),
                (extra.unit, int(extra.amount) * extra.outer_count),
                (extra.pack_unit, extra.outer_count),
            ),
        )
    if extra.outer_unit is not None or extra.unit not in _CARTON_UNITS:
        # 与内层包装不同类的量词只有整箱能套在外层，其余读不出上下层关系。
        return None
    outer_count = int(extra.amount)
    return _ParsedLabel(
        f"{base.text}×{extra.text}", base.amount, base.unit,
        base.count, base.pack_unit, extra.unit, outer_count,
        (
            (base.pack_unit, base.count * outer_count),
            (extra.unit, outer_count),
        ),
    )


def _combine_pack_count(
    base: _ParsedLabel, extra: _ParsedLabel
) -> _ParsedLabel | None:
    if (
        _unit(base.unit)[0] == "area"
        and base.outer_unit is None
        and extra.pack_unit is None
        and extra.outer_unit is None
        and extra.count == 1
        and extra.amount.denominator == 1
        and extra.amount >= 1
        and _bare_unit(extra.unit) in _COUNT_UNITS
        and (base.pack_unit is None or base.pack_unit in _CARTON_UNITS)
    ):
        # 「净含量：1.44㎡」「规格：4片」分两个字段时，面积按片数平摊到每片；
        # 「包装：1.44㎡/箱」已写整箱时，片数按同一箱读取。
        pieces = int(extra.amount)
        return _ParsedLabel(
            f"{base.text}×{extra.text}", base.amount / pieces, base.unit,
            pieces, extra.unit, base.pack_unit, base.outer_count,
        )
    if (
        base.pack_unit is None
        and base.count == 1
        and base.amount.denominator == 1
        and base.amount >= 1
        and _bare_unit(base.unit) in _COUNT_UNITS
        and _unit(extra.unit)[0] == "area"
        and (box := extra.outer_unit or (
            extra.pack_unit if extra.pack_unit in _CARTON_UNITS else None
        )) is not None
    ):
        # 「规格：4片」与「包装：1.44㎡/箱」分两个字段时，箱内片数与每箱面积一起说明一份规格。
        pieces = int(base.amount)
        return _ParsedLabel(
            f"{base.text}×{extra.text}", extra.amount / pieces, extra.unit,
            pieces, base.unit, box, extra.outer_count,
        )
    if base.pack_unit is not None and not _same_pack_unit(base.pack_unit, extra.unit):
        return None
    if _unit(base.unit)[0] == _unit(extra.unit)[0]:
        # 「500张」与「500张/包」是同一量词的重复或冲突标注，不能相乘。
        return None
    count = int(extra.amount) * extra.count * extra.outer_count
    text = f"{base.text}×{extra.text}"
    if extra.outer_unit is not None:
        # 「10袋/盒×4盒/箱」把中间层与整箱写在同一字段里，逐层件数都要保留。
        layers = extra.layers or (
            (extra.unit, count),
            (extra.pack_unit, extra.count * extra.outer_count),
            (extra.outer_unit, extra.outer_count),
        )
        return _ParsedLabel(
            text, base.amount, base.unit, count, extra.unit, extra.outer_unit,
            extra.outer_count, tuple(layers),
        )
    if extra.pack_unit is not None:
        outer_count = extra.count
        inner_count = int(extra.amount)
        layers = extra.layers or (
            (extra.unit, inner_count * outer_count), (extra.pack_unit, outer_count),
        )
        # 「6瓶/箱×2箱」的「2箱」是一份规格含两箱，保留在整箱数里而不是丢掉。
        return _ParsedLabel(
            text, base.amount, base.unit, inner_count, extra.unit, extra.pack_unit,
            outer_count, tuple(layers),
        )
    return _ParsedLabel(text, base.amount, base.unit, count, extra.unit)


# 写在包装层上的内容量词（「100只/卷」「500张/包」「10卷/提」），这类标注给出的是每层内容量。
_CONTENT_UNITS = {
    "只", "张", "片", "粒", "枚", "块", "丸", "抽", "根", "支", "条", "颗", "双", "对",
    "卷",
}


def _base_rank(label: _ParsedLabel) -> tuple[int, int, int, Fraction]:
    """选择基准标注：物理计量优先，其次是内容件数，最后才是纯包装层数。"""
    kind, _ = _unit(label.unit)
    if kind in {"mass", "volume", "length", "area"}:
        group = 0
    elif _bare_unit(label.unit) in _CONTENT_UNITS:
        group = 1
    else:
        group = 2
    # 同类标注里优先取已标明包装层的一侧（「100只/卷」先于「5卷」）。
    return (
        group,
        group == 1 and label.pack_unit is None,
        _CONTAINER_RANK.get(_bare_unit(label.unit), 6),
        label.amount,
    )


def _has_pack_structure(label: _ParsedLabel) -> bool:
    """是否带有不能被同总量标注覆盖的包装层或件数层信息。"""
    return (
        bool(label.layers)
        or label.count > 1
        or label.pack_unit is not None
        or label.outer_unit is not None
    )


def _drop_shadowed_labels(labels: list[_ParsedLabel]) -> list[_ParsedLabel]:
    """同一包装量用不同字段重复标注（如「净含量：750ml」与「规格：750ml/瓶」）时只留详细的一处。"""
    detailed = {
        _canonical_total(label)
        for label in labels
        if _has_pack_structure(label)
    }
    per_unit = {
        (label.amount * _unit(label.unit)[1], _unit(label.unit)[0])
        for label in labels
        if _has_pack_structure(label)
    }
    return [
        label
        for label in labels
        if _has_pack_structure(label)
        or (
            _canonical_total(label) not in detailed
            and _canonical_total(label) not in per_unit
        )
    ]


def _inner_label(labels: list[_ParsedLabel]) -> _ParsedLabel | None:
    """选出一份规格最内层的单件量：优先物理计量，其次是能套住其他层的内容量。"""
    candidates = sorted(labels, key=_base_rank)
    physical = [label for label in candidates if _base_rank(label)[0] == 0]
    if len(physical) > 1:
        # 两个基准包装量本身冲突时不能借件数合并。
        return None
    if physical:
        return physical[0]
    for label in candidates:
        if label.pack_unit is not None and any(
            other is not label and _same_pack_unit(label.pack_unit, other.unit)
            for other in candidates
        ):
            if any(
                other is not label
                and other.pack_unit is not None
                and _same_pack_unit(other.pack_unit, label.unit)
                for other in candidates
            ):
                # 三层包装拆成多个字段时本处已被另一处套住，最内层才作为基准。
                continue
            # 「100只/卷」与「10卷/提」这类相邻两层衔接时，内层标注作为基准。
            return label
    for label in candidates:
        if label.pack_unit is not None and any(
            other is not label and _same_pack_unit(label.pack_unit, other.unit)
            for other in candidates
        ):
            # 没有可套住其他层的标注时按已排序的第一处衔接。
            return label
    return candidates[0] if _base_rank(candidates[0])[0] == 1 else None


def _merge_pack_count_labels(labels: list[_ParsedLabel]) -> list[_ParsedLabel]:
    """规格面板把容量与件数拆成多个字段时，按「容量×内层件数×整箱数」合并。"""
    if len(labels) < 2 or len(labels) > 4:
        return labels
    if len(labels) == 3:
        for total in labels:
            if (
                total.count != 1
                or total.pack_unit is not None
                or total.outer_unit is not None
                or _unit(total.unit)[0] not in {"mass", "volume", "length", "area"}
            ):
                continue
            remaining = [label for label in labels if label is not total]
            merged = _merge_pack_count_labels(remaining)
            if (
                len(merged) == 1
                and _canonical_total(merged[0]) == _canonical_total(total)
            ):
                # 单件量与件数合并后正好等于另一字段的总量，总量只是复核。
                return merged
    if len(labels) == 4:
        bases = [
            label for label in labels
            if label.count == 1
            and label.pack_unit is None
            and label.outer_unit is None
            and _unit(label.unit)[0] in {"mass", "volume", "length", "area"}
        ]
        if len(bases) == 1:
            base = bases[0]
            remaining = [label for label in labels if label is not base]
            slashed = [
                label for label in remaining
                if label.pack_unit is not None and label.outer_unit is None
            ]
            plain = [
                label for label in remaining
                if label.pack_unit is None and label.outer_unit is None and _pack_count(label)
            ]
            ordered: list[_ParsedLabel] | None = None
            if len(slashed) == len(remaining):
                ordered = _ordered_by_slash_chain(slashed)
            elif len(slashed) == 2 and len(plain) == 1:
                ordered = _ordered_by_slash_chain(slashed)
                if (
                    ordered is not None
                    and _same_pack_unit(ordered[-1].pack_unit, plain[0].unit)
                ):
                    ordered.append(plain[0])
            if ordered is not None:
                merged = _layered_label(
                    "×".join(label.text for label in labels), [base, *ordered],
                )
                if merged is not None:
                    return [merged]
    base = _inner_label(labels)
    if base is None:
        # 没有可换算的内容量时，多个包装件数字段读不出上下层关系。
        return labels
    extras = sorted((label for label in labels if label is not base), key=_base_rank)
    if sum(label.unit in _CARTON_UNITS for label in extras) > 1:
        # 两个字段都写的是箱子时读不出上下层关系，保持待确认。
        return labels
    merged = base
    for extra in extras:
        attached = _attach_pack_count(merged, extra)
        if attached is None:
            if _repeats_pack_count(merged, extra):
                continue
            return labels
        merged = attached
    return [merged]


def _repeats_pack_count(base: _ParsedLabel, extra: _ParsedLabel) -> bool:
    """「500g×2袋」与单独写的「2袋」是同一个包装件数时按已标注读取。"""
    if base.pack_unit is None or not _same_pack_unit(base.pack_unit, extra.unit):
        return False
    return base.count * base.outer_count == int(extra.amount)


def _canonical_total(label: _ParsedLabel) -> tuple[Fraction, str]:
    """同计量单位换算到同一刻度后比较，避免 500g 与 0.5kg 被当成冲突标注。"""
    kind, scale = _unit(label.unit)
    return label.total * scale, kind


_KEY_UNIT = re.compile(r"^(?P<base>[^()（）]+?)\s*[(（](?P<unit>[^()（）]+)[)）]\s*$")


def _split_label_key(key: str) -> tuple[str, str | None]:
    """「净含量(ml)：500」这类把单位写进字段名的规格，按 500ml 读取。"""
    match = _KEY_UNIT.fullmatch(key)
    if match is None:
        return key, None
    base, unit = match["base"].strip(), match["unit"].strip()
    if base not in _LABEL_KEYS and base not in _EXTRA_AMOUNT_KEYS:
        return key, None
    if not _physical_unit(unit):
        return key, None
    return base, unit


def _label_text(raw: str, key_unit: str | None) -> str:
    """字段名已带单位时，纯数字的字段值补上该单位再按包装量解析。"""
    text = raw.strip()
    if key_unit is not None and re.fullmatch(
        _NUMBER, unicodedata.normalize("NFKC", text)
    ):
        return f"{text}{key_unit}"
    return text


def _strip_boxed_price_promo(text: str) -> str:
    """去掉整箱价格促销，促销门槛不是购买箱数。"""
    if _BOXED_PRICE_PROMO.search(text) is None:
        return text
    stripped = re.sub(r"\s+", " ", _BOXED_PRICE_PROMO.sub(" ", text))
    return stripped.strip(" ，,；;、") or text


def _split_boxed_ranks(
    rest: str, unit: str, count: Fraction
) -> tuple[str, list[str], bool] | None:
    """从整箱说明里去掉箱内分排，返回剩余文本、保留的分排说明与是否读到分排。

    分排只是箱内摆放方式：单独出现时要能整除每箱件数，写成
    「4排×6瓶/箱」或「N瓶/排 N排/箱」的组合时乘积必须正好是每箱件数。
    对不上就返回 None，交给缺口说明，不能按连乘静默放大件数。
    """
    pairs: list[Fraction] = []
    inners: list[tuple[str, Fraction]] = []
    ranks: list[tuple[str, Fraction]] = []
    while (match := _BOXED_RANK_PAIR.search(rest)) is not None:
        if _bare_unit(match["unit"]) != unit:
            return None
        pairs.append(Fraction(match["ranks"]) * Fraction(match["inner"]))
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
    while (match := _BOXED_RANK_PAIR_REVERSED.search(rest)) is not None:
        if _bare_unit(match["unit"]) != unit:
            return None
        pairs.append(Fraction(match["ranks"]) * Fraction(match["inner"]))
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
    while (match := _BOXED_RANK_INNER.search(rest)) is not None:
        if _bare_unit(match["unit"]) != unit:
            return None
        inners.append((match.group(0).strip(), Fraction(match["inner"])))
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
    while (match := _BOXED_RANK_PER_BOX.search(rest)) is not None:
        ranks.append((match.group(0).strip(), Fraction(match["ranks"])))
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
    if len(pairs) > 1 or len(inners) > 1 or len(ranks) > 1:
        return None
    if pairs:
        if inners or ranks or pairs[0] != count:
            return None
        return rest, [], True
    if inners and ranks:
        if inners[0][1] * ranks[0][1] != count:
            return None
        return rest, [], True
    for _, value in inners + ranks:
        if not value or count % value != 0:
            return None
    statements = [statement for statement, _ in inners + ranks]
    return rest, statements, bool(statements)


def _drop_boxed_total_weight(text: str) -> str:
    """整箱说明旁另标的整份重量不是单件容量，去掉后仍按整箱件数换算。"""
    if _BOXED_WEIGHT_CONTEXT.search(text) is None:
        return text
    stripped = re.sub(r"\s+", " ", _BOXED_WEIGHT_TOTAL.sub(" ", text))
    stripped = stripped.strip(" ，,；;、")
    return stripped or text


def _strip_boxed_rank_decoration(text: str) -> str:
    """没有总箱数时，箱内分排只是摆放说明，不能乘进一份规格的件数。"""
    head = _BOXED_HEAD.search(text)
    if head is None or _BOX_TOTAL_PHRASE.search(text) is not None:
        return text
    unit, count = _bare_unit(head["unit"]), Fraction(head["count"])
    rest = _BOXED_REST_PUNCT.sub(
        " ", f"{text[:head.start()]} {text[head.end():]}"
    )
    split = _split_boxed_ranks(rest, unit, count)
    if split is None:
        return text
    rest, _, ranked = split
    if not ranked:
        return text
    amounts: list[str] = []
    while (match := _BOXED_PHYSICAL_AMOUNT.search(rest)) is not None:
        amounts.append(match.group(0).strip())
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
    parts = [head.group(0).strip(), *amounts]
    if rest.strip() and _BOXED_SEPARATORS.fullmatch(rest) is None:
        # 赠品、促销等尾注仍交给常规解析处理，但分排已被去掉，不会再连乘放大件数。
        parts.append(rest.strip())
    return " ".join(parts)


def _reorder_boxed_total(text: str) -> str:
    """把总箱数挪到整箱件数之后，分排与容量说明写在前后都不影响成交件数。"""
    original = text
    text = _strip_boxed_price_promo(text)
    head = _BOXED_HEAD.search(text)
    if head is None:
        return original
    totals = list(_BOX_TOTAL_PHRASE.finditer(text))
    if not totals:
        return text
    if len(totals) != 1:
        return original
    total = totals[0]
    rest_parts: list[str] = []
    cursor = 0
    for start, end in sorted(((head.start(), head.end()), (total.start(), total.end()))):
        rest_parts.append(text[cursor:start])
        cursor = end
    rest_parts.append(text[cursor:])
    rest = _BOXED_REST_PUNCT.sub(" ", " ".join(rest_parts))
    unit, count = _bare_unit(head["unit"]), Fraction(head["count"])
    split = _split_boxed_ranks(rest, unit, count)
    if split is None:
        return original
    rest, _, _ = split
    amounts: list[str] = []
    while (match := _BOXED_PHYSICAL_AMOUNT.search(rest)) is not None:
        amounts.append(match.group(0).strip())
        rest = f"{rest[:match.start()]} {rest[match.end():]}"
    parts = [f"{head.group(0).strip()} 共{total['total']}箱", *amounts]
    if rest.strip() and _BOXED_SEPARATORS.fullmatch(rest) is None:
        # 赠品、促销等尾注仍交给常规解析处理，分排不会再被当成包装层连乘。
        parts.append(rest.strip())
    return " ".join(parts)


def _labels(sku: SKU) -> list[_ParsedLabel]:
    parsed: list[_ParsedLabel] = []
    gross: list[_ParsedLabel] = []
    whole_box = False
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        base, key_unit = _split_label_key(key)
        text = _label_text(raw, key_unit)
        # 整箱说明旁另标的整份重量不是单件容量，先去掉再读整箱件数。
        text = _drop_boxed_total_weight(text)
        if _BOXED_HEAD.search(text):
            text = _reorder_boxed_total(text)
            # 没有总箱数时，箱内分排只是摆放说明，不能乘进一份规格的件数。
            text = _strip_boxed_rank_decoration(text)
        if (rank := _BOX_RANK_TOTAL.fullmatch(text)) is not None:
            count, inner = Fraction(rank["count"]), Fraction(rank["inner"])
            if inner and count % inner == 0:
                # 分排件数整除整箱件数时，按整箱件数读取，分排只是箱内摆放说明。
                text = f"整箱{rank['count']}{rank['unit']}"
        if _is_whole_box_text(text):
            # 「包装：整箱装」只说这一份规格按整箱卖，箱内件数仍按其他字段读取。
            whole_box = True
            continue
        if (
            (boxed := _BOXED_QUANTITY.fullmatch(text)) is not None
            and boxed["unit"] != "箱"
        ):
            # 「整箱24瓶」等同「24瓶/箱」，写成每箱件数后才能继续识别后面的总箱数。
            text = f"{boxed['count']}{boxed['unit']}/箱"
        if (ranked := _BOXED_TOTAL_WITH_RANK.fullmatch(text)) is not None:
            count = Fraction(ranked["count"])
            divisor = Fraction(ranked["inner"] or ranked["ranks"])
            tail_ok = ranked["measure"] is None or _physical_unit(ranked["measure"])
            if divisor and count % divisor == 0 and tail_ok:
                # 分排只是箱内摆放说明，整箱与总箱数才是成交件数；末尾容量原样保留。
                text = f"整箱{ranked['count']}{ranked['unit']} 共{ranked['total']}箱"
                if ranked["measure"] is not None:
                    text = f"{text} {ranked['amount']}{ranked['measure']}"
        if (boxed_total := _BOXED_WITH_TOTAL.fullmatch(text)) is not None:
            # 「整箱24瓶 共2箱」是每箱 24 瓶、共买 2 箱，末尾容量说明原样保留。
            tail = boxed_total["tail"].strip()
            text = (
                f"{boxed_total['count']}{boxed_total['unit']}/箱 "
                f"共{boxed_total['total']}箱"
            )
            text = f"{text} {tail}" if tail else text
        label = _parse_label(text)
        bundle_only = False
        if label is None:
            # 「显存：12GB 2张装」把容量和件数写在同一字段，整段读不成包装量，
            # 只有结尾恰好是「N<量词>装」、前面是容量写法时才按后缀读取。
            normalized_text = unicodedata.normalize("NFKC", text)
            suffix = _BUNDLE_SUFFIX_ONLY.search(normalized_text)
            if suffix is not None:
                head = normalized_text[: suffix.start()].strip()
                if (
                    _CAPACITY_TAIL.search(head)
                    and not any(mark in head for mark in _APPROXIMATE_MARKERS)
                    and not any(unit in head for unit in _COUNT_UNITS)
                ):
                    label = _parse_label(suffix.group(0))
                    bundle_only = label is not None
        if label is None:
            continue
        if (
            label.pack_unit is not None
            and label.outer_unit is not None
            and _same_pack_unit(label.pack_unit, label.outer_unit)
        ):
            # 「12瓶 500ml 24瓶」把同一量词写成内外两层，读不出上下层关系。
            continue
        if base == _CARTON_KEY:
            label = _carton_count_label(label) or label
        if base in _LABEL_KEYS or (
            base in _EXTRA_AMOUNT_KEYS
            and (_physical_unit(label.unit) or _physical_unit(label.pack_unit))
        ):
            # 「规格：毛重2kg」写的是快递重量，商品净重另标时按净重换算。
            (gross if text.strip().startswith("毛重") else parsed).append(label)
        elif _is_whole_box_key(base):
            # 「整箱数量：24瓶」「装箱数：24瓶」同时说明箱内件数与整箱出售。
            parsed.append(label)
            whole_box = True
        elif bundle_only or _PACK_SUFFIX_COUNT.search(unicodedata.normalize("NFKC", text)):
            # 「尺码：XL 2件装」「颜色分类：白色3双装」在变体字段里写明了包装件数，
            # 一份规格就是该件数，不能按一份一件猜测。件套仍按套装说明处理。
            parsed.append(label)
    parsed = parsed or gross
    if len(parsed) == 1 and parsed[0].count == 1 and not _pack_count(parsed[0]):
        parsed = _combined_with_pack_count(sku, parsed[0])
    else:
        parsed = _merge_pack_count_labels(_drop_shadowed_labels(parsed))
    if whole_box:
        parsed = [_mark_whole_box(label) for label in parsed]
    unique: dict[
        tuple[
            Fraction, str, int, str | None, str | None, int,
            tuple[tuple[str, int], ...],
        ],
        _ParsedLabel,
    ] = {}
    for label in parsed:
        unique.setdefault(
            (
                *_canonical_total(label), label.count, label.pack_unit,
                label.outer_unit, label.outer_count, label.layers,
            ),
            label,
        )
    labels = list(unique.values())
    detailed: set[tuple[Fraction, str]] = set()
    for label in labels:
        if _has_pack_structure(label):
            total, kind = _canonical_total(label)
            # 组合标注既覆盖单件量相同的写法，也覆盖总量相同的换算写法（如 1kg）。
            detailed.update({(total, kind), (label.amount * _unit(label.unit)[1], kind)})
    return [
        label
        for label in labels
        if _has_pack_structure(label)
        or _canonical_total(label) not in detailed
    ]


def _combined_with_pack_count(sku: SKU, base_label: _ParsedLabel) -> list[_ParsedLabel]:
    """规格面板把容量和包装件数拆成两个字段时，按「容量×件数」合并。"""
    combined: list[_ParsedLabel] = []
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str):
            continue
        base, key_unit = _split_label_key(key)
        if base in _LABEL_KEYS or base in _EXTRA_AMOUNT_KEYS:
            continue
        label = _parse_label(_label_text(raw, key_unit))
        if label is None or not _pack_count(label):
            continue
        merged = _combine_pack_count(base_label, label)
        if merged is not None:
            combined.append(merged)
    return combined or [base_label]


def _unreadable_labels(sku: SKU) -> list[str]:
    """有包装量字段但读不出单件数量时不能按一份一件猜测。"""
    labels: list[str] = []
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        base, key_unit = _split_label_key(key)
        text = _label_text(raw, key_unit)
        parsed = _parse_label(text)
        if base in _LABEL_KEYS:
            if parsed is None:
                labels.append(text)
        elif base in _EXTRA_AMOUNT_KEYS and (
            _quantity_like(text) or _added_quantity_structure(text)
        ):
            # 「约500张」「500张左右」会被解析成带修饰语的非计量单位，同样不可换算；
            # 多项相加读不出求和规则时也不能按一件猜测。
            if _approximate_measure_only(text):
                # 「重量：约1.2kg」「尺寸：242mm左右」只是商品重量或尺寸的约数，
                # 不决定一份规格的件数。
                continue
            if parsed is None or not _physical_unit(parsed.unit):
                labels.append(text)
        elif parsed is None and _COUNT_STRUCTURE.search(
            unicodedata.normalize("NFKC", text)
        ):
            # 页面写了件数却读不出上下层时不能按一份一件猜测，否则会少算整箱件数。
            labels.append(text)
        elif parsed is None and _EACH_CHAIN.fullmatch(
            unicodedata.normalize("NFKC", text)
        ):
            # 「每袋20g 每瓶10ml」逐层说明对不上，同样不能按一份一件猜测。
            labels.append(text)
    return sorted(labels)


def _has_unreadable_count_structure(sku: SKU) -> bool:
    """页面写了件数却读不出包装层级时，不能把一份规格当作一件。"""
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        _, key_unit = _split_label_key(key)
        text = _label_text(raw, key_unit)
        normalized = unicodedata.normalize("NFKC", text)
        if _parse_label(text) is None and (
            _total_chain_parts(normalized) is not None
            or _COUNT_STRUCTURE.search(normalized)
            or _added_quantity_structure(text)
        ):
            return True
    return False


def _unreadable_layered_count_labels(sku: SKU) -> list[str]:
    """多段数量仍读不出层级时，详情数量不能代替规格面板确认上下层。"""
    labels: list[str] = []
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        _, key_unit = _split_label_key(key)
        text = _label_text(raw, key_unit)
        normalized = unicodedata.normalize("NFKC", text)
        if _parse_label(text) is None and (
            len(_COUNT_STRUCTURE.findall(normalized)) >= 2
            or _EACH_CHAIN.fullmatch(normalized) is not None
        ):
            labels.append(text)
    return sorted(labels)


def _pair_variant_blocks_single(labels: list[_ParsedLabel], target: str) -> bool:
    """页面按「副」计数、采购量词又不是副或整份单位时，读不出单件件数。"""
    if target in _PAIR_VARIANT_UNITS or target in _WHOLE_SPEC_UNITS:
        return False
    return any(
        unit is not None and _bare_unit(unit) in _PAIR_VARIANT_UNITS
        for label in labels
        for unit in (label.unit, label.pack_unit, label.outer_unit)
    )


def _conflicting_carton_note(sku: SKU) -> str | None:
    """同一量词同时写了单份件数与整箱件数时，说明读不出一份规格含多少件。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        match = _PACK_CARTON_CONFLICT.search(text) or _CARTON_PACK_CONFLICT.search(text)
        if match is None or match["inner"] == match["carton"]:
            continue
        return (
            f"规格面板同时写了「{match['inner']}{match['unit']}」与"
            f"「{match['carton']}{match['unit']}/{match['box']}」，"
            f"无法判断一份规格是 {match['inner']}{match['unit']} 还是整箱"
            f"{match['carton']}{match['unit']}；需在规格面板确认所选规格的件数"
        )
    return None


def _conflicting_boxed_rank_note(sku: SKU) -> str | None:
    """整箱件数与箱内分排对不上时，说明读不出一份规格的件数。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str) or not raw.strip():
            continue
        text = unicodedata.normalize("NFKC", raw)
        head = _BOXED_HEAD.search(text)
        if head is None:
            continue
        unit, count = _bare_unit(head["unit"]), Fraction(head["count"])
        pair = (
            _BOXED_RANK_PAIR.search(text) or _BOXED_RANK_PAIR_REVERSED.search(text)
        )
        if (
            pair is not None
            and _bare_unit(pair["unit"]) == unit
            and Fraction(pair["inner"]) * Fraction(pair["ranks"]) != count
        ):
            # 「整箱24瓶 4排×7瓶/箱」乘起来不是每箱件数，分排组合自相矛盾。
            return (
                f"规格面板写了「整箱{head['count']}{head['unit']}」与分排组合"
                f"「{pair.group(0).strip()}」，两者对不上，读不出一份规格的件数；"
                "需在规格面板确认"
            )
        inners = [
            match
            for match in _BOXED_RANK_INNER.finditer(text)
            if _bare_unit(match["unit"]) == unit
        ]
        ranks = list(_BOXED_RANK_PER_BOX.finditer(text))
        if len(inners) > 1 or len(ranks) > 1:
            # 「整箱24瓶 3排 2排」写了两个不同的分排数，读不出箱内摆放方式。
            return (
                "规格面板写了多个分排说明，读不出一份规格的件数；"
                "需在规格面板确认"
            )
        if inners and ranks and (
            Fraction(inners[0]["inner"]) * Fraction(ranks[0]["ranks"]) != count
        ):
            # 「整箱24瓶 12瓶/排 3排/箱」两个分排各自能整除，但合起来不是一箱。
            return (
                f"规格面板写了「整箱{head['count']}{head['unit']}」与分排"
                f"「{inners[0].group(0)}」「{ranks[0].group(0)}」，两者对不上，"
                "读不出一份规格的件数；需在规格面板确认"
            )
        inner_checks = [] if _BOX_TOTAL_PHRASE.search(text) is None else inners
        for match in inner_checks:
            inner = Fraction(match["inner"])
            if _bare_unit(match["unit"]) != unit or not inner or count % inner == 0:
                continue
            return (
                f"规格面板写了「整箱{head['count']}{head['unit']}」与分排「{match.group(0)}」，"
                "分排件数无法与每箱件数对应，读不出一份规格的件数；需在规格面板确认"
            )
        for match in ranks:
            ranks_value = Fraction(match["ranks"])
            if not ranks_value or count % ranks_value == 0:
                continue
            return (
                f"规格面板写了「整箱{head['count']}{head['unit']}」与分排「{match.group(0)}」，"
                "分排件数无法与每箱件数对应，读不出一份规格的件数；需在规格面板确认"
            )
    return None


def _has_boxed_count_statement(sku: SKU) -> bool:
    """页面写了「整箱N件」却读不出包装层级时，不能把一份规格当成一件。"""
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        _, key_unit = _split_label_key(key)
        text = unicodedata.normalize("NFKC", _label_text(raw, key_unit))
        if _BOXED_STATEMENT.match(text):
            return True
    return False


def _conflicting_amounts_note(sku: SKU) -> str | None:
    """同一格写了两个同维度计量时，只有换算相等才能作为等价复核。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw).strip()
        match = _TWO_AMOUNTS.fullmatch(text)
        if match is None:
            continue
        first_kind, first_scale = _unit(match[2])
        second_kind, second_scale = _unit(match[4])
        if first_kind != second_kind:
            continue
        first = Fraction(match[1]) * first_scale
        second = Fraction(match[3]) * second_scale
        if first == second:
            continue
        return (
            f"规格面板同时写了两种计量「{match[1]}{match[2]}」与"
            f"「{match[3]}{match[4]}」，两者对不上，读不出一份规格的数量；"
            "需在规格面板确认"
        )
    return None


def _conflicting_per_unit_note(sku: SKU) -> str | None:
    """同一格对同一容器写了不同的每件量时，不能回退成一件或任选一侧。"""
    pattern = re.compile(
        rf"(?P<amount>{_NUMBER})\s*(?P<unit>{_UNIT})"
        rf"\s*[/／]\s*(?P<container>{_UNIT})"
    )
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        scan_text = _GIFT_PAREN.sub("", text)
        parsed = _parse_label(text)
        if parsed is not None and (
            re.search(r"[+＋]", scan_text) or not re.search(r"[【\[]", scan_text)
        ):
            # 显式相加允许不同容器容量；赠品括号已剥离，不参与冲突判断。
            continue
        matches = list(pattern.finditer(scan_text))
        for index, first in enumerate(matches):
            first_kind, first_scale = _unit(first["unit"])
            for second in matches[index + 1:]:
                second_kind, second_scale = _unit(second["unit"])
                if (
                    first_kind != second_kind
                    or not _same_pack_unit(first["container"], second["container"])
                    or Fraction(first["amount"]) * first_scale
                    == Fraction(second["amount"]) * second_scale
                ):
                    continue
                return (
                    f"规格面板同时写了每件量「{first.group(0)}」与「{second.group(0)}」，"
                    "两者对不上，读不出一份规格的单件容量；需在规格面板确认"
                )
    return None


def _conflicting_each_container_note(sku: SKU) -> str | None:
    """主标注与「每瓶/每袋」复核无法合并时，详情数量也不能任选一侧。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        if _parse_label(text) is not None:
            continue
        if _total_chain_parts(text) is not None:
            # 总件数与每层说明的关系由总件数冲突说明，不能误报成单侧每件复核。
            continue
        base = review = None
        if (tail := _EACH_CONTAINER_TAIL.search(text)) is not None:
            candidate = text[: tail.start()].strip()
            if _parse_label(candidate) is not None:
                base, review = candidate, tail.group(0).strip()
        if base is None and (paren := _PAREN_TAIL_LABEL.fullmatch(text)) is not None:
            candidate = paren["outer"].strip()
            inner = paren["inner"].strip()
            if (
                _EACH_CONTAINER_CONTENT.fullmatch(inner) is not None
                and _parse_label(candidate) is not None
            ):
                base, review = candidate, inner
        if base is not None:
            return (
                f"规格面板标注「{raw.strip()}」中，主标注「{base}」与"
                f"每件复核「{review}」对不上，读不出单件数量；需在规格面板确认"
            )
    return None


def _conflicting_bracket_note(sku: SKU) -> str | None:
    """主标注与括号内数量无法合并时，详情数量也不能任选一侧覆盖冲突。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        if _parse_label(text) is not None:
            continue
        for pattern in (_PREFIXED_BRACKET, _QUANTITY_ROUND_BRACKET):
            bracket = pattern.fullmatch(text)
            if bracket is None:
                continue
            if (
                _parse_label(bracket["prefix"]) is not None
                and _parse_label(bracket["inner"]) is not None
            ):
                return (
                    f"规格面板主标注「{bracket['prefix'].strip()}」与"
                    f"括号标注「{bracket['inner'].strip()}」对不上，"
                    "读不出单件数量；需在规格面板确认"
                )
    return None


def _conflicting_layered_repeat_note(sku: SKU) -> str | None:
    """箱内件数与容量乘数各写一遍却不一致时，详情数量不能任选一侧。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        repeat = _LAYERED_REPEAT.fullmatch(unicodedata.normalize("NFKC", raw))
        if repeat is None or Fraction(repeat["count"]) == Fraction(repeat["again"]):
            continue
        return (
            f"规格面板同时写了箱内件数「{repeat['count']}{repeat['unit']}/{repeat['box']}」与"
            f"容量乘数「{repeat['amount']}{repeat['measure']}×{repeat['again']}」，"
            "两处箱内件数对不上，读不出一份规格的件数与容量；需在规格面板确认"
        )
    return None


def _conflicting_total_note(sku: SKU) -> str | None:
    """总量与「每件容量×件数」对不上时列出两个数字，避免只说读不出件数。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = re.sub(
            r"(?:净含量|含量|规格|重量|净重|毛重|包装量|包装|容量|数量|装箱)\s*[:：]?",
            " ",
            unicodedata.normalize("NFKC", raw),
        ).strip()
        if _parse_label(text) is None and (
            total_parts := _total_chain_parts(text)
        ) is not None:
            chain, total = total_parts
            if _parse_label(chain) is not None:
                total_name = (
                    "总量"
                    if _unit(total["unit"])[0] in {"mass", "volume", "length", "area"}
                    else "总件数"
                )
                return (
                    f"规格面板每层说明「{chain}」与{total_name}「{total.group(0)}」对不上，"
                    "读不出一份规格的件数与容量；需在规格面板确认"
                )
        total_count = _TOTAL_COUNT_TAIL.fullmatch(text)
        if total_count is not None:
            base = total_count["base"].strip()
            base_label = _parse_label(base)
            count = _positive_integer(total_count["count"], minimum=1)
            if base_label is not None and count is not None:
                # 「整箱24瓶 共2箱」写的是每箱件数与购买箱数，两者不冲突。
                boxed = bool(_BOXED_STATEMENT.match(base))
                conflicting = (
                    not boxed
                    and base_label.pack_unit is not None
                    and base_label.outer_unit is None
                    and _same_pack_unit(base_label.pack_unit, total_count["unit"])
                    and base_label.count != count
                )
                if base_label.outer_unit is not None:
                    matched = [
                        layer_count
                        for unit, layer_count in _complete_layer_totals(base_label)
                        if _same_pack_unit(unit, total_count["unit"])
                    ]
                    conflicting = not boxed and len(matched) == 1 and count != matched[0]
                if conflicting:
                    return (
                        f"规格面板组合包装「{base}」与总件数"
                        f"「{count}{total_count['unit']}」对不上，"
                        "读不出一份规格的件数与容量；需在规格面板确认"
                    )
        total_amount = _TOTAL_AMOUNT_TAIL.fullmatch(text)
        if total_amount is not None:
            base = total_amount["base"].strip()
            base_label = _parse_label(base)
            if (
                base_label is not None
                and _physical_unit(total_amount["unit"])
                and _unit(base_label.unit)[0] == _unit(total_amount["unit"])[0]
                and Fraction(total_amount["amount"]) * _unit(total_amount["unit"])[1]
                != _canonical_total(base_label)[0]
            ):
                return (
                    f"规格面板组合包装「{base}」与总量"
                    f"「{total_amount['amount']}{total_amount['unit']}」对不上，"
                    "读不出一份规格的件数与容量；需在规格面板确认"
                )
        for pattern in (*_TOTAL_PER_COUNT_PATTERNS, _COMBO_WRITTEN_TOTAL):
            match = pattern.search(text)
            if match is None:
                continue
            count = _positive_integer(match["count"], minimum=1)
            per_kind, per_scale = _unit(match["punit"])
            total_kind, total_scale = _unit(match["tunit"])
            if count is None or per_kind != total_kind:
                continue
            if (
                Fraction(match["per"]) * per_scale * count
                == Fraction(match["total"]) * total_scale
            ):
                continue
            return (
                f"规格面板同时写了总量「{match['total']}{match['tunit']}」与"
                f"「{match['count']}{match['cunit']}×{match['per']}{match['punit']}」，"
                "两者对不上，读不出一份规格的件数与容量；需在规格面板确认"
            )
        lead = _TOTAL_LEAD_AMOUNT.fullmatch(text)
        if lead is not None and _parse_label(text) is None:
            total = f"{lead['amount']}{lead['unit']}"
            spec = lead["spec"].strip()
            if _parse_label(total) is not None and _parse_label(spec) is not None:
                return (
                    f"规格面板总量「{total}」与组合包装「{spec}」对不上，"
                    "读不出单件数量；需在规格面板确认"
                )
        box = _BOX_CHECK_TAIL.fullmatch(text)
        if box is not None and _parse_label(text) is None:
            base = box["base"].strip()
            check = f"{box['amount']}{box['unit']}/{box['box']}"
            if _parse_label(base) is not None and _parse_label(
                f"{box['amount']}{box['unit']}"
            ) is not None:
                return (
                    f"规格面板组合包装「{base}」与装箱总量「{check}」对不上，"
                    "读不出单件数量；需在规格面板确认"
                )
    return None


def _same_layer_conflict_note(sku: SKU) -> str | None:
    """同一量词被写成内外两层时，说明读不出上下层关系。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        label = _parse_label(raw)
        if (
            label is None
            or label.pack_unit is None
            or label.outer_unit is None
            or not _same_pack_unit(label.pack_unit, label.outer_unit)
        ):
            continue
        return (
            f"规格面板把「{label.pack_unit}」同时写成内外两层"
            f"（一份规格写 {label.count}{label.pack_unit} 又写 "
            f"{label.outer_count}{label.outer_unit}），读不出一份规格的件数；"
            "需在规格面板确认所选规格"
        )
    return None


def _gift_unit_conflict_note(sku: SKU) -> str | None:
    """赠品换了计量单位时，详情数量也不能把成交品与赠品混为一谈。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        gift = _GIFT_AMOUNT_TAIL.search(text)
        if gift is None:
            continue
        base = text[: gift.start()].strip()
        base_label = _parse_label(base) if base else None
        if base_label is None:
            continue
        base_unit = base_label.pack_unit or base_label.unit
        gift_unit = gift["unit"].removesuffix("同款")
        if (
            base_unit is not None and _same_pack_unit(base_unit, gift_unit)
        ) or _bare_unit(gift_unit) in _COUNT_UNITS:
            continue
        return (
            f"赠品「{gift[0].strip()}」与成交规格「{base}」使用的单位不同，"
            "读不出单件数量；需在规格面板确认赠品是否计入成交数量"
        )
    return None


def _bundle_promotion_note(sku: SKU) -> str | None:
    """件数与赠品写在一起时，说明读不出一份规格的实发件数。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        # 括号里的赠品说明只是补充，不改变已标清的成交件数。
        main = re.sub(r"[(（][^()（）]*[)）]", "", text)
        if _BUNDLE_PROMOTION.search(main):
            return (
                f"规格面板把件数与赠品写在一起「{text.strip()}」，读不出一份规格的实发件数，"
                "需在规格面板确认；也可改用按件计数的单位或省略 purchase.unit 按整份规格购买"
            )
    return None


def _discount_promotion_note(sku: SKU) -> str | None:
    """按件打折的促销写在规格里时，说明读不出一份规格的实发件数。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        # 括号里的促销说明只是补充，不改变已标清的成交件数。
        main = re.sub(r"[(（][^()（）]*[)）]", "", text)
        match = _DISCOUNT_PROMOTION.search(main)
        if match is None:
            continue
        if _parse_label(main[: match.start()].strip()) is not None:
            # 打折规则之外的规格已写清（「500ml×6瓶 2件9折」），件数仍按已标读取。
            continue
        return (
                f"规格面板把件数与打折规则写在一起「{text.strip()}」，"
                "读不出一份规格的件数，需在规格面板确认；"
                "也可改用按件计数的单位或省略 purchase.unit 按整份规格购买"
            )
    return None


def _mixed_added_amount_note(sku: SKU) -> str | None:
    """不同物理维度相加时，详情数量不能把整份规格压成单侧数量。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw).strip()
        if not re.search(r"[+＋]", text) or _parse_label(text) is not None:
            continue
        parts = re.split(r"\s*[+＋]\s*", text)
        added = [_parse_label(part.strip()) for part in parts]
        if any(label is None for label in added):
            continue
        kinds = {
            _unit(label.unit)[0]
            for label in added
            if label is not None and _physical_unit(label.unit)
        }
        if len(kinds) < 2:
            continue
        return (
            f"规格面板把不同计量维度相加「{text}」，读不出一份规格的数量；"
            "详情数量不能替代各成分的计量确认，需在规格面板确认"
        )
    return None


def _ambiguous_total_piece_note(sku: SKU, request_unit: str) -> str | None:
    """总重与片数并列时，不能猜成每片含量或一份一片。"""
    target = _bare_unit(request_unit)
    target_kind = _unit(request_unit)[0]
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw).strip()
        parsed = _parse_label(text)
        written_total = False
        total_count = _TOTAL_COUNT_TAIL.fullmatch(text)
        if (
            total_count is not None
            and total_count["unit"] in _MULTIPLIER_UNITS
            and _parse_label(total_count["base"].strip()) is None
        ):
            # 后置「共2盒」只确认外层盒数，不能把读不出的内层总重与片数变成明确组合。
            text = total_count["base"].strip()
            parsed = None
        if parsed is not None and parsed.pack_unit is not None:
            total_kind = _unit(parsed.unit)[0]
            piece_unit = _bare_unit(parsed.pack_unit)
            if (
                total_kind in {"mass", "volume"}
                and piece_unit in _CONTENT_UNITS
                and (target == piece_unit or target_kind == total_kind)
            ):
                compact = re.sub(r"\s*[×xX*＊]\s*", "×", text)
                amounts = list(re.finditer(rf"{_NUMBER}\s*({_UNIT})", compact))
                totals = [
                    match for match in amounts if _unit(match[1])[0] == total_kind
                ]
                pieces = [
                    match for match in amounts if _bare_unit(match[1]) == piece_unit
                ]
                explicit_per_piece = re.search(
                    rf"{_NUMBER}\s*{_UNIT}\s*[/／]\s*{re.escape(piece_unit)}"
                    rf"(?![a-zA-Z\u4e00-\u9fff])",
                    compact,
                ) or re.search(
                    rf"(?:每|单)\s*{re.escape(piece_unit)}\s*{_NUMBER}\s*{_UNIT}",
                    compact,
                )
                if len(totals) == 1 and len(pieces) == 1 and explicit_per_piece is None:
                    first, second = sorted(
                        (totals[0], pieces[0]), key=lambda match: match.start()
                    )
                    if re.search(r"\s", compact[first.end():second.start()]):
                        return (
                            f"规格面板把「{totals[0][0]}」与「{pieces[0][0]}」分层写在一起，"
                            f"但未写明每{piece_unit}含量，读不出是每{piece_unit}含量还是合计计量；"
                            "需在规格面板确认单件数量"
                        )
        if parsed is None:
            if (lead := _TOTAL_LEAD_AMOUNT.fullmatch(text)) is not None:
                # 「共1kg 500g 3片」的总量前缀不能消除每件含量与合计量的歧义。
                text = lead["spec"].strip()
                written_total = True
            elif (tail := _TOTAL_AMOUNT_TAIL.fullmatch(text)) is not None:
                # 「500g 3片 总1kg」换序书写也不能由详情数量任选一侧。
                text = tail["base"].strip()
                written_total = True
        match = _TWO_AMOUNTS.search(text)
        if match is None or match.end() != len(text):
            # 只判断完整的「总量 + 件数」关系，不能截到「70g 500张/包」或公差的一段。
            continue
        first_is_total = _unit(match[2])[0] in {"mass", "volume"}
        second_is_total = _unit(match[4])[0] in {"mass", "volume"}
        if first_is_total == second_is_total:
            continue
        total_unit = match[2] if first_is_total else match[4]
        total_kind = _unit(total_unit)[0]
        piece_amount, piece_unit = (
            (match[3], match[4]) if first_is_total else (match[1], match[2])
        )
        piece_name = _bare_unit(piece_unit)
        if piece_name not in _CONTENT_UNITS:
            continue
        before = text[: match.start()].rstrip()
        if re.search(rf"(?:每|单)\s*{re.escape(piece_name)}\s*$", before):
            # 「每片1.2g 100片」已明确每片含量，不是总量歧义。
            continue
        if (
            (
                target == piece_name
                or target_kind == total_kind
                or (written_total and target not in _WHOLE_SPEC_UNITS)
            )
            and _positive_integer(piece_amount, minimum=1) is not None
        ):
            return (
                f"规格面板同时写了「{match[1]}{match[2]}」与「{match[3]}{match[4]}」，"
                f"读不出是每{piece_name}含量还是合计计量，需在规格面板确认单件数量"
            )
    return None


def _has_count_of(sku: SKU, target: str) -> bool:
    """页面对该量词写了具体件数（如「4粒/板」）时，读不出结构不能按一份一件猜测。"""
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        for match in re.finditer(rf"{_NUMBER}\s*({_UNIT})", text):
            if _unit(match[1])[0] == target:
                return True
    return False


# 「约12个」「12个左右」「10-12个」把所需量词的件数写成约数时，
# 一份规格到底是几件读不准，不能按一份一件下单。
_APPROXIMATE_BEFORE = (
    "约", "大约", "大概", "近", "多于", "不少于", "至少", "超过",
    "不到", "不足", "最多", "不超过",
)
_APPROXIMATE_AFTER = ("左右", "上下", "以上", "以内", "以下", "起")


def _piece_counts_by_unit(sku: SKU) -> tuple[dict[str, str], dict[str, str]]:
    """按量词汇总页面写出的件数，精确写法与约数写法分开，约数不能当作准确件数。"""
    exact: dict[str, str] = {}
    approximate: dict[str, str] = {}
    for raw in sku.attributes.values():
        if not isinstance(raw, str):
            continue
        text = unicodedata.normalize("NFKC", raw)
        for match in re.finditer(
            rf"(?P<range>{_NUMBER}\s*[-~～－—至到]\s*)?{_NUMBER}\s*(?P<unit>{_UNIT})",
            text,
        ):
            unit = match["unit"]
            base = unit
            for word in _APPROXIMATE_AFTER:
                if base.endswith(word):
                    base = base[: -len(word)]
                    break
            if not base or not (_physical_unit(base) or base in _COUNT_UNITS):
                continue
            before = text[: match.start()].rstrip()
            after = text[match.end():].lstrip()
            is_approximate = (
                match["range"] is not None
                or base != unit
                or after.startswith(_APPROXIMATE_AFTER)
                or any(before.endswith(word) for word in _APPROXIMATE_BEFORE)
            )
            target = approximate if is_approximate else exact
            target.setdefault(_unit(base)[0], text.strip())
    return exact, approximate



def _exact_layer_count(label: _ParsedLabel, request_unit: str) -> Fraction | None:
    """量词与请求完全同形的一层优先，避免「包」「袋」同义合并时把内层件数读成外层。"""
    target = _bare_unit(request_unit)
    for unit, count in label.layers:
        if _bare_unit(unit) == target:
            return Fraction(count)
    return None


def _layer_count(label: _ParsedLabel, request_unit: str) -> Fraction | None:
    """按多层包装的中间一层采购时，直接取该层在一份规格中的件数。"""
    for unit, count in label.layers:
        if _same_pack_unit(unit, request_unit):
            return Fraction(count)
    return None


def _mentions_unit(label: _ParsedLabel, target: str) -> bool:
    """标注的单件量、包装层或中间层里是否写到了该量词。"""
    units = (label.unit, label.pack_unit, label.outer_unit)
    return any(unit is not None and _unit(unit)[0] == target for unit in units) or any(
        _unit(unit)[0] == target for unit, _ in label.layers
    )


def _specific_item_unit_conflict(label: _ParsedLabel, request_unit: str) -> bool:
    """按支/只等具体小件采购时，不能把页面另标的瓶/张等层当成同一单位。"""
    bare_target = _bare_unit(request_unit)
    if bare_target in _WHOLE_SPEC_UNITS:
        return False
    target_name = _UNIT_ALIASES.get(bare_target, bare_target)
    if target_name not in _ITEM_UNITS:
        return False
    target = _unit(target_name)[0]
    units = (
        label.unit,
        label.pack_unit,
        label.outer_unit,
        *(unit for unit, _ in label.layers),
    )
    return any(
        unit is not None
        and _bare_unit(unit) in _COUNT_UNITS
        and _unit(unit)[0] != target
        for unit in units
    )


def _known_amount_unit(unit: str) -> bool:
    """标注单位是已知计量或件数量词时，整份规格才好按一件读取。"""
    text = unicodedata.normalize("NFKC", unit).strip().casefold()
    return (
        text in _UNITS
        or text in _COUNT_UNITS
        or text in _MULTIPLIER_UNITS
        or text in _ITEM_UNITS
        or text in _PAIR_UNITS
        or _approximate_unit(text)
    )


_DESCRIPTOR_KEYS = {"重量", "净重", "长度", "线长", "尺寸"}


def _descriptor_only(sku: SKU) -> bool:
    """规格面板只写商品尺寸或重量时，这些说明不决定一份规格的件数。"""
    seen = False
    for key, raw in sku.attributes.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        base, key_unit = _split_label_key(key)
        text = _label_text(raw, key_unit)
        normalized = unicodedata.normalize("NFKC", text)
        if (
            base not in _LABEL_KEYS
            and base not in _EXTRA_AMOUNT_KEYS
            and not _PACK_SUFFIX_COUNT.search(normalized)
            and not _added_quantity_structure(text)
        ):
            # 「显存：12GB」「风扇数量：2个」这类字段不参与包装量，也不影响重量说明的判断。
            continue
        label = _parse_label(text)
        if label is None:
            continue
        if (
            base not in _DESCRIPTOR_KEYS
            or label.count != 1
            or label.pack_unit is not None
            or label.outer_unit is not None
            or label.layers
            or not _physical_unit(label.unit)
        ):
            return False
        seen = True
    return seen


def _package_amount(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> tuple[Fraction | None, str | None]:
    """优先采用有明确单位的包装量，避免把多件套和商品规格作单位换算。"""
    if request.unit is None:
        return Fraction(1), None

    labels = _labels(sku)
    if (discount := _discount_promotion_note(sku)) is not None:
        # 按件打折的促销写在规格里时，页面已标的容量也不能确定实发件数。
        return None, discount
    if (bundle := _bundle_promotion_note(sku)) is not None:
        # 促销把件数与赠品写在一起时，页面已标的容量也不能确定一份规格的实发件数。
        return None, bundle
    if gift_conflict := _gift_unit_conflict_note(sku):
        return None, gift_conflict
    if per_conflict := _conflicting_per_unit_note(sku):
        return None, per_conflict
    if amounts_conflict := _conflicting_amounts_note(sku):
        return None, amounts_conflict
    if each_conflict := _conflicting_each_container_note(sku):
        return None, each_conflict
    if bracket_conflict := _conflicting_bracket_note(sku):
        return None, bracket_conflict
    if boxed_rank_conflict := _conflicting_boxed_rank_note(sku):
        return None, boxed_rank_conflict
    if ambiguous_pieces := _ambiguous_total_piece_note(sku, request.unit):
        # 即使商品名前缀让另一侧数量被解析出来，总重与片/枚数并列仍不能按单侧下单。
        return None, ambiguous_pieces
    target_unit, _ = _unit(request.unit)
    exact_pieces, approximate_pieces = _piece_counts_by_unit(sku)
    if (
        (approximate := approximate_pieces.get(target_unit)) is not None
        and target_unit not in exact_pieces
    ):
        # 页面把所需量词的件数写成约数、又没有精确写法时，
        # 一份规格到底是几件读不准，不能按一份一件或约数下单。
        return None, (
            f"规格面板把「{approximate}」写成约数，读不出单件数量，"
            "需在规格面板确认准确件数"
        )
    if (
        target_unit in _ITEM_UNITS
        and len(labels) <= 1
        and not (
            sku.quantity is not None
            and detail_unit is not None
            and _unit(detail_unit)[0] == target_unit
        )
        and not any(_mentions_unit(label, target_unit) for label in labels)
        and not _has_count_of(sku, target_unit)
        and not any(_bare_unit(label.unit) in _PAIR_UNITS for label in labels)
        and all(_known_amount_unit(label.unit) for label in labels)
        and not _has_unreadable_count_structure(sku)
        and not _has_boxed_count_statement(sku)
        and not _pair_variant_blocks_single(labels, target_unit)
        and not any(_specific_item_unit_conflict(label, request.unit) for label in labels)
    ):
        # 按件数采购时，一份规格就是一件，页面标注的净含量或约数不影响件数。
        return Fraction(1), None
    if (
        _unit(request.unit)[0] in _COUNT_UNITS
        and _descriptor_only(sku)
        and len(labels) <= 1
        and not any(_mentions_unit(label, target_unit) for label in labels)
        and not _has_count_of(sku, target_unit)
        and not _has_unreadable_count_structure(sku)
        and not _has_boxed_count_statement(sku)
    ):
        # 规格面板只写了商品尺寸或重量（如显卡 242mm、1.2kg）时，按件采购仍是一份规格一件。
        return Fraction(1), None
    if len(labels) > 1:
        shown = "」与「".join(label.text for label in labels[:2])
        return None, (
            f"规格面板同时标注了不同的包装量「{shown}」，需在规格面板确认单件数量；"
            "也可省略 purchase.unit 按整份规格购买"
        )
    label = labels[0] if labels else None
    if label is None:
        # 规格本身的冲突不能由详情数量任选一侧覆盖；普通不可读备注仍可详情数量报价。
        if conflict := _conflicting_carton_note(sku):
            return None, conflict
        if layer_conflict := _same_layer_conflict_note(sku):
            return None, layer_conflict
        if repeat_conflict := _conflicting_layered_repeat_note(sku):
            return None, repeat_conflict
        if total_conflict := _conflicting_total_note(sku):
            return None, total_conflict
        if sku.quantity is not None and detail_unit:
            if mixed := _mixed_added_amount_note(sku):
                return None, mixed
            if layered := _unreadable_layered_count_labels(sku):
                return None, (
                    f"规格面板包装量「{layered[0]}」写了多段数量但读不出包装层级，"
                    "详情数量不能替代层级确认；需在规格面板确认"
                )
    whole_box_only = label is not None and _whole_box_without_layers(sku, labels)
    if (
        whole_box_only
        and label is not None
        and label.count == 1
        and (
            label.outer_unit is None
            or (
                label.outer_count == 1
                and _bare_unit(label.outer_unit) in _CARTON_UNITS
                and _bare_unit(label.pack_unit or "") not in _CARTON_UNITS
            )
        )
        and not _is_multiplier(label.unit)
        and _unit(request.unit)[0] not in _WHOLE_CARTON_UNIT_COUNTS
    ):
        # 「规格：500ml/瓶，包装：整箱装」只说明每瓶容量与按箱出售，
        # 箱内瓶数未知时不能把一份规格当成一瓶。
        return None, (
            f"页面只标注了整箱装，未写箱内「{request.unit}」数，无法换算；"
            "可改用「箱」或省略 purchase.unit 按整份规格购买"
        )
    if label is not None and _approximate_unit(label.unit):
        return None, (
            f"规格面板包装量「{label.text}」带约数，读不出单件数量，需在规格面板确认"
        )

    amount: Fraction
    unit: str
    if sku.quantity is not None and detail_unit:
        quantity = Fraction(sku.quantity)
        if label is not None:
            kind, scale = _unit(detail_unit)
            label_kind, label_scale = _unit(label.unit)
            exact_layer = _exact_layer_count(label, detail_unit)
            layer_count = (
                exact_layer
                if exact_layer is not None
                else _layer_count(label, detail_unit)
            )
            if layer_count is not None:
                # 详情数量按任意明确包装层计数时，与该层在一份规格中的总件数复核。
                consistent = quantity == layer_count
                amount, unit = label.total, label.unit
            elif label.outer_unit is not None and _unit(label.outer_unit)[0] == kind:
                # 详情数量按整箱计数时，一份规格就是整箱标注的总量。
                consistent = quantity == label.outer_count
                amount, unit = label.total, label.unit
            elif label.pack_unit is not None and _same_pack_unit(
                label.pack_unit, detail_unit
            ):
                consistent = quantity == label.count * label.outer_count
                # 详情数量按外层包装计数时，保留组合包装的内层单件量。
                amount, unit = label.total, label.unit
            else:
                consistent = (
                    kind == label_kind and quantity * scale == label.total * label_scale
                )
                amount, unit = quantity, detail_unit
            if not consistent:
                return None, (
                    f"详情页单件数量「{sku.quantity}{detail_unit}」与规格面板"
                    f"「{label.text}」不一致，需确认单件数量；"
                    "也可省略 purchase.unit 按整份规格购买"
                )
        else:
            amount, unit = quantity, detail_unit
    elif label is not None:
        amount, unit = label.total, label.unit
    elif unreadable := _unreadable_labels(sku):
        return None, (
            f"规格面板包装量「{unreadable[0]}」读不出单件数量，需在规格面板确认"
        )
    elif _has_boxed_count_statement(sku):
        # 页面写了整箱件数，却读不出与箱内分排/容量的对应关系。
        return None, (
            "规格面板写了整箱件数，但读不出箱内件数的对应关系；"
            "需在规格面板确认一份规格的件数"
        )
    elif _unit(request.unit)[0] in _COUNT_UNITS:
        # 按件计数的商品，一份规格本身就是一件，无需页面另标包装量。
        return Fraction(1), None
    else:
        return None, (
            f"页面未标注单件容量，无法换算为「{request.unit}」；"
            "可改用按件计数的单位、省略 purchase.unit 按整份规格购买，"
            "或在规格面板确认单件数量"
        )

    source, source_scale = _unit(unit)
    target, target_scale = _unit(request.unit)
    if source == target:
        converted = amount * source_scale / target_scale
    elif label is not None and source in _PAIR_UNITS and target == "只":
        # 「5双装」「2对/盒」按单只采购时，一双/一对是两只/两个。
        converted = amount * _PAIR_UNITS[source]
    elif label is not None and (exact := _exact_layer_count(label, request.unit)) is not None:
        # 多层包装按中间一层采购时取该层件数；「包」「袋」同时出现时以同名一层为准。
        converted = exact
    elif label is not None and label.pack_unit is not None and _same_pack_unit(
        label.pack_unit, request.unit
    ):
        # 按包装个数采购时，一份规格就是标注的包装件数。
        converted = Fraction(label.count * label.outer_count)
    elif (
        label is not None
        and label.outer_unit is not None
        and _unit(label.outer_unit)[0] == target
    ):
        # 按整箱采购时，一份规格就是标注的外层箱数。
        converted = Fraction(label.outer_count)
    elif label is not None and (layer := _layer_count(label, request.unit)) is not None:
        # 多层包装按中间一层采购时，取该层在一份规格中的件数。
        converted = layer
    elif (
        target in _ITEM_UNITS
        and all(_known_amount_unit(label.unit) for label in labels)
        and not _pair_variant_blocks_single(labels, target)
        and not any(_specific_item_unit_conflict(label, request.unit) for label in labels)
    ):
        # 整份单位或没有另标小件层时按一件；瓶/张与支/只等具体量词不能互换。
        converted = Fraction(1)
    elif whole_box_only and _unit(request.unit)[0] in _WHOLE_CARTON_UNIT_COUNTS:
        # 页面只写「整箱装」时，一份规格就是一整箱。
        converted = Fraction(1)
    elif whole_box_only:
        return None, (
            f"页面只标注了整箱装，未写箱内「{request.unit}」数，无法换算；"
            "可改用「箱」或省略 purchase.unit 按整份规格购买"
        )
    else:
        page_units = [
            candidate
            for candidate in dict.fromkeys(
                (label.unit, label.pack_unit, label.outer_unit) if label is not None else ()
            )
            if candidate
        ]
        available = (
            f"页面另标「{'」「'.join(page_units)}」；" if page_units else ""
        )
        return None, (
            f"页面包装单位为「{unit}」，与 purchase.unit「{request.unit}」不能换算；"
            f"{available}可改用页面标注的单位，或省略 purchase.unit 按整份规格购买"
        )
    if converted <= 0:
        return None, "页面标注的包装量不是正数，需在规格面板重新确认单件数量"
    return converted, None


def package_in_request_units(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> Fraction | None:
    amount, _ = _package_amount(sku, request, detail_unit)
    return amount


def quantity_gap_reason(
    sku: SKU, request: PurchaseRequirements, detail_unit: str | None
) -> str | None:
    """无法换算包装量时说明缺的是页面标注还是可换算单位，供复核项直接转述。"""
    amount, reason = _package_amount(sku, request, detail_unit)
    return None if amount is not None else reason

from __future__ import annotations

from core.ui_tree import parse_ui_tree
from services.product_parser import PlatformProfile, ProductParser, extract_price, parse_sales
from tests.helpers import load_fixture

PROFILE = PlatformProfile(platform="taobao", package_name="com.taobao.taobao")


def test_parse_list_products() -> None:
    tree = parse_ui_tree(load_fixture("taobao_list.xml"))
    products, notes = ProductParser(PROFILE).parse_list(tree)

    assert len(products) == 2
    assert notes == []

    first = products[0]
    assert first.platform == "taobao"
    assert "80g" in first.title
    assert first.display_price == 79.9
    assert first.sales == 2000
    assert first.shop_name == "示例旗舰店"
    assert first.price_verified is False
    assert first.source_ref is not None

    assert products[1].display_price == 19.9
    assert products[1].sales == 1000


def test_parse_detail() -> None:
    tree = parse_ui_tree(load_fixture("taobao_detail.xml"))
    detail = ProductParser(PROFILE).parse_detail(tree)

    assert "2500张" in detail.title
    assert detail.display_price == 79.9
    assert detail.original_price == 99.9
    assert detail.shop_name == "示例旗舰店"
    assert detail.product_url is not None
    assert "item.taobao.com" in detail.product_url


def test_price_and_sales_helpers() -> None:
    assert extract_price("¥79.9") == 79.9
    assert extract_price("￥1.99") == 1.99
    assert extract_price("¥2,699.00") == 2699.0
    assert extract_price("暂无报价") is None
    assert parse_sales("2000+人付款") == 2000
    assert parse_sales("已售2.5万") == 25000
    assert parse_sales("1000+人已买") == 1000
    assert parse_sales("暂无销量") is None


def _detail_xml(extra: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="A4打印纸 80g 2500张" class="android.widget.TextView"
              clickable="false" bounds="[20,100][1000,200]" />
        {extra}
    </node>
</hierarchy>"""


def test_parse_shipping_from_visible_text() -> None:
    parser = ProductParser(PROFILE)

    def shipping(text: str) -> float | None:
        node = (
            f'<node index="1" text="{text}" class="android.widget.TextView"'
            ' clickable="false" bounds="[20,300][600,360]" />'
        )
        return parser.parse_detail(parse_ui_tree(_detail_xml(node))).shipping

    assert shipping("包邮") == 0.0
    assert shipping("运费¥8") == 8.0
    assert shipping("快递费：12.5") == 12.5
    assert shipping("运费￥1,008.50") == 1008.5
    assert shipping("满99包邮") is None
    assert shipping("不包邮") is None


def test_parse_list_prefers_product_title_over_shop_name() -> None:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.jingdong.app.mall"
          clickable="false" bounds="[0,0][1080,2340]">
        <node index="1" class="android.view.ViewGroup" clickable="true" bounds="[0,100][1080,700]">
            <node index="2" text="天​章​（​T​A​N​G​O​）​A​4​打印纸50张/包"
                  class="android.widget.TextView" clickable="false" bounds="[40,120][1000,190]" />
            <node index="3" class="android.view.ViewGroup" clickable="false"
                  bounds="[40,300][1080,520]">
                <node index="4" text="¥13.9" class="android.widget.TextView"
                      clickable="false" bounds="[40,310][160,380]" />
                <node index="5" text="已售20万+" class="android.widget.TextView"
                      clickable="false" bounds="[40,400][300,450]" />
                <node index="6" text="天章标签打印京东自营旗舰店" class="android.widget.TextView"
                      clickable="false" bounds="[40,460][700,510]" />
                <node index="7" text="¥20" class="android.widget.TextView"
                      clickable="false" bounds="[40,530][160,600]" />
            </node>
        </node>
    </node>
</hierarchy>"""
    profile = PlatformProfile(platform="jd", package_name="com.jingdong.app.mall")
    products, notes = ProductParser(profile).parse_list(parse_ui_tree(xml))

    assert notes == []
    assert len(products) == 1
    assert products[0].title == "天章（TANGO）A4打印纸50张/包"
    assert products[0].display_price == 13.9
    assert products[0].sales == 200000
    assert products[0].shop_name == "天章标签打印京东自营旗舰店"


def test_parse_list_reads_price_from_content_description() -> None:
    # 抖音列表把完整价格与销量放在 contentDescription，text 只拆出「¥」「2」「.9」
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.ss.android.ugc.aweme"
          clickable="false" bounds="[0,0][1080,2340]">
        <node index="1" class="android.widget.FrameLayout" clickable="false"
              bounds="[11,599][534,1391]">
            <node index="2" text="I​A​4​纸喷墨打印机专用草稿纸"
                  class="android.widget.TextView" clickable="true" bounds="[33,1145][486,1192]" />
            <node index="3" text="近期店铺复购TOP1" class="android.widget.TextView"
                  clickable="true" bounds="[228,1196][463,1225]" />
            <node index="3b" text="平台券·满36减18" class="android.widget.TextView"
                  clickable="true" bounds="[228,1226][463,1250]" />
            <node index="4" text="¥2.9券后价已售2万+件" content-desc="¥2.9券后价已售2万+件"
                  class="android.view.View" clickable="true" bounds="[33,1254][330,1311]">
                <node index="5" text="¥" class="android.widget.TextView"
                      clickable="true" bounds="[33,1271][49,1311]" />
                <node index="6" text="2" class="android.widget.TextView"
                      clickable="true" bounds="[49,1254][76,1311]" />
                <node index="7" text=".9" class="android.widget.TextView"
                      clickable="true" bounds="[76,1268][100,1311]" />
            </node>
            <node index="8" text="官方正品兄弟打印机旗舰店" class="android.view.View"
                  clickable="true" bounds="[33,1322][474,1369]" />
        </node>
        <node index="9" class="android.widget.FrameLayout" clickable="false"
              bounds="[11,1402][534,2194]">
            <node index="10" text="A4纸打印复印纸，高性价比，新升级"
                  class="android.widget.TextView" clickable="true" bounds="[33,1948][500,1995]" />
            <node index="10b" text="&quot;双面还不透超赞&quot;" class="android.widget.TextView"
                  clickable="true" bounds="[33,2000][300,2030]" />
            <node index="11" text="¥1.38大促价已售1万+件" content-desc="¥1.38大促价已售1万+件"
                  class="android.view.View" clickable="true" bounds="[33,2057][341,2114]" />
            <node index="12" text="回头客7千示例文化用...进店" class="android.view.View"
                  clickable="true" bounds="[33,2125][512,2172]" />
        </node>
    </node>
</hierarchy>"""
    profile = PlatformProfile(platform="douyin", package_name="com.ss.android.ugc.aweme")
    products, notes = ProductParser(profile).parse_list(parse_ui_tree(xml))

    assert notes == []
    assert len(products) == 2
    assert products[0].title == "A4纸喷墨打印机专用草稿纸"
    assert products[0].display_price == 2.9
    assert products[0].sales == 20000
    # 「官方正品」角标不属于店铺名
    assert products[0].shop_name == "兄弟打印机旗舰店"
    assert products[1].title == "A4纸打印复印纸，高性价比，新升级"
    assert products[1].display_price == 1.38
    assert products[1].sales == 10000
    # 合并了「回头客+店名+进店」的描述不能当作店铺名
    assert products[1].shop_name is None

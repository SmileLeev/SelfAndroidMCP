from __future__ import annotations

import pytest

from adapters.taobao import TaobaoAdapter
from adapters.xianyu import XianyuAdapter
from core.device import DeviceController, DeviceError
from tests.helpers import FakeDriver, load_fixture

XIANYU_RESULTS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.idlefish"
          clickable="false" bounds="[0,0][1080,2340]">
        <node index="1" class="android.widget.EditText" clickable="false"
              resource-id="com.taobao.idlefish:id/keyword_text" text="airpods pro3"
              bounds="[161,124][387,176]" />
        <node index="2" text="280" class="android.widget.TextView" clickable="true"
              bounds="[55,1470][155,1525]" />
    </node>
</hierarchy>"""

XIANYU_HOME_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.idlefish"
          clickable="false" bounds="[0,0][1080,2340]" />
</hierarchy>"""


def test_xianyu_resumes_from_manually_searched_results() -> None:
    driver = FakeDriver(XIANYU_RESULTS_XML)
    adapter = XianyuAdapter(DeviceController(driver), sleep=lambda _: None)

    assert adapter.search("airpods pro3") is True
    assert driver.inputs == []


def test_xianyu_search_requires_matching_manual_query() -> None:
    driver = FakeDriver(XIANYU_HOME_XML)
    adapter = XianyuAdapter(DeviceController(driver), sleep=lambda _: None)

    with pytest.raises(DeviceError, match="人工接管"):
        adapter.search("airpods pro3")

MANUAL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="请输入验证码" class="android.widget.TextView"
              clickable="false" bounds="[200,1000][880,1100]" />
    </node>
</hierarchy>"""


POPUP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
    <node index="0" class="android.widget.FrameLayout" package="com.taobao.taobao"
          clickable="false" bounds="[0,0][1080,2400]">
        <node index="0" text="活动弹窗" class="android.widget.TextView"
              clickable="false" bounds="[100,700][980,900]" />
        <node index="1" text="关闭" class="android.widget.TextView"
              clickable="true" bounds="[900,200][1020,300]" />
    </node>
</hierarchy>"""


def make_adapter(xml: str) -> tuple[TaobaoAdapter, FakeDriver]:
    driver = FakeDriver(xml)
    adapter = TaobaoAdapter(DeviceController(driver), sleep=lambda _: None)
    return adapter, driver


def test_launch_and_search() -> None:
    adapter, driver = make_adapter(load_fixture("taobao_list.xml"))

    assert adapter.launch() is True
    assert driver.packages == ["com.taobao.taobao"]

    assert adapter.search("A4打印纸 80g") is True
    assert driver.inputs == ["A4打印纸 80g"]
    assert driver.clicks == [(640, 150), (100, 150)]


@pytest.mark.parametrize(
    "entry_attribute",
    ['content-desc="搜索栏"', 'resource-id="com.taobao.taobao:id/search_bar_wrapper"'],
)
def test_taobao_search_opens_home_or_results_entry(entry_attribute: str) -> None:
    class SearchDriver(FakeDriver):
        def replace_text(self, text: str) -> None:
            self.inputs.append(text)

        def input_text(self, text: str) -> None:
            pytest.fail("search must replace the previous query")

        def click(self, x: int, y: int) -> None:
            super().click(x, y)
            if len(self.clicks) == 1:
                self.xml = """<hierarchy>
                    <node class="android.widget.EditText" clickable="true"
                          bounds="[0,0][200,100]" />
                    <node content-desc="搜索" clickable="true" bounds="[200,0][300,100]" />
                </hierarchy>"""

    driver = SearchDriver(f"""<hierarchy>
        <node content-desc="搜索" clickable="true" bounds="[500,100][600,200]" />
        <node {entry_attribute} clickable="true" bounds="[100,100][500,200]" />
    </hierarchy>""")
    adapter = TaobaoAdapter(DeviceController(driver), sleep=lambda _: None)

    assert adapter.search("A4 打印纸") is True
    assert driver.inputs == ["A4 打印纸"]
    assert driver.clicks == [(300, 150), (100, 50), (250, 50)]


def test_get_product_list_and_open_product() -> None:
    adapter, driver = make_adapter(load_fixture("taobao_list.xml"))

    products = adapter.get_product_list()

    assert len(products) == 2
    assert adapter.open_product(products[0].source_ref) is True
    assert driver.clicks


def test_detail_skus_and_price() -> None:
    adapter, _ = make_adapter(load_fixture("taobao_detail.xml"))

    detail = adapter.get_product_detail()
    assert detail.display_price == 79.9
    assert detail.original_price == 99.9

    skus = adapter.get_skus()
    assert len(skus) == 1
    assert skus[0].attributes == {"规格": "A4", "数量": "2500张"}

    price = adapter.get_actual_price(skus[0])
    assert price.final_price == 79.9
    assert price.verified is True

    with_shipping = adapter.get_actual_price(skus[0], shipping=5.0)
    assert with_shipping.final_price == 84.9

    assert adapter.get_product_link() is not None


def test_scroll_next_detects_change() -> None:
    adapter, _ = make_adapter(load_fixture("taobao_list.xml"))
    assert adapter.scroll_next() is False

    adapter, driver = make_adapter(load_fixture("taobao_list.xml"))
    driver.on_swipe = lambda fake: setattr(
        fake, "xml", load_fixture("taobao_list_page2.xml")
    )
    assert adapter.scroll_next() is True


def test_detects_manual_verification_page() -> None:
    adapter, _ = make_adapter(MANUAL_XML)

    with pytest.raises(DeviceError, match="人工接管"):
        adapter.get_product_list()
    with pytest.raises(DeviceError, match="人工接管"):
        adapter.get_product_detail()


class CountingDriver(FakeDriver):
    def __init__(self, xml: str) -> None:
        super().__init__(xml)
        self.dumps = 0

    def dump_hierarchy(self) -> str:
        self.dumps += 1
        return super().dump_hierarchy()


def test_launch_closes_popup() -> None:
    adapter, driver = make_adapter(POPUP_XML)

    assert adapter.launch() is True

    assert driver.packages == ["com.taobao.taobao"]
    assert driver.clicks == [(960, 250)]


def test_unavailable_app_cannot_collect_from_the_previous_platform() -> None:
    from adapters.ali1688 import Ali1688Adapter

    class TaobaoForeground(FakeDriver):
        def current_package(self) -> str:
            return "com.taobao.taobao"

    driver = TaobaoForeground(load_fixture("taobao_list.xml"))
    adapter = Ali1688Adapter(DeviceController(driver), sleep=lambda _: None)
    with pytest.raises(DeviceError, match="目标 App 未在前台"):
        adapter.launch()
    with pytest.raises(DeviceError, match="目标 App 未在前台"):
        adapter.get_product_list()
    assert not driver.clicks


class AppExitDriver(FakeDriver):
    def current_package(self) -> str | None:
        return "com.example.other"


def test_recover_relaunches_after_app_exit() -> None:
    driver = AppExitDriver(load_fixture("taobao_list.xml"))
    adapter = TaobaoAdapter(DeviceController(driver), sleep=lambda _: None)

    adapter.recover()

    assert driver.packages == ["com.taobao.taobao"]


def test_scroll_next_reuses_cached_tree() -> None:
    driver = CountingDriver(load_fixture("taobao_list.xml"))
    adapter = TaobaoAdapter(
        DeviceController(driver), sleep=lambda _: None
    )

    adapter.get_product_list()
    assert driver.dumps == 1

    assert adapter.scroll_next() is False
    assert driver.dumps == 2

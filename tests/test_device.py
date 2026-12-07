from __future__ import annotations

import pytest

from core.action import Action, ActionType
from core.device import DeviceController, DeviceError
from core.selector import Selector
from tests.helpers import FakeDriver, load_fixture


def make_controller(xml: str) -> tuple[DeviceController, FakeDriver]:
    driver = FakeDriver(xml)
    return DeviceController(driver, sleep=lambda _: None), driver


def test_screen_size_and_scroll_direction() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))

    assert controller.screen_size == (1080, 2400)
    controller.scroll("up")

    assert driver.swipes == [(540, 1920, 540, 960)]


def test_wait_for_found_and_timeout() -> None:
    controller, _ = make_controller(load_fixture("taobao_list.xml"))

    node = controller.wait_for(Selector(text="¥79.9"), timeout=0.1, interval=0)
    assert node is not None
    assert node.text == "¥79.9"

    assert controller.wait_for(Selector(text="不存在的控件"), timeout=0, interval=0) is None


def test_click_missing_node_raises() -> None:
    controller, _ = make_controller(load_fixture("taobao_list.xml"))

    with pytest.raises(DeviceError):
        controller.click_node("n999")


def test_batch_execute_stops_on_error() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))
    tree = controller.get_ui_tree()
    price = tree.find(Selector(text="¥79.9"))
    assert price is not None

    results = controller.batch_execute(
        [
            Action(type=ActionType.CLICK, node_id=price.short_id),
            Action(type=ActionType.INPUT, text="A4"),
            Action(type=ActionType.CLICK, node_id="missing"),
            Action(type=ActionType.BACK),
        ]
    )

    assert [result.ok for result in results] == [True, True, False]
    assert len(results) == 3
    assert driver.inputs == ["A4"]
    assert driver.back_count == 0


def test_diff_marks_page_change() -> None:
    controller, driver = make_controller(load_fixture("taobao_list.xml"))
    controller.get_ui_tree()

    driver.xml = load_fixture("taobao_list.xml").replace("¥79.9", "¥69.9")
    diff = controller.get_ui_diff()

    assert diff.changed is True
    assert diff.changed_nodes

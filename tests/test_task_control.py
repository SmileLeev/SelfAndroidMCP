from __future__ import annotations

import pytest

from core.device import DeviceController
from mcp_server.shopping_tools import tool_specs
from models.result import SearchParams
from models.task import TaskContext, TaskStatus
from services.product_parser import PlatformProfile, ProductParser
from services.search import SearchService
from services.task_control import TaskControl
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository
from tests.helpers import FakeDriver, load_fixture

PROFILE = PlatformProfile(platform="taobao", package_name="com.taobao.taobao")


class PageAdapter:
    """固定列表页适配器，记录读取次数，翻页始终成功。"""

    platform = "taobao"
    profile = PROFILE

    def __init__(self, xml: str) -> None:
        self.device = DeviceController(FakeDriver(xml))
        self.parser = ProductParser(PROFILE)
        self.reads = 0

    def launch(self) -> bool:
        return True

    def search(self, keyword: str) -> bool:
        return True

    def apply_filters(self, filters: dict) -> None:
        return None

    def get_product_list(self) -> list:
        self.reads += 1
        return self.parser.parse_list(self.device.get_ui_tree())[0]

    def scroll_next(self) -> bool:
        return True

    def back_to_list(self) -> None:
        return None


class InterruptingTasks(TaskRepository):
    """第一页保存后立即请求暂停或取消，用于验证页边界检查。"""

    def __init__(self, database: Database, control: TaskControl, target: TaskStatus) -> None:
        super().__init__(database)
        self.control = control
        self.target = target
        self.fired = False

    def save(self, context: TaskContext) -> None:
        super().save(context)
        if self.fired or context.status is not TaskStatus.COLLECTING or context.page < 1:
            return
        self.fired = True
        if self.target is TaskStatus.PAUSED:
            self.control.request_pause(context.task_id)
        else:
            self.control.request_cancel(context.task_id)


def _service(
    database: Database, adapter: PageAdapter, tasks: TaskRepository, control: TaskControl
) -> SearchService:
    return SearchService(
        adapters={"taobao": adapter},  # type: ignore[dict-item]
        repository=ProductRepository(database),
        task_repository=tasks,
        sleep=lambda _: None,
        page_interval=0,
        max_pages=2,
        control=control,
    )


def _search(service: SearchService) -> dict:
    result = service.search(
        SearchParams(
            platforms=["taobao"], keyword="A4打印纸", limit=10, verify_sku=False
        )
    )
    return result.model_dump(mode="json")


def test_pause_stops_after_page_and_resume_completes() -> None:
    database = Database(":memory:")
    control = TaskControl()
    tasks = InterruptingTasks(database, control, TaskStatus.PAUSED)
    adapter = PageAdapter(load_fixture("taobao_list.xml"))
    service = _service(database, adapter, tasks, control)

    result = _search(service)

    assert result["stats"][0]["status"] == "paused"
    assert adapter.reads == 1
    context = tasks.list_all()[0]
    assert context.status is TaskStatus.PAUSED
    assert context.page == 1
    assert len(context.collected_ids) == 2

    resumed = service.resume(context.task_id)

    assert resumed.stats[0].status == "completed"
    assert len(resumed.products) == 2
    assert tasks.load(context.task_id).status is TaskStatus.COMPLETED


def test_resumed_search_reports_the_pages_scanned_before_the_pause() -> None:
    """续采后的页数要包含暂停前读过的页，进度与覆盖信息保持一致。"""
    class PauseOnSecondPage(TaskRepository):
        def __init__(self, database: Database, control: TaskControl) -> None:
            super().__init__(database)
            self.control = control
            self.fired = False

        def save(self, context: TaskContext) -> None:
            super().save(context)
            if self.fired or context.status is not TaskStatus.COLLECTING or context.page < 2:
                return
            self.fired = True
            self.control.request_pause(context.task_id)

    database = Database(":memory:")
    control = TaskControl()
    tasks = PauseOnSecondPage(database, control)
    adapter = PageAdapter(load_fixture("taobao_list.xml"))
    service = _service(database, adapter, tasks, control)

    first = service.search(
        SearchParams(platforms=["taobao"], keyword="A4打印纸", limit=10, verify_sku=False)
    )
    assert first.stats[0].status == "paused"
    context = tasks.list_all()[0]
    assert context.page == 2

    resumed = service.resume(context.task_id)

    assert resumed.stats[0].status == "completed"
    # 暂停前已读完第 1 页，续采读了第 2 页，统计应报 2 页而不是 1 页。
    assert resumed.stats[0].pages == 2


def test_paused_purchase_candidates_point_to_resume() -> None:
    from models.recommendation import PurchaseRequirements
    from tests.test_search_service import FakeAdapter

    database = Database(":memory:")
    control = TaskControl()
    tasks = TaskRepository(database)
    adapter = FakeAdapter(load_fixture("taobao_list.xml"))
    reads = []

    def read_offer():
        reads.append(1)
        control.request_pause(tasks.list_all()[0].task_id)
        return adapter.get_purchase_detail(), adapter.get_purchase_skus()

    adapter.read_purchase_offer = read_offer
    service = SearchService(
        adapters={"taobao": adapter},  # type: ignore[dict-item]
        repository=ProductRepository(database),
        task_repository=tasks,
        sleep=lambda _: None,
        page_interval=0,
        control=control,
    )

    result = service.search(
        SearchParams(
            platforms=["taobao"],
            keyword="A4打印纸",
            purchase=PurchaseRequirements(region="测试地区", scan_limit=2),
        )
    )

    assert result.stats[0].status == "paused"
    assert len(reads) == 1
    assert result.purchase is not None
    assert result.purchase.coverage["taobao"].stop_reason == "paused"
    interrupted = [
        item for item in result.purchase.pending
        if item.verification_stage == "interrupted"
    ]
    assert len(interrupted) == 1
    assert "resumeSearch" in interrupted[0].next_action
    assert "重新检索" in interrupted[0].next_action
    assert "verifyPrice" not in interrupted[0].next_action
    assert "继续采集其余商品" in interrupted[0].next_action


def test_cancel_is_terminal_and_blocks_resume() -> None:
    database = Database(":memory:")
    control = TaskControl()
    tasks = InterruptingTasks(database, control, TaskStatus.CANCELLED)
    adapter = PageAdapter(load_fixture("taobao_list.xml"))
    service = _service(database, adapter, tasks, control)

    result = _search(service)

    assert result["stats"][0]["status"] == "cancelled"
    context = tasks.list_all()[0]
    assert context.status is TaskStatus.CANCELLED
    with pytest.raises(ValueError):
        service.resume(context.task_id)


def test_task_tools_pause_progress_resume_and_cancel() -> None:
    database = Database(":memory:")
    control = TaskControl()
    tasks = TaskRepository(database)
    adapter = PageAdapter(load_fixture("taobao_list.xml"))
    service = _service(database, adapter, tasks, control)
    handlers = {
        tool["name"]: tool["handler"]
        for tool in tool_specs(lambda: service, lambda: None)
    }

    context = TaskContext(
        platform="taobao",
        keyword="A4打印纸",
        status=TaskStatus.COLLECTING,
        page=2,
        collected_ids=["a", "b"],
        params=SearchParams(
            platforms=["taobao"], keyword="A4打印纸", limit=10, verify_sku=False
        ).model_dump(mode="json"),
    )
    tasks.save(context)

    progress = handlers["getTaskProgress"]({"taskId": context.task_id})
    assert progress["status"] == "collecting"
    assert progress["page"] == 2
    assert progress["collected"] == 2

    paused = handlers["pauseTask"]({"taskId": context.task_id})
    assert paused["status"] == "paused"
    assert control.is_paused(context.task_id) is True

    resumed = handlers["resumeSearch"]({"taskId": context.task_id})
    assert resumed["stats"][0]["status"] == "completed"
    assert handlers["getTaskProgress"]({"taskId": context.task_id})["status"] == "completed"

    with pytest.raises(ValueError):
        handlers["cancelTask"]({"taskId": context.task_id})

    second = TaskContext(platform="taobao", keyword="A4打印纸", status=TaskStatus.SEARCHING)
    tasks.save(second)
    cancelled = handlers["cancelTask"]({"taskId": second.task_id})
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValueError):
        handlers["pauseTask"]({"taskId": second.task_id})
    with pytest.raises(ValueError):
        handlers["resumeSearch"]({"taskId": second.task_id})

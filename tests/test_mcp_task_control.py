from __future__ import annotations

import io
import json
import threading

from core.device import DeviceController
from mcp_server.server import McpServer
from mcp_server.shopping_tools import tool_specs
from services.product_parser import PlatformProfile, ProductParser
from services.search import SearchService
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository
from tests.helpers import FakeDriver, load_fixture

PROFILE = PlatformProfile(platform="taobao", package_name="com.taobao.taobao")


class GatedAdapter:
    """假设备：读到第二页时阻塞，便于在采集过程中调用任务控制工具。"""

    platform = "taobao"
    profile = PROFILE

    def __init__(self) -> None:
        self.driver = FakeDriver(load_fixture("taobao_list.xml"))
        self.device = DeviceController(self.driver)
        self.parser = ProductParser(PROFILE)
        self.page_reads = 0
        self.pages = 2
        self.blocking = True
        self.reached_second_page = threading.Event()
        self.release = threading.Event()

    def launch(self) -> bool:
        return True

    def search(self, keyword: str) -> bool:
        return True

    def apply_filters(self, filters: dict) -> None:
        return None

    def get_product_list(self) -> list:
        self.page_reads += 1
        if self.blocking and self.page_reads == 2:
            self.reached_second_page.set()
            if not self.release.wait(5):
                raise RuntimeError("test gate timeout")
        return self.parser.parse_list(self.device.get_ui_tree(refresh=True))[0]

    def scroll_next(self) -> bool:
        return self.page_reads < self.pages

    def recover(self) -> None:
        return None

    def back_to_list(self) -> None:
        return None


def _make_server(
    adapter: GatedAdapter,
) -> tuple[McpServer, SearchService, TaskRepository]:
    database = Database(":memory:")
    service = SearchService(
        adapters={"taobao": adapter},  # type: ignore[dict-item]
        repository=ProductRepository(database),
        task_repository=TaskRepository(database),
        sleep=lambda _: None,
        page_interval=0,
    )
    specs = tool_specs(lambda: service, lambda: None)
    return McpServer(specs), service, service.tasks  # type: ignore[return-value]


def _call(server: McpServer, name: str, arguments: dict, message_id: int) -> dict:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": message_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    assert response["result"]["isError"] is False, payload
    return payload


def _run_search_in_thread(server: McpServer, keyword: str) -> tuple[threading.Thread, dict]:
    holder: dict = {}

    def run() -> None:
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 900,
                "method": "tools/call",
                "params": {
                    "name": "searchProducts",
                    "arguments": {
                        "platforms": ["taobao"],
                        "keyword": keyword,
                        "limit": 4,
                        "verify_sku": False,
                    },
                },
            }
        )
        holder["response"] = response

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, holder


def test_pause_progress_resume_and_cancel_over_tools() -> None:
    adapter = GatedAdapter()
    server, _, tasks = _make_server(adapter)

    thread, holder = _run_search_in_thread(server, "A4打印纸")
    assert adapter.reached_second_page.wait(5)
    task_id = tasks.list_all()[0].task_id

    paused = _call(server, "pauseTask", {"taskId": task_id}, 2)
    assert paused["status"] == "paused"
    assert paused["resumable"] is True

    adapter.release.set()
    thread.join(5)
    assert not thread.is_alive()
    search_payload = json.loads(holder["response"]["result"]["content"][0]["text"])
    assert search_payload["stats"][0]["status"] == "paused"
    assert search_payload["stats"][0]["task_id"] == task_id

    progress = _call(server, "getTaskProgress", {"taskId": task_id}, 3)
    assert progress["status"] == "paused"
    assert progress["collected"] == 2
    assert "resumeSearch" in progress["hint"]

    adapter.blocking = False
    adapter.page_reads = 0
    resumed = _call(server, "resumeSearch", {"taskId": task_id}, 4)
    assert resumed["stats"][0]["status"] == "completed"
    assert len(resumed["products"]) == 2

    adapter.page_reads = 0
    adapter.blocking = True
    adapter.reached_second_page.clear()
    adapter.release.clear()
    thread, holder = _run_search_in_thread(server, "A4打印纸2")
    assert adapter.reached_second_page.wait(5)
    cancel_id = tasks.list_all()[0].task_id

    cancelled = _call(server, "cancelTask", {"taskId": cancel_id}, 5)
    assert cancelled["status"] == "cancelled"
    assert cancelled["resumable"] is False

    adapter.release.set()
    thread.join(5)
    assert not thread.is_alive()
    cancel_payload = json.loads(holder["response"]["result"]["content"][0]["text"])
    assert cancel_payload["stats"][0]["status"] == "cancelled"

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "resumeSearch", "arguments": {"taskId": cancel_id}},
        }
    )
    assert response["result"]["isError"] is True
    assert "cancelled" in response["result"]["content"][0]["text"]


def test_stdio_jsonl_exposes_task_control_tools() -> None:
    adapter = GatedAdapter()
    server, _, _ = _make_server(adapter)

    stdin = io.StringIO(
        "\n".join(
            [
                json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
                ),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            ]
        )
        + "\n"
    )
    stdout = io.StringIO()
    server.serve(stdin, stdout)

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line]
    names = {tool["name"] for tool in responses[1]["result"]["tools"]}
    assert {"pauseTask", "cancelTask", "getTaskProgress", "getTokenStats"} <= names

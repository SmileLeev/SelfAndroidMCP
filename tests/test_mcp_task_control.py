from __future__ import annotations

import io
import json
import threading
import time
from queue import Queue
from typing import TextIO, cast

import pytest

from mcp_server.server import McpServer
from mcp_server.shopping_tools import tool_specs
from services.search import SearchService
from storage.database import Database
from storage.repository import ProductRepository, TaskRepository
from tests.helpers import load_fixture
from tests.test_search_service import FakeAdapter


class GatedAdapter(FakeAdapter):
    """第二页读取被阻塞，便于在检索运行中触发暂停或取消。"""

    def __init__(self) -> None:
        super().__init__(load_fixture("taobao_list.xml"))
        self.reads = 0
        self.blocked = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def scroll_next(self) -> bool:
        return True

    def get_product_list(self) -> list:
        self.reads += 1
        if self.reads == 2 and not self.blocked:
            self.blocked = True
            self.entered.set()
            if not self.release.wait(5):
                raise RuntimeError("gate timeout")
        return super().get_product_list()


def _make_server(adapter: FakeAdapter) -> tuple[McpServer, TaskRepository]:
    database = Database(":memory:")
    tasks = TaskRepository(database)
    service = SearchService(
        adapters={"taobao": adapter},  # type: ignore[dict-item]
        repository=ProductRepository(database),
        task_repository=tasks,
        sleep=lambda _: None,
        page_interval=0,
        max_pages=3,
    )
    return McpServer(tool_specs(lambda: service, lambda: None)), tasks


def _call(server: McpServer, name: str, arguments: dict) -> dict:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert "result" in response, response
    return response["result"]


def _payload(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


def _wait_task_id(tasks: TaskRepository) -> str:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        saved = tasks.list_all()
        if saved:
            return saved[0].task_id
        time.sleep(0.01)
    raise AssertionError("task not persisted")


def _start_search(server: McpServer, adapter: GatedAdapter) -> tuple[threading.Thread, dict]:
    outcome: dict = {}

    def run() -> None:
        outcome["result"] = _call(
            server,
            "searchProducts",
            {"platforms": ["taobao"], "keyword": "A4打印纸", "limit": 10},
        )

    worker = threading.Thread(target=run)
    worker.start()
    assert adapter.entered.wait(5)
    return worker, outcome


def test_pause_progress_and_resume_round_trip() -> None:
    adapter = GatedAdapter()
    server, tasks = _make_server(adapter)
    worker, outcome = _start_search(server, adapter)
    try:
        task_id = _wait_task_id(tasks)

        paused = _payload(_call(server, "pauseTask", {"taskId": task_id}))
        assert paused["status"] == "paused"

        adapter.release.set()
        worker.join(5)
        assert not worker.is_alive()

        first = _payload(outcome["result"])
        assert first["stats"][0]["status"] == "paused"

        progress = _payload(_call(server, "getTaskProgress", {"taskId": task_id}))
        assert progress["status"] == "paused"
        assert progress["resumable"] is True
        assert "resumeSearch" in progress["hint"]

        resumed = _call(server, "resumeSearch", {"taskId": task_id})
        assert resumed["isError"] is False
        payload = _payload(resumed)
        assert payload["stats"][0]["status"] == "completed"
        assert payload["stats"][0]["perception"] == {"accessibility": 2}
    finally:
        adapter.release.set()
        worker.join(5)


def test_cancel_blocks_further_resume() -> None:
    adapter = GatedAdapter()
    server, tasks = _make_server(adapter)
    worker, outcome = _start_search(server, adapter)
    try:
        task_id = _wait_task_id(tasks)

        cancelled = _payload(_call(server, "cancelTask", {"taskId": task_id}))
        assert cancelled["status"] == "cancelled"

        adapter.release.set()
        worker.join(5)
        assert not worker.is_alive()

        first = _payload(outcome["result"])
        assert first["stats"][0]["status"] == "cancelled"

        resumed = _call(server, "resumeSearch", {"taskId": task_id})
        assert resumed["isError"] is True
        assert "cancelled" in resumed["content"][0]["text"]
    finally:
        adapter.release.set()
        worker.join(5)


def test_stdio_jsonl_exposes_task_control_tools() -> None:
    adapter = GatedAdapter()
    server, _ = _make_server(adapter)
    stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n")
    stdout = io.StringIO()

    server.serve(stdin, stdout)

    listing = json.loads(stdout.getvalue().splitlines()[0])["result"]["tools"]
    names = {tool["name"] for tool in listing}
    assert {
        "searchProducts",
        "resumeSearch",
        "pauseTask",
        "cancelTask",
        "getTaskProgress",
        "getTokenStats",
    } <= names


@pytest.mark.parametrize(
    ("command", "expected"), [("pauseTask", "paused"), ("cancelTask", "cancelled")]
)
@pytest.mark.parametrize("purchase_mode", [False, True])
def test_stdio_controls_running_search(command: str, expected: str, purchase_mode: bool) -> None:
    adapter = GatedAdapter()
    server, _ = _make_server(adapter)
    requests: Queue[str | None] = Queue()
    responses: Queue[dict] = Queue()

    class Output:
        def write(self, line: str) -> None:
            responses.put(json.loads(line))

        def flush(self) -> None:
            pass

    def send(message_id: int, name: str, **arguments: object) -> None:
        requests.put(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": message_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            )
        )

    def receive(message_id: int) -> dict:
        response = responses.get(timeout=5)
        assert response["id"] == message_id
        assert not response["result"]["isError"], response
        return _payload(response["result"])

    stdin = cast(TextIO, iter(requests.get, None))
    worker = threading.Thread(target=server.serve, args=(stdin, cast(TextIO, Output())))
    worker.start()
    try:
        purchase_args = {"purchase": {"scan_limit": 10}} if purchase_mode else {}
        send(
            1, "searchProducts", platforms=["taobao"], keyword="A4打印纸", limit=10, **purchase_args
        )
        assert adapter.entered.wait(5)
        if purchase_mode:
            send(
                7, "verifyPrice", platform="taobao",
                productUrl="https://outside.example/item", purchase={},
            )
        send(2, "listTasks")
        (task,) = receive(2)["tasks"]
        assert task["status"] == "collecting"
        send(3, "getTaskProgress", taskId=task["taskId"])
        assert receive(3)["page"] == 1
        send(4, command, taskId=task["taskId"])
        assert receive(4)["status"] == expected
        adapter.release.set()
        result = receive(1)
        assert result["stats"][0]["status"] == expected
        if purchase_mode:
            assert result["purchase"]["coverage"]["taobao"]["stop_reason"] == expected
            queued = responses.get(timeout=5)
            assert queued["id"] == 7 and queued["result"]["isError"]
            assert "标准商品链接" in queued["result"]["content"][0]["text"]
        send(5, "getTaskProgress", taskId=task["taskId"])
        assert receive(5)["status"] == expected
        if expected == "paused":
            send(6, "resumeSearch", taskId=task["taskId"])
            resumed = receive(6)
            assert resumed["stats"][0]["status"] == "completed"
            if purchase_mode:
                assert "purchase" in resumed
        else:
            send(6, "resumeSearch", taskId=task["taskId"])
            response = responses.get(timeout=5)
            assert response["id"] == 6 and response["result"]["isError"]
            assert "cancelled" in response["result"]["content"][0]["text"]
    finally:
        adapter.release.set()
        requests.put(None)
        worker.join(5)
        assert not worker.is_alive()

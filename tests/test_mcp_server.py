from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from core.config import Config, LoggingConfig, SearchConfig
from core.device import DeviceController
from core.token_stats import estimate_tokens
from mcp_server.server import McpServer, build_server, configure_logging
from mcp_server.shopping_tools import build_service, tool_specs
from models.result import SearchResult
from models.task import TaskContext, TaskStatus
from storage.database import Database
from storage.repository import TaskRepository
from tests.helpers import FakeDriver


def _tools() -> list[dict]:
    def echo(arguments: dict) -> dict:
        return {"echo": arguments.get("text", "")}

    def fail(_: dict) -> dict:
        raise RuntimeError("boom")

    return [
        {
            "name": "echo",
            "description": "echo text",
            "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
            "handler": echo,
        },
        {
            "name": "fail",
            "description": "always fails",
            "inputSchema": {"type": "object", "properties": {}},
            "handler": fail,
        },
    ]


def test_initialize_and_tools_list() -> None:
    server = McpServer(_tools())

    init = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        }
    )
    assert init["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert init["result"]["serverInfo"]["name"] == "shopping-agent"

    listing = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [tool["name"] for tool in listing["result"]["tools"]] == [
        "echo",
        "fail",
        "getTokenStats",
    ]


def test_tool_call_success_and_error() -> None:
    server = McpServer(_tools())

    ok = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "echo", "arguments": {"text": "hi"}},
        }
    )
    payload = json.loads(ok["result"]["content"][0]["text"])
    assert payload == {"echo": "hi"}
    assert ok["result"]["isError"] is False

    failed = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "fail", "arguments": {}},
        }
    )
    assert failed["result"]["isError"] is True
    assert "boom" in failed["result"]["content"][0]["text"]


def test_unknown_method_and_notification() -> None:
    server = McpServer(_tools())

    unknown = server.handle({"jsonrpc": "2.0", "id": 1, "method": "unknown"})
    assert unknown["error"]["code"] == -32601

    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_token_estimate_and_stats() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好") == 2
    assert estimate_tokens("abcd") == 1

    server = McpServer(_tools())
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "echo", "arguments": {"text": "你好"}},
        }
    )

    tokens = response["result"]["_meta"]["estimatedTokens"]
    assert tokens >= 2
    snapshot = server.token_stats.snapshot()
    assert snapshot["calls"] == 1
    assert snapshot["tools"]["echo"] == {"calls": 1, "tokens": tokens}


def test_serve_json_lines() -> None:
    server = McpServer(_tools())
    stdin = io.StringIO(
        "\n".join(
            [
                json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
                ),
                "{bad json",
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            ]
        )
        + "\n"
    )
    stdout = io.StringIO()

    server.serve(stdin, stdout)

    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line]
    assert len(lines) == 3
    assert lines[1]["error"]["code"] == -32700
    assert "tools" in lines[2]["result"]


def test_default_server_registers_all_tools() -> None:
    server = build_server(Config())

    listing = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {tool["name"] for tool in listing["result"]["tools"]}

    assert {
        "listDevices",
        "getUiTree",
        "batchExecute",
        "searchProducts",
        "compareProducts",
        "pauseTask",
        "cancelTask",
        "getTaskProgress",
        "getTokenStats",
    } <= names
    assert len(names) == 22


def test_get_token_stats_tool_reports_per_tool_usage() -> None:
    server = McpServer(_tools())
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "echo", "arguments": {"text": "你好"}},
        }
    )

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "getTokenStats", "arguments": {}},
        }
    )

    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["calls"] >= 1
    assert payload["tools"]["echo"]["calls"] == 1


def test_get_task_progress_includes_resume_hint() -> None:
    database = Database(":memory:")
    tasks = TaskRepository(database)
    context = TaskContext(
        platform="taobao", keyword="A4打印纸", status=TaskStatus.MANUAL_REQUIRED, page=2
    )
    tasks.save(context)
    service = SimpleNamespace(tasks=tasks)
    specs = {spec["name"]: spec for spec in tool_specs(lambda: service, lambda: None)}

    payload = specs["getTaskProgress"]["handler"]({"taskId": context.task_id})

    assert payload["status"] == "manual_required"
    assert payload["resumable"] is True
    assert "resumeSearch" in payload["hint"]
    assert payload["page"] == 2


def test_resume_search_tool_delegates_to_service() -> None:
    class FakeService:
        def __init__(self) -> None:
            self.resumed: list[str] = []

        def resume(self, task_id: str) -> SearchResult:
            self.resumed.append(task_id)
            return SearchResult(keyword="A4打印纸", platforms=["taobao"])

    service = FakeService()
    specs = {spec["name"]: spec for spec in tool_specs(lambda: service, lambda: None)}

    result = specs["resumeSearch"]["handler"]({"taskId": "task-1"})

    assert service.resumed == ["task-1"]
    assert result["keyword"] == "A4打印纸"

    with pytest.raises(ValueError):
        specs["resumeSearch"]["handler"]({})


def test_search_tool_applies_config_defaults_and_options() -> None:
    class FakeService:
        def __init__(self) -> None:
            self.params = []

        def search(self, params):
            self.params.append(params)
            return SearchResult(keyword=params.keyword, platforms=params.platforms)

    service = FakeService()
    specs = {
        spec["name"]: spec
        for spec in tool_specs(
            lambda: service,
            lambda: None,
            SearchConfig(limit=7, verify_sku=False, verify_limit=3),
        )
    }

    specs["searchProducts"]["handler"]({"platforms": ["taobao"], "keyword": "A4纸"})
    first = service.params[0]
    assert first.limit == 7
    assert first.verify_sku is False
    assert first.verify_limit == 3

    specs["searchProducts"]["handler"](
        {
            "platforms": ["taobao"],
            "keyword": "A4纸",
            "options": {"limit": 2, "verify_sku": True},
        }
    )
    second = service.params[1]
    assert second.limit == 2
    assert second.verify_sku is True
    assert second.verify_limit == 3


def test_build_service_wires_pipeline_only_when_enabled() -> None:
    controller = DeviceController(FakeDriver("<hierarchy />"))
    disabled = build_service(
        Config(storage={"database": ":memory:"}, platforms={"enabled": ["taobao"]}),
        controller,
    )
    assert disabled.adapters["taobao"].perception is None

    enabled = build_service(
        Config(
            storage={"database": ":memory:"},
            platforms={"enabled": ["taobao"]},
            perception={"enabled": True, "ocr_lang": "ch"},
        ),
        controller,
    )
    assert enabled.adapters["taobao"].perception is not None


def test_configure_logging_writes_file(tmp_path) -> None:
    import logging

    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    try:
        config = Config(
            logging=LoggingConfig(level="INFO", file=str(tmp_path / "logs" / "test.log"))
        )
        configure_logging(config, stream=io.StringIO())
        logging.getLogger("test.logging").info("hello file log")

        content = (tmp_path / "logs" / "test.log").read_text("utf-8")
        assert "hello file log" in content
    finally:
        for handler in list(root.handlers):
            handler.close()
        root.handlers = original_handlers
        root.setLevel(original_level)

from __future__ import annotations

import io
import json

from core.config import Config
from mcp_server.server import McpServer, build_server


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
    assert [tool["name"] for tool in listing["result"]["tools"]] == ["echo", "fail"]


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
    } <= names
    assert len(names) == 17

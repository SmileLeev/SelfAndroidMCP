from __future__ import annotations

import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from typing import Any, TextIO

from core.config import Config, load_config
from core.token_stats import TokenStats
from mcp_server.shopping_tools import build_tools

PROTOCOL_VERSION = "2024-11-05"
logger = logging.getLogger(__name__)
_TASK_CONTROL_TOOLS = {"listTasks", "getTaskProgress", "pauseTask", "cancelTask"}


def _error(message_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def _result(message_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


class McpServer:
    """最小 MCP stdio 服务：initialize / tools.list / tools.call。"""

    def __init__(
        self,
        tools: list[dict],
        name: str = "shopping-agent",
        version: str = "0.1.0",
    ) -> None:
        self.name = name
        self.version = version
        self._tools = {tool["name"]: tool for tool in tools}
        self.token_stats = TokenStats()
        self._tools["getTokenStats"] = {
            "name": "getTokenStats",
            "description": "返回本次会话按 MCP 工具累计的输出 Token 估算，用于本地观测与对照实验",
            "inputSchema": {"type": "object", "properties": {}},
            "handler": lambda _: self.token_stats.snapshot(),
        }

    def handle(self, message: Any) -> dict | None:
        if not isinstance(message, dict):
            return _error(None, -32600, "invalid request")
        if message.get("jsonrpc") != "2.0":
            return _error(message.get("id"), -32600, "invalid jsonrpc version")

        method = message.get("method")
        if not isinstance(method, str):
            return _error(message.get("id"), -32600, "method is required")

        message_id = message.get("id")
        if message_id is None:
            # 通知消息无需响应
            return None

        if method == "initialize":
            params = message.get("params") or {}
            return _result(
                message_id,
                {
                    "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )

        if method in {"ping", "notifications/initialized", "initialized"}:
            return _result(message_id, {})

        if method == "tools/list":
            return _result(
                message_id,
                {
                    "tools": [
                        {
                            "name": tool["name"],
                            "description": tool["description"],
                            "inputSchema": tool["inputSchema"],
                        }
                        for tool in self._tools.values()
                    ]
                },
            )

        if method == "tools/call":
            return self._call_tool(message_id, message.get("params") or {})

        return _error(message_id, -32601, f"method not found: {method}")

    def _call_tool(self, message_id: Any, params: Any) -> dict:
        if not isinstance(params, dict):
            return _error(message_id, -32602, "params must be an object")
        name = params.get("name")
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return _error(message_id, -32602, f"unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(message_id, -32602, "arguments must be an object")
        try:
            payload = tool["handler"](arguments)
            text = json.dumps(payload, ensure_ascii=False, default=str)
            tokens = self.token_stats.record(str(name), text)
            return _result(
                message_id,
                {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                    "_meta": {"estimatedTokens": tokens},
                },
            )
        except Exception as exc:  # noqa: BLE001 - 工具错误通过 isError 返回给调用方
            logger.warning("tool %s failed: %s", name, exc)
            text = str(exc)
            tokens = self.token_stats.record(str(name), text)
            return _result(
                message_id,
                {
                    "content": [{"type": "text", "text": text}],
                    "isError": True,
                    "_meta": {"estimatedTokens": tokens},
                },
            )

    def serve(self, stdin: TextIO, stdout: TextIO) -> None:
        output_lock = Lock()

        def write(response: dict | None) -> None:
            if response is not None:
                with output_lock:
                    stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                    stdout.flush()

        def dispatch(message: Any) -> None:
            write(self.handle(message))

        # Serialize device operations while the reader handles task controls.
        with ThreadPoolExecutor(max_workers=1) as worker:
            for line in stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError as exc:
                    write(_error(None, -32700, f"parse error: {exc}"))
                    continue
                if isinstance(message, dict) and message.get("method") == "tools/call":
                    params = message.get("params")
                    name = params.get("name") if isinstance(params, dict) else None
                    if isinstance(name, str) and name not in _TASK_CONTROL_TOOLS:
                        worker.submit(dispatch, message)
                        continue
                dispatch(message)


def build_server(config: Config | None = None) -> McpServer:
    from mcp_server.device_tools import build_controller

    active = config or load_config()

    def controller_factory():
        return build_controller(
            driver=active.device.driver,
            serial=active.device.serial,
            reconnect_attempts=active.device.reconnect_attempts,
            read_only=active.safety.read_only,
        )

    return McpServer(build_tools(active, controller_factory))


def configure_logging(config: Config, stream: TextIO | None = None) -> None:
    """同时输出到 stderr 与可选的滚动日志文件，便于任务失败后排查。"""
    handlers: list[logging.Handler] = [
        logging.StreamHandler(stream if stream is not None else sys.stderr)
    ]
    if config.logging.file:
        path = Path(config.logging.file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
        )
    logging.basicConfig(
        level=getattr(logging, config.logging.level.upper(), logging.INFO),
        handlers=handlers,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shopping Agent MCP Server")
    parser.add_argument("--config", default=None, help="配置文件路径")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    configure_logging(config)
    server = build_server(config)
    server.serve(sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

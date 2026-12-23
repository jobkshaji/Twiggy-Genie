"""Thin MCP client: the agent (and eval/smoke) talk to Twiggy only through MCP tools."""
from __future__ import annotations

import json
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


_TOOL_PREFIX = re.compile(r"^Error executing tool [\w.-]+:\s*", re.I)


def _clean_error(text: str) -> str:
    """Drop the MCP tool wrapper ("Error executing tool add_to_cart: ...")."""
    return _TOOL_PREFIX.sub("", (text or "").strip())


@dataclass
class ToolCallResult:
    ok: bool
    data: Any = None
    error: str | None = None
    text: str = ""


class McpToolClient:
    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self.session: ClientSession | None = None

    @classmethod
    async def connect(cls, base_url: str, token: str) -> "McpToolClient":
        self = cls()
        http_client = await self._stack.enter_async_context(
            httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=90.0)
        )
        streams = await self._stack.enter_async_context(
            streamable_http_client(f"{base_url.rstrip('/')}/mcp", http_client=http_client)
        )
        read_stream, write_stream = streams[0], streams[1]
        self.session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
        await self.session.initialize()
        return self

    async def list_tools(self) -> list[Any]:
        assert self.session is not None
        result = await self.session.list_tools()
        return list(result.tools)

    async def call(self, name: str, args: dict[str, Any] | None = None) -> ToolCallResult:
        assert self.session is not None
        try:
            res: Any = await self.session.call_tool(name, args or {})
        except Exception as exc:  # transport/protocol error
            msg = _clean_error(str(exc))
            return ToolCallResult(ok=False, error=msg, text=msg)
        text = ""
        content = getattr(res, "content", None) or []
        parts = []
        for c in content:
            if getattr(c, "type", None) == "text":
                parts.append(getattr(c, "text", "") or "")
        text = "\n".join(parts)
        if getattr(res, "is_error", False):
            err = _clean_error(text) or "Tool error"
            return ToolCallResult(ok=False, error=err, text=text)
        data = getattr(res, "structured_content", None)
        if data is None:
            try:
                data = json.loads(text)
            except Exception:
                data = None
        return ToolCallResult(ok=True, data=data, text=text)

    async def close(self) -> None:
        try:
            await self._stack.aclose()
        except Exception:
            pass

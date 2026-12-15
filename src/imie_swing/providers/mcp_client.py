"""MCP stdio client (sync facade over the official MCP Python SDK).

Speaks the real Model Context Protocol to a locally spawned MCP server process
(e.g. `iran-bourse-mcp serve`), discovers tools dynamically (tools/list), and calls
tools with their actual schemas. Works with MCP SDK 1.x and 2.x attribute naming.

Nothing in this module knows anything about trading or analytics: it is a pure
transport with timestamps and error capture.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any


def _attr(obj: Any, *names: str, default=None):
    """Read the first present attribute across SDK versions (camelCase vs snake_case)."""
    for n in names:
        if hasattr(obj, n):
            v = getattr(obj, n)
            if v is not None:
                return v
        if isinstance(obj, dict) and n in obj:
            return obj[n]
    return default


@dataclass
class ToolCallResult:
    ok: bool
    tool: str
    arguments: dict
    payload: Any                      # parsed JSON (or raw text if not JSON)
    raw_text: str | None
    error: str | None
    request_timestamp: str
    received_timestamp: str
    latency_ms: int
    server_name: str | None = None
    server_version: str | None = None
    meta: dict = field(default_factory=dict)


class McpClientError(RuntimeError):
    pass


class McpClient:
    """Persistent stdio MCP client. Use as context manager or call .start()/.close()."""

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        default_timeout_s: float = 30.0,
    ):
        self.command = command
        self.args = list(args or [])
        self.extra_env = dict(env or {})
        self.cwd = cwd
        self.default_timeout_s = default_timeout_s
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stack: contextlib.AsyncExitStack | None = None
        self._session = None
        self._call_lock = threading.Lock()
        self._last_call_monotonic: float = 0.0
        self.server_name: str | None = None
        self.server_version: str | None = None
        self.started = False
        self.start_error: str | None = None

    # ------------------------------------------------------------------ lifecycle
    def _thread_main(self) -> None:
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def start(self, timeout: float = 30.0) -> "McpClient":
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._thread_main, daemon=True, name="mcp-client-loop")
        self._thread.start()

        env = dict(os.environ)
        env.update(self.extra_env)

        async def _connect():
            params = StdioServerParameters(command=self.command, args=self.args, env=env, cwd=self.cwd)
            self._stack = contextlib.AsyncExitStack()
            read, write = await self._stack.enter_async_context(stdio_client(params))
            self._session = await self._stack.enter_async_context(ClientSession(read, write))
            init = await self._session.initialize()
            info = _attr(init, "server_info", "serverInfo")
            self.server_name = _attr(info, "name") if info is not None else None
            self.server_version = _attr(info, "version") if info is not None else None
            return True

        try:
            fut = asyncio.run_coroutine_threadsafe(_connect(), self._loop)
            fut.result(timeout=timeout)
            self.started = True
            self.start_error = None
        except Exception as exc:  # noqa: BLE001 - surfaced as structured error
            self.start_error = f"{type(exc).__name__}: {exc}"
            raise McpClientError(self.start_error) from exc
        return self

    def close(self) -> None:
        if not self.started or self._loop is None:
            return
        try:
            async def _close():
                if self._stack is not None:
                    await self._stack.aclose()
            fut = asyncio.run_coroutine_threadsafe(_close(), self._loop)
            fut.result(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:  # noqa: BLE001
            pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.started = False

    def __enter__(self) -> "McpClient":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ operations
    def list_tools(self, timeout: float = 20.0) -> list[dict]:
        """Dynamic tool discovery. Returns plain dicts: name, description, input_schema, required."""
        if not self.started:
            raise McpClientError(self.start_error or "client not started")

        async def _list():
            res = await self._session.list_tools()
            out = []
            for t in res.tools:
                schema = _attr(t, "input_schema", "inputSchema", default={}) or {}
                out.append({
                    "name": _attr(t, "name"),
                    "title": _attr(t, "title"),
                    "description": _attr(t, "description") or "",
                    "input_schema": schema,
                    "required": list(schema.get("required", []) or []),
                })
            return out

        fut = asyncio.run_coroutine_threadsafe(_list(), self._loop)
        return fut.result(timeout=timeout)

    def call_tool(self, tool: str, arguments: dict | None = None, timeout: float | None = None,
                  min_interval_s: float = 0.0) -> ToolCallResult:
        """Call one tool; always returns a ToolCallResult with timestamps and error capture."""
        from ..util.timeutil import utc_now_iso

        arguments = dict(arguments or {})
        timeout = timeout or self.default_timeout_s
        if not self.started:
            now = utc_now_iso()
            return ToolCallResult(False, tool, arguments, None, None,
                                  self.start_error or "client not started", now, now, 0,
                                  self.server_name, self.server_version)

        # polite serialization + minimum spacing between provider calls
        with self._call_lock:
            if min_interval_s > 0:
                wait = self._last_call_monotonic + min_interval_s - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            req_ts = utc_now_iso()
            t0 = time.monotonic()

            async def _call():
                return await self._session.call_tool(tool, arguments)

            try:
                res = asyncio.run_coroutine_threadsafe(_call(), self._loop).result(timeout=timeout)
                latency_ms = int((time.monotonic() - t0) * 1000)
                recv_ts = utc_now_iso()
                self._last_call_monotonic = time.monotonic()
                is_error = bool(_attr(res, "is_error", "isError", default=False))
                texts = []
                for c in (_attr(res, "content", default=[]) or []):
                    txt = _attr(c, "text")
                    if txt is not None:
                        texts.append(txt)
                raw_text = "\n".join(texts) if texts else None
                structured = _attr(res, "structured_content", "structuredContent")
                payload: Any
                if structured is not None:
                    payload = structured
                elif raw_text is not None:
                    try:
                        import json
                        payload = json.loads(raw_text)
                    except Exception:  # noqa: BLE001
                        payload = raw_text
                else:
                    payload = None
                error = None
                if is_error:
                    error = raw_text or "tool returned isError=true"
                return ToolCallResult(not is_error, tool, arguments, payload, raw_text, error,
                                      req_ts, recv_ts, latency_ms, self.server_name, self.server_version)
            except Exception as exc:  # noqa: BLE001 - timeout, protocol, transport errors
                recv_ts = utc_now_iso()
                latency_ms = int((time.monotonic() - t0) * 1000)
                self._last_call_monotonic = time.monotonic()
                msg = f"{type(exc).__name__}: {exc}"
                try:
                    import concurrent.futures
                    if isinstance(exc, (TimeoutError, concurrent.futures.TimeoutError)):
                        msg = f"TIMEOUT after {timeout}s: {tool}"
                except Exception:  # noqa: BLE001
                    pass
                return ToolCallResult(False, tool, arguments, None, None, msg,
                                      req_ts, recv_ts, latency_ms, self.server_name, self.server_version)

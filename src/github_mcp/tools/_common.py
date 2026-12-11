"""Shared plumbing for tool functions: result shaping, error translation, timing logs.

NOTE: tool modules must NOT use ``from __future__ import annotations``. FastMCP resolves
type hints through ``fn.__globals__``; with a wrapping decorator, string annotations would
be looked up in the wrong module.
"""

import functools
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.fastmcp import Context
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError

from github_mcp.context import AppContext
from github_mcp.errors import GitHubError, InvalidInputError

logger = logging.getLogger(__name__)

# FastMCP's Context is generic over (session, lifespan context, request); we never narrow them.
ToolContext = Context[Any, Any, Any]


def get_app(ctx: ToolContext) -> AppContext:
    return ctx.request_context.lifespan_context  # type: ignore[no-any-return]


def _compact(value: Any) -> Any:
    """Drop None and empty containers recursively. Booleans and zeros are kept: they carry meaning."""
    if isinstance(value, dict):
        out = {k: _compact(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v is not None and v != [] and v != {}}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def to_compact_json(data: Any) -> str:
    return json.dumps(_compact(data), separators=(",", ":"), ensure_ascii=False)


def ok(model: BaseModel) -> CallToolResult:
    """Success: compact JSON text for the LLM, same data as structuredContent for programmatic clients."""
    data = _compact(model.model_dump(mode="json"))
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, separators=(",", ":"), ensure_ascii=False))],
        structuredContent=data,
    )


def fail(error: GitHubError) -> CallToolResult:
    """Failure as a normal tool result with isError=True, so the model can read the hint and recover."""
    return CallToolResult(
        content=[TextContent(type="text", text=error.to_json())],
        structuredContent=error.to_dict(),
        isError=True,
    )


def tool_guard(fn: Callable[..., Awaitable[CallToolResult]]) -> Callable[..., Awaitable[CallToolResult]]:
    """Wrap a tool: translate every failure into a structured error result and log timing."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> CallToolResult:
        started = time.perf_counter()
        outcome = "ok"
        try:
            return await fn(*args, **kwargs)
        except GitHubError as err:
            outcome = err.code
            return fail(err)
        except ValidationError as err:
            outcome = "invalid_input"
            problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in err.errors()[:5]]
            return fail(InvalidInputError("Invalid arguments", details=problems))
        except Exception:  # noqa: BLE001 - last line of defence; never crash the session
            outcome = "internal_error"
            logger.exception("Unhandled error in tool %s", fn.__name__)
            return fail(
                GitHubError(
                    "Unexpected internal error while running the tool.",
                    hint="Retrying is unlikely to help; report this to the user.",
                )
            )
        finally:
            logger.info(
                "tool=%s outcome=%s duration_ms=%.0f",
                fn.__name__, outcome, (time.perf_counter() - started) * 1000,
            )

    return wrapper
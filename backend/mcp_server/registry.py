"""Tool registry for the MCP server.

Each tool is a Python coroutine registered via the @tool decorator. The
registry holds (name → ToolSpec) for /mcp's `tools/list` and `tools/call`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from mcp_server.auth import CallContext


ToolHandler = Callable[..., Awaitable[Any]]


class ToolInputError(ValueError):
    """A tool refused an argument value it does not know.

    Expected, not a bug: the model sent something the schema did not hold it
    to. The server reports it as a tool result and logs it without a
    traceback, unlike a handler that crashes.
    """


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema (object)
    handler: ToolHandler
    # Optional. When True, the tool produces a preview (no DB writes); the
    # frontend asks the user to confirm before applying. Drives UI hints.
    is_proposal: bool = False
    tags: list[str] = field(default_factory=list)


REGISTRY: dict[str, ToolSpec] = {}


# --- fork divergence: strictly read-only MCP --------------------------------
# Upstream serves tools that can write to the database (`propose_*`, which
# commit when an external caller passes `apply=true` and holds a write role).
# This fork is meant to be read by third-party agents, so no write-capable
# tool is exposed: none is listed and none can be called. The handlers stay
# registered so the rest of the codebase and its tests keep working.
# See FORK.md.
MCP_READ_ONLY = True

# A write-capable tool, recognised without a per-tool allowlist so a tool
# added upstream (or by a rebase) cannot slip through silently: every
# proposal flag, every mutating verb, and any tool that takes the `apply`
# switch every write path requires.
_WRITE_PREFIXES = ("propose_",)
_WRITE_VERBS = (
    "apply_",
    "cancel_",
    "create_",
    "delete_",
    "link_",
    "merge_",
    "set_",
    "unlink_",
    "update_",
)


def is_write_tool(spec: ToolSpec) -> bool:
    """True when calling this tool can change stored data."""
    if spec.is_proposal:
        return True
    name = spec.name
    if name.startswith(_WRITE_PREFIXES + _WRITE_VERBS):
        return True
    return "apply" in (spec.parameters.get("properties") or {})


def exposed_tools() -> list[ToolSpec]:
    """The tools this server offers: everything but the write-capable ones."""
    if not MCP_READ_ONLY:
        return list(REGISTRY.values())
    return [s for s in REGISTRY.values() if not is_write_tool(s)]


def get_exposed(name: str) -> ToolSpec | None:
    """The spec for `name` if it may be called here, else None. A tool that
    exists but writes is reported as unknown, so a client cannot tell the two
    apart and probe for unexposed tools."""
    spec = REGISTRY.get(name)
    if spec is None or (MCP_READ_ONLY and is_write_tool(spec)):
        return None
    return spec


def tool(
    name: str,
    *,
    description: str,
    parameters: dict[str, Any],
    is_proposal: bool = False,
    tags: list[str] | None = None,
) -> Callable[[ToolHandler], ToolHandler]:
    """Decorator. The handler must be an async function with signature
    `async def handler(session: AsyncSession, ctx: CallContext, **kwargs)`.
    """
    def deco(fn: ToolHandler) -> ToolHandler:
        if name in REGISTRY:
            raise RuntimeError(f"duplicate tool registration: {name}")
        REGISTRY[name] = ToolSpec(
            name=name,
            description=description,
            parameters=parameters,
            handler=fn,
            is_proposal=is_proposal,
            tags=list(tags or []),
        )
        return fn
    return deco


def list_tools(*, legacy: bool = True) -> list[dict[str, Any]]:
    """MCP tool list payload, in registration order (the spec asks for a
    deterministic order so clients can cache the list).

    Securo's per-tool extras travel under a vendor-prefixed `_meta` key, the
    place the spec gives them. Legacy responses also keep the old top-level
    `_securo` object: during a rolling deploy the backend's agent runtime can
    briefly be one version behind the mcp-server, and it read that field.
    Modern responses leave it out, since `Tool` defines no such property.
    """
    from mcp_server.protocol import TOOL_META_KEY, tool_annotations

    out: list[dict[str, Any]] = []
    for s in exposed_tools():
        extras = {"is_proposal": s.is_proposal, "tags": s.tags}
        item: dict[str, Any] = {
            "name": s.name,
            "description": s.description,
            "inputSchema": s.parameters,
            "annotations": tool_annotations(s.name, is_proposal=s.is_proposal),
            "_meta": {TOOL_META_KEY: extras},
        }
        if legacy:
            item["_securo"] = extras
        out.append(item)
    return out


async def _require_tool_module(session: AsyncSession, workspace_id: Any, name: str) -> None:
    """Refuse a tool whose module the workspace does not have, as its routes do."""
    from app.models.workspace import Workspace
    from app.services.module_service import resolve_modules
    from mcp_server.auth import ToolAccessDenied
    from mcp_server.tool_modules import TOOL_MODULES

    module = TOOL_MODULES.get(name)
    if module is None:
        return
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None or module.value not in resolve_modules(workspace):
        raise ToolAccessDenied("This tool isn't available in this workspace.")


async def call_tool(
    session: AsyncSession,
    ctx: CallContext,
    name: str,
    arguments: dict[str, Any] | None,
) -> Any:
    spec = get_exposed(name)
    if spec is None:
        raise KeyError(f"unknown tool: {name}")
    if MCP_READ_ONLY and (arguments or {}).get("apply"):
        # Belt and braces: no exposed tool takes `apply`, so this cannot
        # happen through the server. If one ever does, the write still does
        # not: the flag is dropped before the handler sees it.
        arguments = {k: v for k, v in (arguments or {}).items() if k != "apply"}
    from app.core.app_clock import use_timezone
    from app.core.row_security import bind_workspace
    from mcp_server.auth import ToolAccessDenied, authorize_call

    # Membership and role are re-read on every call: the token alone does
    # not prove the user still belongs to the workspace it names.
    workspace_id = await authorize_call(session, ctx)
    await _require_tool_module(session, workspace_id, name)
    if ctx.external and (arguments or {}).get("apply") and not ctx.can_write:
        if ctx.suspended:
            raise ToolAccessDenied("This workspace is suspended, so changes can't be applied.")
        raise ToolAccessDenied("Your role in this workspace is read-only, so changes can't be applied.")
    await bind_workspace(session, workspace_id, None if ctx.external else ctx.user_id)
    async with use_timezone(session, workspace_id):
        return await spec.handler(session=session, ctx=ctx, **(arguments or {}))

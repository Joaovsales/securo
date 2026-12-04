"""Tool registry for the MCP server.

Each tool is a Python coroutine registered via the @tool decorator. The
registry holds (name → ToolSpec) for /mcp's `tools/list` and `tools/call`.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import lru_cache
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
logger = logging.getLogger(__name__)


# Fork policy (FORK.md). A new upstream write needs source review before an
# operator can enable it. Destructive or bulk effects (including those hidden
# under update names), retrospective rules and identity/connection mutations
# are never eligible.
_REVIEWED_WRITE_TOOLS = frozenset({
    "propose_add_asset_value",
    "propose_categorize",
    "propose_create_asset",
    "propose_create_budget",
    "propose_create_category",
    "propose_create_category_group",
    "propose_create_goal",
    "propose_create_manual_account",
    "propose_create_payee",
    "propose_create_payee_rule",
    "propose_create_recurring_transaction",
    "propose_create_transaction",
    "propose_link_transfer",
    "propose_unlink_transfer",
    "propose_update_budget",
    "propose_update_goal",
    "propose_update_recurring_transaction",
    "propose_update_transaction_notes",
})


@lru_cache(maxsize=8)
def _configured_writes(raw: str) -> frozenset[str]:
    requested = frozenset(name.strip() for name in raw.split(",") if name.strip())
    rejected = requested - _REVIEWED_WRITE_TOOLS
    if rejected:
        logger.warning("Ignoring MCP_WRITE_TOOLS entries: %r", sorted(rejected))
    return requested & _REVIEWED_WRITE_TOOLS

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
    """Expose reads and explicitly enabled, reviewed proposals."""
    allowed = _configured_writes(os.getenv("MCP_WRITE_TOOLS", ""))
    return [spec for spec in REGISTRY.values() if _is_exposed(spec, allowed)]


def _is_exposed(spec: ToolSpec, allowed: frozenset[str]) -> bool:
    if not is_write_tool(spec):
        return True
    properties = spec.parameters.get("properties") or {}
    return (
        spec.name in allowed
        and spec.is_proposal
        and "apply" in properties
        and "apply_to_existing" not in properties
    )


def get_exposed(name: str) -> ToolSpec | None:
    """The spec for `name` if it may be called here, else None. A tool that
    is hidden is reported as unknown."""
    spec = REGISTRY.get(name)
    allowed = _configured_writes(os.getenv("MCP_WRITE_TOOLS", ""))
    if spec is None or not _is_exposed(spec, allowed):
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
    arguments = dict(arguments or {})
    if not is_write_tool(spec):
        arguments.pop("apply", None)
    if "apply" in arguments and not isinstance(arguments["apply"], bool):
        raise ToolInputError("apply must be a boolean")
    from app.core.app_clock import use_timezone
    from app.core.row_security import bind_workspace
    from mcp_server.auth import ToolAccessDenied, authorize_call

    # Membership and role are re-read on every call: the token alone does
    # not prove the user still belongs to the workspace it names.
    workspace_id = await authorize_call(session, ctx)
    await _require_tool_module(session, workspace_id, name)
    applying = ctx.external and arguments.get("apply") is True
    if applying and not ctx.can_write:
        if ctx.suspended:
            raise ToolAccessDenied("This workspace is suspended, so changes can't be applied.")
        if ctx.closing:
            raise ToolAccessDenied("This account is being closed, so changes can't be applied.")
        raise ToolAccessDenied("Your role in this workspace is read-only, so changes can't be applied.")
    await bind_workspace(session, workspace_id, None if ctx.external else ctx.user_id)
    async with use_timezone(session, workspace_id):
        result = await spec.handler(session=session, ctx=ctx, **arguments)
    if applying and isinstance(result, dict) and result.get("applied") is True:
        logger.info(
            "MCP write applied tool=%s user_id=%s workspace_id=%s token_fingerprint=%s target_ids=%s",
            name, ctx.user_id, workspace_id, ctx.token_fingerprint, _applied_target_ids(result),
        )
    return result


def _applied_target_ids(result: dict[str, Any]) -> list[str]:
    """Collect IDs from proposal result envelopes without logging payloads."""
    ids = {result[key] for key in ("id", "transfer_pair_id") if result.get(key)}
    ids.update(result.get("transaction_ids", []))
    for key in ("target", "target_category", "payee"):
        if target_id := (result.get(key) or {}).get("id"):
            ids.add(target_id)
    for key in ("affected", "legs"):
        ids.update(row["id"] for row in result.get(key, []) if row.get("id"))
    return sorted(ids)

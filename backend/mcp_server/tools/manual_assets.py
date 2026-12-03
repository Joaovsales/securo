"""MCP proposals for manually recorded holdings and valuation history."""
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.asset import AssetCreate, AssetValueCreate
from app.services import asset_service
from mcp_server.auth import CallContext
from mcp_server.registry import ToolInputError, tool
from mcp_server.tools._helpers import parse_uuid, resolve_workspace_id
from mcp_server.tools.proposals import _APPLY_FIELD, _can_apply

_CONFIRM = "Returns a preview. After the user confirms, an external client can call again with apply=true. "
_DECIMAL = {"type": ["string", "number"], "description": "Use a decimal string for exact input."}


@tool(
    name="propose_create_asset",
    description=_CONFIRM + "Record a manual holding in Securo. Use propose_add_asset_value to record its value.",
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "type": {"type": "string", "description": "Holding type such as stock, etf, crypto or other."},
            "currency": {"type": "string", "description": "Currency of the holding's valuations."},
            "units": _DECIMAL,
            "apply": _APPLY_FIELD,
        },
        "required": ["name", "type", "currency"],
        "additionalProperties": False,
    },
    is_proposal=True,
    tags=["propose", "assets"],
)
async def propose_create_asset(
    *,
    session: AsyncSession,
    ctx: CallContext,
    name: str,
    type: str,
    currency: str,
    units: str | float | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    try:
        data = AssetCreate.model_validate({
            "name": name, "type": type, "currency": currency, "units": units,
            "valuation_method": "manual",
        })
    except ValidationError as exc:
        raise ToolInputError("invalid holding details") from exc

    preview = {
        "kind": "create_asset",
        "proposed": data.model_dump(mode="json", include={"name", "type", "currency", "units", "valuation_method"}),
        "apply_endpoint": "POST /api/assets",
    }
    if _can_apply(ctx, apply):
        workspace_id = await resolve_workspace_id(session, ctx)
        asset = await asset_service.create_asset(session, workspace_id, ctx.user_id, data)
        return {**preview, "applied": True, "id": str(asset.id)}
    return preview


@tool(
    name="propose_add_asset_value",
    description=_CONFIRM + "Record a dated value in the holding's currency. The holding must be manual.",
    parameters={
        "type": "object",
        "properties": {
            "asset_id": {"type": "string", "format": "uuid"},
            "amount": _DECIMAL,
            "date": {"type": "string", "format": "date"},
            "apply": _APPLY_FIELD,
        },
        "required": ["asset_id", "amount", "date"],
        "additionalProperties": False,
    },
    is_proposal=True,
    tags=["propose", "assets"],
)
async def propose_add_asset_value(
    *,
    session: AsyncSession,
    ctx: CallContext,
    asset_id: str,
    amount: str | float,
    date: str,
    apply: bool = False,
) -> dict[str, Any]:
    holding_id = parse_uuid(asset_id)
    if holding_id is None:
        raise ToolInputError("asset_id must be a UUID")
    try:
        data = AssetValueCreate.model_validate({"amount": amount, "date": date})
    except ValidationError as exc:
        raise ToolInputError("invalid valuation amount or date") from exc

    workspace_id = await resolve_workspace_id(session, ctx)
    asset = await asset_service.get_asset(session, holding_id, workspace_id)
    if asset is None or asset.source != "manual" or asset.valuation_method != "manual":
        return {"error": "manual holding not found"}

    preview = {
        "kind": "add_asset_value",
        "target": {"id": str(holding_id), "name": asset.name, "currency": asset.currency},
        "proposed": data.model_dump(mode="json"),
        "apply_endpoint": f"POST /api/assets/{holding_id}/values",
    }
    if _can_apply(ctx, apply):
        value = await asset_service.add_asset_value(session, holding_id, workspace_id, data)
        if value is None:
            return {"error": "manual holding not found"}
        return {**preview, "applied": True, "id": str(value.id)}
    return preview

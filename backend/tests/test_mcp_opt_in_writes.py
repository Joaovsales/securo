"""Exercise opt-in writes through the authenticated MCP endpoint."""
import logging
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.agents.mcp.auth import mint_token
from app.core.config import get_settings
from app.models.asset import Asset
from app.models.asset_value import AssetValue
from app.models.workspace import Workspace, WorkspaceMember
from mcp_server import main as mcp_main
from mcp_server.registry import REGISTRY, ToolSpec
from tests.conftest import TestSessionLocal
from tests.test_mcp_read_only import _client, _meta, _modern_headers

NOTES_TOOL = "propose_update_transaction_notes"
CREATE_ASSET = "propose_create_asset"
ADD_VALUE = "propose_add_asset_value"

pytestmark = pytest.mark.asyncio


@pytest.fixture
def mcp_db(monkeypatch):
    monkeypatch.setattr(mcp_main, "async_session_maker", TestSessionLocal)


async def _rpc(method, user_id, workspace_id, *, external=True, modern=False, **params):
    token = mint_token(user_id=user_id, workspace_id=workspace_id, external=external)
    headers = {"Authorization": f"Bearer {token}"}
    if modern:
        headers = _modern_headers(user_id, method, external=external) | headers
        params["_meta"] = _meta()
        if method == "tools/call":
            headers["Mcp-Name"] = params["name"]
    async with _client() as client:
        response = await client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("modern", [False, True])
async def test_notes_preview_and_apply(
    mcp_db, monkeypatch, caplog, test_user, test_workspace, test_transactions, session, modern
):
    monkeypatch.setenv("MCP_WRITE_TOOLS", f" , {NOTES_TOOL}, {NOTES_TOOL}, ")
    user_id, ws = test_user.id, test_workspace.id
    tx = test_transactions[0]
    original_notes = tx.notes
    args = {"transaction_id": str(tx.id), "notes": "private text"}
    listed = await _rpc("tools/list", user_id, ws, modern=modern)
    assert len(listed["result"]["tools"]) == 29
    assert NOTES_TOOL in {tool["name"] for tool in listed["result"]["tools"]}

    with caplog.at_level(logging.INFO, logger="mcp_server.registry"):
        preview = await _rpc("tools/call", user_id, ws, name=NOTES_TOOL, arguments=args, modern=modern)
        assert preview["result"]["structuredContent"]["kind"] == "update_transaction_notes"
        assert not preview["result"]["structuredContent"].get("applied")
        for supplied_apply, external in [("false", True), (True, False)]:
            response = await _rpc(
                "tools/call", user_id, ws, name=NOTES_TOOL,
                arguments=args | {"apply": supplied_apply}, external=external, modern=modern,
            )
            result = response["result"]
            if external:
                assert result["isError"]
            else:
                assert not result["structuredContent"].get("applied")
        await session.refresh(tx)
        assert tx.notes == original_notes

        applied = await _rpc(
            "tools/call", user_id, ws, name=NOTES_TOOL, arguments=args | {"apply": True}, modern=modern
        )
        assert applied["result"]["structuredContent"]["applied"] is True
    await session.refresh(tx)
    assert tx.notes == "private text"
    logs = [record.message for record in caplog.records if record.name == "mcp_server.registry"]
    assert len(logs) == 1
    for expected in [NOTES_TOOL, str(user_id), str(ws), str(tx.id), "token_fingerprint="]:
        assert expected in logs[0]
    assert "private text" not in logs[0]


async def test_viewer_token_can_preview_but_cannot_apply(
    mcp_db, monkeypatch, session, viewer_auth_headers, test_workspace, test_transactions
):
    monkeypatch.setenv("MCP_WRITE_TOOLS", NOTES_TOOL)
    viewer_id = await session.scalar(select(WorkspaceMember.user_id).where(
        WorkspaceMember.workspace_id == test_workspace.id, WorkspaceMember.role == "viewer"
    ))
    tx = test_transactions[0]
    original_notes = tx.notes
    args = {"transaction_id": str(tx.id), "notes": "attempted edit"}
    preview = await _rpc(
        "tools/call", viewer_id, test_workspace.id, name=NOTES_TOOL, arguments=args
    )
    assert preview["result"]["isError"] is False
    refused = await _rpc(
        "tools/call", viewer_id, test_workspace.id, name=NOTES_TOOL, arguments=args | {"apply": True}
    )
    assert refused["result"]["isError"] is True
    assert "read-only" in refused["result"]["content"][0]["text"]
    read = await _rpc("tools/call", viewer_id, test_workspace.id, name="list_transactions")
    assert read["result"]["isError"] is False
    await session.refresh(tx)
    assert tx.notes == original_notes


async def test_unsafe_and_unreviewed_tools_are_unknown(monkeypatch, test_user, test_workspace, caplog):
    async def unreachable(**kwargs):
        pytest.fail("hidden write handler was called")

    fake_tools = ("propose_delete_thing", "propose_update_pluggy_credentials", "propose_update_future")
    for name in fake_tools:
        monkeypatch.setitem(REGISTRY, name, ToolSpec(name, "", {}, unreachable))
    forbidden = (
        "propose_delete_budget", "propose_cancel_recurring_transaction", "propose_merge_payees",
        "propose_create_rule", "propose_update_rule", "propose_update_manual_account",
        "propose_update_payee", "propose_update_transaction",
        "propose_create_routine", "propose_update_routine", "propose_delete_routine", "propose_run_routine",
        *fake_tools,
    )
    monkeypatch.setenv("MCP_WRITE_TOOLS", ",".join(forbidden))
    listed = await _rpc("tools/list", test_user.id, test_workspace.id)
    assert len(listed["result"]["tools"]) == 28
    assert "Ignoring MCP_WRITE_TOOLS entries" in caplog.text
    for name in (*forbidden, NOTES_TOOL):
        response = await _rpc(
            "tools/call", test_user.id, test_workspace.id, name=name, arguments={"apply": True}
        )
        assert response["error"]["message"] == f"Unknown tool: {name}"


async def test_apply_is_stripped_for_read_handlers(mcp_db, monkeypatch, test_user, test_workspace):
    monkeypatch.setenv("MCP_WRITE_TOOLS", NOTES_TOOL)
    for apply in [True, False]:
        result = await _rpc(
            "tools/call", test_user.id, test_workspace.id, name="list_transactions",
            arguments={"limit": 1, "apply": apply},
        )
        assert result["result"]["isError"] is False


async def test_record_manual_holding_and_valuation(
    mcp_db, monkeypatch, test_user, test_workspace, session
):
    monkeypatch.setenv("MCP_WRITE_TOOLS", f"{CREATE_ASSET},{ADD_VALUE}")
    user_id, ws = test_user.id, test_workspace.id
    holding = {"name": "Brokerage ETF", "type": "etf", "currency": "USD", "units": "1.25"}
    preview = await _rpc("tools/call", user_id, ws, name=CREATE_ASSET, arguments=holding)
    assert preview["result"]["structuredContent"]["proposed"]["valuation_method"] == "manual"
    assert await session.scalar(select(Asset.id).where(Asset.workspace_id == ws)) is None

    created = await _rpc(
        "tools/call", user_id, ws, name=CREATE_ASSET, arguments=holding | {"apply": True}
    )
    result = created["result"]["structuredContent"]
    assert result["applied"] is True
    asset_id = uuid.UUID(result["id"])
    asset = await session.get(Asset, asset_id)
    assert (asset.workspace_id, asset.source, asset.units) == (ws, "manual", Decimal("1.25"))

    args = {"asset_id": str(asset_id), "amount": "125.12", "date": "2026-11-29"}
    preview = await _rpc("tools/call", user_id, ws, name=ADD_VALUE, arguments=args)
    assert preview["result"]["structuredContent"]["target"]["id"] == str(asset_id)
    assert await session.scalar(select(AssetValue.id).where(AssetValue.asset_id == asset_id)) is None

    appended = await _rpc(
        "tools/call", user_id, ws, name=ADD_VALUE, arguments=args | {"apply": True}
    )
    result = appended["result"]["structuredContent"]
    assert result["applied"] is True
    value = await session.get(AssetValue, uuid.UUID(result["id"]))
    assert (value.asset_id, value.amount, value.date.isoformat()) == (
        asset_id, Decimal("125.12"), "2026-11-29",
    )


async def test_asset_writes_require_the_module_and_a_manual_holding_in_scope(
    mcp_db, monkeypatch, test_user, test_workspace, session
):
    monkeypatch.setenv("MCP_WRITE_TOOLS", f"{CREATE_ASSET},{ADD_VALUE}")
    other_workspace = Workspace(name="Other", created_by_user_id=test_user.id)
    session.add(other_workspace)
    await session.flush()
    assets = [
        Asset(
            name="Other workspace holding", type="stock", currency="USD", source="manual",
            workspace_id=other_workspace.id, user_id=test_user.id,
        ),
        Asset(
            name="Synced holding", type="stock", currency="USD", source="pluggy",
            workspace_id=test_workspace.id, user_id=test_user.id,
        ),
    ]
    session.add_all(assets)
    await session.commit()

    for asset in assets:
        response = await _rpc(
            "tools/call", test_user.id, test_workspace.id, name=ADD_VALUE,
            arguments={"asset_id": str(asset.id), "amount": "125.12", "date": "2026-11-29", "apply": True},
        )
        assert response["result"]["structuredContent"] == {"error": "manual holding not found"}
    assert await session.scalar(select(AssetValue.id).where(AssetValue.asset_id.in_([a.id for a in assets]))) is None

    monkeypatch.setattr(get_settings(), "managed_instance", True)
    test_workspace.module_allowlist = []
    await session.commit()
    response = await _rpc(
        "tools/call", test_user.id, test_workspace.id, name=CREATE_ASSET,
        arguments={"name": "Brokerage ETF", "type": "etf", "currency": "USD", "apply": True},
    )
    assert response["result"]["isError"]
    assert "isn't available in this workspace" in response["result"]["content"][0]["text"]

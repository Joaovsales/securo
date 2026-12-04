"""Fork contract: the MCP server is strictly read-only (FORK.md).

Upstream exposes `propose_*` tools that commit a change when an external
caller passes `apply=true` and holds a write role. This fork exposes none of
them: they are absent from `tools/list` and answer "Unknown tool" to
`tools/call`, on both protocol eras, whatever the caller's role.

The handlers stay in the registry, so their preview/apply behaviour keeps
its own tests (test_agents_mcp_tools.py and friends); what is asserted here
is that no client can reach them.
"""
from __future__ import annotations

import httpx
import pytest

# Importing this package registers every tool into mcp_server.registry.REGISTRY.
import mcp_server.tools  # noqa: F401
from app.agents.mcp.auth import mint_token
from mcp_server.registry import REGISTRY, ToolSpec, exposed_tools, get_exposed, is_write_tool

pytestmark = pytest.mark.asyncio

MODERN_VERSION = "2026-07-28"


def _client():
    from mcp_server.main import app

    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://mcp.test")


def _auth(user_id, *, external: bool = False) -> dict[str, str]:
    return {"Authorization": f"Bearer {mint_token(user_id=user_id, external=external)}"}


def _modern_headers(user_id, method: str, *, external: bool = False) -> dict[str, str]:
    return {
        **_auth(user_id, external=external),
        "MCP-Protocol-Version": MODERN_VERSION,
        "Mcp-Method": method,
    }


def _meta() -> dict:
    return {
        "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
        "io.modelcontextprotocol/clientCapabilities": {},
    }


WRITE_NAMES = (
    "propose_categorize",
    "propose_create_transaction",
    "propose_update_transaction",
    "propose_update_transaction_notes",
    "propose_create_category",
    "propose_create_category_group",
    "propose_create_budget",
    "propose_update_budget",
    "propose_delete_budget",
    "propose_create_recurring_transaction",
    "propose_update_recurring_transaction",
    "propose_cancel_recurring_transaction",
    "propose_create_goal",
    "propose_update_goal",
    "propose_create_payee",
    "propose_update_payee",
    "propose_merge_payees",
    "propose_create_payee_rule",
    "propose_create_rule",
    "propose_update_rule",
    "propose_delete_rule",
    "propose_link_transfer",
    "propose_unlink_transfer",
    "propose_create_manual_account",
    "propose_update_manual_account",
    "propose_create_asset",
    "propose_add_asset_value",
    "propose_create_routine",
    "propose_update_routine",
    "propose_delete_routine",
    "propose_run_routine",
)


async def test_every_write_tool_upstream_registers_is_known() -> None:
    """The list above is the whole write surface, so a tool added upstream
    shows up as a failure here instead of silently staying callable."""
    registered = {name for name, spec in REGISTRY.items() if is_write_tool(spec)}
    assert registered == set(WRITE_NAMES)


async def test_no_registered_tool_is_classified_write_except_by_its_shape() -> None:
    """`is_write_tool` must not lean on a per-tool allowlist: the proposal
    flag, a mutating verb, or an `apply` parameter each mark a tool."""
    async def unused_handler(**kwargs):
        pytest.fail("the classifier does not run handlers")

    assert is_write_tool(ToolSpec("create_thing", "", {"type": "object"}, unused_handler))
    assert is_write_tool(ToolSpec("apply_thing", "", {"type": "object"}, unused_handler))
    assert is_write_tool(
        ToolSpec("thing", "", {"type": "object", "properties": {"apply": {}}}, unused_handler)
    )
    assert is_write_tool(
        ToolSpec("anything", "", {"type": "object"}, unused_handler, is_proposal=True)
    )
    assert not is_write_tool(ToolSpec("list_things", "", {"type": "object"}, unused_handler))


async def test_read_tools_are_exposed_and_write_tools_are_not() -> None:
    exposed = {spec.name for spec in exposed_tools()}
    assert len(exposed) == 28
    assert {"list_routines", "read_routine_report"} <= exposed
    assert not exposed & set(WRITE_NAMES)
    assert {"list_transactions", "list_accounts", "get_net_worth"} <= exposed
    for name in WRITE_NAMES:
        assert get_exposed(name) is None, name


async def test_legacy_tools_list_has_no_write_tool(test_user) -> None:
    async with _client() as cli:
        response = await cli.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=_auth(test_user.id),
        )
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    assert tools
    names = {tool["name"] for tool in tools}
    assert not names & set(WRITE_NAMES)
    for tool in tools:
        assert tool["_meta"]["com.usesecuro/tool"]["is_proposal"] is False, tool["name"]


async def test_modern_tools_list_has_no_write_tool(test_user) -> None:
    async with _client() as cli:
        response = await cli.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": _meta()}},
            headers=_modern_headers(test_user.id, "tools/list"),
        )
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    assert not {tool["name"] for tool in tools} & set(WRITE_NAMES)


@pytest.mark.parametrize("external", [False, True])
async def test_former_write_tool_is_unknown_on_legacy(test_user, external: bool) -> None:
    """An external token is the one upstream let write; it gets the same
    answer as an internal one: the tool does not exist."""
    async with _client() as cli:
        response = await cli.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "propose_create_transaction", "arguments": {"apply": True}},
            },
            headers=_auth(test_user.id, external=external),
        )
    assert response.status_code == 200
    body = response.json()
    assert body["error"]["code"] == -32602
    assert body["error"]["message"] == "Unknown tool: propose_create_transaction"


async def test_former_write_tool_is_unknown_on_modern(test_user) -> None:
    async with _client() as cli:
        response = await cli.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "_meta": _meta(),
                    "name": "propose_update_goal",
                    "arguments": {"goal_id": "00000000-0000-0000-0000-000000000000", "apply": True},
                },
            },
            headers={
                **_modern_headers(test_user.id, "tools/call", external=True),
                "Mcp-Name": "propose_update_goal",
            },
        )
    assert response.status_code == 200
    body = response.json()
    assert body["error"]["code"] == -32602
    assert body["error"]["message"] == "Unknown tool: propose_update_goal"


@pytest.mark.parametrize("modern", [False, True])
async def test_every_former_write_tool_is_unknown_over_the_endpoint(
    test_user, monkeypatch, modern: bool
) -> None:
    """Each one, not just the sample above: a name that is refused today must
    stay refused."""
    from tests.conftest import TestSessionLocal
    import mcp_server.main as mcp_main

    monkeypatch.setattr(mcp_main, "async_session_maker", TestSessionLocal)
    async with _client() as cli:
        for name in WRITE_NAMES:
            params = {"name": name, "arguments": {"apply": True}}
            headers = _auth(test_user.id, external=True)
            if modern:
                params["_meta"] = _meta()
                headers.update(_modern_headers(test_user.id, "tools/call", external=True))
                headers["Mcp-Name"] = name
            response = await cli.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": params,
                },
                headers=headers,
            )
            body = response.json()
            assert body["error"]["code"] == -32602, name
            assert body["error"]["message"] == f"Unknown tool: {name}", name


async def test_read_tool_still_works(test_user, monkeypatch) -> None:
    from tests.conftest import TestSessionLocal
    import mcp_server.main as mcp_main

    monkeypatch.setattr(mcp_main, "async_session_maker", TestSessionLocal)
    async with _client() as cli:
        response = await cli.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_transactions", "arguments": {"limit": 5}},
            },
            headers=_auth(test_user.id, external=True),
        )
    body = response.json()["result"]
    assert body["isError"] is False
    assert body["content"][0]["type"] == "text"


async def test_health_reports_the_exposed_tool_count(test_user) -> None:
    async with _client() as cli:
        response = await cli.get("/health")
    body = response.json()
    assert body["status"] == "ok"
    assert body["tools"] == len(exposed_tools())
    assert body["tools"] < len(REGISTRY)


async def test_apply_flag_never_reaches_a_handler(session) -> None:
    """Belt and braces: even if a write-capable spec were exposed again, the
    dispatcher drops `apply` so the write paths upstream gates on it cannot
    fire."""
    from mcp_server.registry import call_tool
    from mcp_server.auth import CallContext
    import uuid

    seen: dict = {}

    async def handler(*, session, ctx, **kwargs):
        seen.update(kwargs)
        return {"ok": True}

    spec = ToolSpec(
        name="probe_tool",
        description="",
        parameters={"type": "object", "properties": {"apply": {"type": "boolean"}}},
        handler=handler,
    )
    REGISTRY[spec.name] = spec
    try:
        # Registered, but classified as a write tool by its `apply` parameter,
        # so the dispatcher refuses it outright.
        assert is_write_tool(spec)
        with pytest.raises(KeyError):
            await call_tool(session, CallContext(user_id=uuid.uuid4(), external=True), "probe_tool", {"apply": True})
        assert seen == {}
    finally:
        del REGISTRY[spec.name]

# 0058. Fork-only MCP writes require explicit tool opt-in

- Status: Accepted in the fork
- Date: 2026-12-03

## Context

External agents need to record holdings and valuations that the bank sync
cannot see. The fork exposes 26 read tools and runs its self-host MCP process
with a SELECT-only database role.

## Decision

Keep both read-only defaults. In `backend/mcp_server/registry.py`, use
`MCP_WRITE_TOOLS` to enable individually reviewed proposals. Keep the existing
external token, workspace role, module and apply checks. Write-capable names
added during rebases require review before they can be enabled. Log successful
applies with IDs and a bearer-token fingerprint. See `FORK.md` for the
separate database grants and rollback.

## Enforced by

`backend/tests/test_mcp_read_only.py` and
`backend/tests/test_mcp_opt_in_writes.py` exercise the MCP entry point.

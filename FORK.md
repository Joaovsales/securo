# This fork

`Joaovsales/securo` is a **personal fork** of [`securo-finance/securo`](https://github.com/securo-finance/securo)
(AGPL-3.0), kept only to self-host one instance and let external AI agents **read**
self-hosted financial data over Securo's built-in MCP server.

We do not intend to contribute these changes upstream, and we do not accept pull
requests here. For the product, the documentation and the issue tracker, use the
upstream repository.

## Why it exists

Upstream's MCP server registers `propose_*` tools. They return a preview by default,
but they commit the change when **the caller is external, passes `apply: true`, and
holds a write role** (`_can_apply` in `backend/mcp_server/tools/proposals.py`). That is
the right design for a chat assistant inside the app; it is not the surface we want to
point a third-party agent at. This fork makes the MCP server **strictly read-only**.

## The divergence from upstream

One concern, in two files plus tests:

| Path | Change |
| --- | --- |
| `backend/mcp_server/registry.py` | Adds `MCP_READ_ONLY`, `is_write_tool()`, `exposed_tools()` and `get_exposed()`. `list_tools()` iterates `exposed_tools()`, so no write-capable tool is listed; `call_tool()` resolves through `get_exposed()`, so none can be invoked; and any `apply` argument is dropped before a handler sees it. |
| `backend/mcp_server/main.py` | `tools/call` uses `get_exposed()` instead of a raw `REGISTRY` lookup, so a write tool answers `-32602 Unknown tool: <name>` rather than a distinguishable error. `/health` counts the exposed tools. |
| `backend/tests/test_mcp_read_only.py` | New: proves `tools/list` carries no write tool on either protocol era, that every former write tool answers "Unknown tool" (internal *and* external token), that read tools still work, and that the dispatcher drops `apply`. |
| `backend/tests/test_mcp_*.py` | Nine upstream tests that drive `propose_*` over `/mcp` are marked `skip` with the reason pointing here; two `tools/list` assertions were inverted to assert the read-only set. They are the only places upstream behaviour and this fork disagree. |

Everything else is upstream, byte for byte. The in-app HTTP API, the frontend and the
`propose_*` handlers themselves are untouched: the handlers keep their own preview/apply
tests, they are simply unreachable from the MCP transport. **One visible consequence:** the
in-app chat assistant discovers its tools through the same MCP server, so it loses its
proposal tools too and becomes a read-only assistant. To get proposals back, revert the
filter in `registry.py`.

A write tool is recognised without a per-tool allowlist — `is_proposal`, a mutating verb
(`create_`, `update_`, `delete_`, `merge_`, `link_`, `apply_`, …), or an `apply` parameter —
so a tool added upstream after a rebase is refused rather than silently exposed. If upstream
adds a write tool, `test_every_write_tool_upstream_registers_is_known` fails until the new
name is listed there, which forces a human to look at it.

## Update procedure

1. Sync the fork from upstream:

   ```sh
   gh repo sync Joaovsales/securo --source securo-finance/securo --branch main
   ```

   or locally, in a clone with both remotes:

   ```sh
   git fetch upstream
   git checkout main
   git merge upstream/main      # or: git rebase upstream/main
   git push origin main
   ```

2. **Re-apply / re-verify the divergence.** A merge conflict in `registry.py` or
   `main.py` is expected if upstream touched either file: keep `MCP_READ_ONLY`,
   `is_write_tool`, `exposed_tools` and `get_exposed`, and re-apply the two call sites.
   Then, before anything is deployed:

   ```sh
   cd backend
   uv run pytest tests/test_mcp_read_only.py -q     # the read-only contract
   uv run pytest tests/ -q -k "mcp or agents"       # upstream MCP/agent suite
   ```

3. **Re-run the delta audit on the new range** — see
   [`docs/fork-audit/`](docs/fork-audit/). Read `docs/fork-audit/AUDIT-*.md`, then audit
   `<old-audited-sha>..HEAD` again for: new outbound hosts (versus ADR 0016), new
   `postinstall`/`preinstall` scripts, new dependencies (`uv lock` / `package-lock.json`
   diffs), new GitHub workflows, and anything in `install.sh` that changed. Only deploy
   after that audit is written down.

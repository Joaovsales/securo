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

Two concerns: the read-only MCP server (below) and the self-hosting overlay
([Self-hosting](#self-hosting-deploy)). The MCP change is two files plus tests:

| Path | Change |
| --- | --- |
| `backend/mcp_server/registry.py` | Adds `MCP_READ_ONLY`, `is_write_tool()`, `exposed_tools()` and `get_exposed()`. `list_tools()` iterates `exposed_tools()`, so no write-capable tool is listed; `call_tool()` resolves through `get_exposed()`, so none can be invoked; and any `apply` argument is dropped before a handler sees it. |
| `backend/mcp_server/main.py` | `tools/call` uses `get_exposed()` instead of a raw `REGISTRY` lookup, so a write tool answers `-32602 Unknown tool: <name>` rather than a distinguishable error. `/health` counts the exposed tools. |
| `backend/tests/test_mcp_read_only.py` | New: proves `tools/list` carries no write tool on either protocol era, that every former write tool answers "Unknown tool" (internal *and* external token), that read tools still work, and that the dispatcher drops `apply`. |
| `backend/tests/test_mcp_*.py` | Nine upstream tests that drive `propose_*` over `/mcp` are marked `skip` with the reason pointing here; two `tools/list` assertions were inverted to assert the read-only set. They are the only places upstream behaviour and this fork disagree. |

Apart from that and `deploy/` (plus the `pdfjs-dist` bump), everything is upstream, byte for byte. The in-app HTTP API, the frontend and the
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

## Self-hosting (`deploy/`)

The fork runs on one VPS reachable only over Tailscale. `deploy/` holds a Compose
**overlay** on top of upstream's `docker-compose.prod.yml` (which stays byte for byte
upstream) that applies the conditions of
[`docs/fork-audit/AUDIT-2026-11-29.md`](docs/fork-audit/AUDIT-2026-11-29.md):

| Path | What it does |
| --- | --- |
| `deploy/docker-compose.selfhost.yml` | Builds every image from this checkout, tagged `securo-fork-*:<SECURO_COMMIT>` (F-01). Forces off benchmarks, Tesouro Direto, plugins, email, SimpleFIN, OIDC, BrasilAPI and extra MCP servers (F-02); `REQUIRE_SECRET_KEY=true`; `REGISTRATION_ENABLED=false` (the first account is still created at `/setup`). Publishes the frontend (`:3000`) and the MCP server (`:8765`) on `SECURO_BIND_IP` (the Tailscale IPv4) and the API on `127.0.0.1:8000` only, never `0.0.0.0`. `AGENTS_ENABLED=true` so External MCP tokens can be minted; with no LLM connection configured it calls out to nothing. |
| `deploy/docker-compose.selfhost.yml` → `mcp-server` | Audit F-11. Replaces the inherited environment entirely: a `DATABASE_URL` for the SELECT-only role, the shared `AGENTS_MCP_JWT_SECRET`, and a throwaway `SECRET_KEY` of its own (`MCP_SERVER_SECRET_KEY`, never the app's). No provider secrets, no `REDIS_URL`, and only the `mcp` network, which it shares with the database and the API (for the in-app assistant) and nothing else, so no route to Redis, the Celery broker. Runs without the `agents` profile. |
| `deploy/db/mcp-readonly-role.sql` | Run by the one-shot `db-roles` service after every `migrate`: creates `securo_mcp_ro` if missing, re-asserts `NOSUPERUSER … NOBYPASSRLS`, `default_transaction_read_only = on`, `GRANT SELECT ON ALL TABLES` plus `ALTER DEFAULT PRIVILEGES … GRANT SELECT` for tables future migrations add, and revokes `instance_secrets`. The role can still read `users` (password hashes, TOTP secrets): the MCP auth path loads full user rows. |
| `deploy/init-env.sh` | Writes the root-only `.env` (mode 600) on the server with secrets generated there (`openssl rand`), never printed; on later runs keeps values and only updates `SECURO_COMMIT` to the checked-out commit. Leaves `PLUGGY_CLIENT_ID` / `PLUGGY_CLIENT_SECRET` empty for the owner. |
| `deploy/check-selfhost.sh` | Static: renders the two Compose files with dummy values and fails on an upstream image, a `0.0.0.0` port, an outbound switch left on, or an app secret / provider key / Redis route in `mcp-server` (`backend/tests/test_fork_selfhost_compose.py` runs it). `--live`, on the server: listeners, the running `mcp-server` environment, and proof that its role gets `permission denied` on INSERT/UPDATE/DELETE/CREATE. |
| `deploy/backup/` | `securo-pg-backup.sh` + systemd service/timer: daily `pg_dump`, gzip, `/var/backups/securo` (0700, files 0600), 14 days kept. |
| `deploy/systemd/docker-after-tailscale.conf` | Docker drop-in: wait for `tailscale0` to have its address before starting containers, or the Tailscale-bound ports fail to bind after a reboot. |
| `frontend/package.json` | `pdfjs-dist` 5.x → **6.5.438** (audit F-05, GHSA-hq66-cqwq-w95j, fixed in 6.2.108); `transaction-attachments.tsx` adapted to the 6.x API (`getDocument({ url })`, destroy the loading task). PDF attachments stay enabled. |

Deploy (as root on the server):

```sh
git clone https://github.com/Joaovsales/securo.git /opt/securo && cd /opt/securo
git checkout <commit>
deploy/init-env.sh                       # .env with fresh secrets, SECURO_COMMIT=<commit>
docker compose up -d --build             # COMPOSE_FILE in .env selects both files
deploy/check-selfhost.sh --live
curl -s http://$(tailscale ip -4):8765/health   # "tools": 26
```

Update: `git fetch && git checkout <new commit> && deploy/init-env.sh && docker compose up -d --build`
(re-run the delta audit below first). Host setup outside the repo (ufw allowing only
`tailscale0`, SSH key-only through Tailscale, unattended-upgrades) is described in the
deploy report, not automated here.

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

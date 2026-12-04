# This fork

`Joaovsales/securo` is a **personal fork** of [`securo-finance/securo`](https://github.com/securo-finance/securo)
(AGPL-3.0), kept to self-host one instance and give external AI agents access
to Securo's built-in MCP server. Access is read-only by default.

We do not intend to contribute these changes upstream, and we do not accept pull
requests here. For the product, the documentation and the issue tracker, use the
upstream repository.

## MCP write tools

With `MCP_WRITE_TOOLS` unset or empty, the server exposes 28 read tools.
Set the comma-separated variable on the MCP process and restart it to opt in.
The [self-host overlay](#self-hosting-deploy) passes it through from Compose.
The recommended starter list records manual holdings and dated valuations.

```dotenv
MCP_WRITE_TOOLS=propose_create_asset,propose_add_asset_value
```

`propose_create_asset` records a manually priced holding, with optional units.
`propose_add_asset_value` appends a dated valuation in the holding's currency.
Both use the existing asset services. For transaction bookkeeping, you can
also opt into `propose_update_transaction_notes` and `propose_categorize`.
Categorization targets only the transaction IDs explicitly supplied.

An allowed proposal previews by default. An external token with a current
workspace write role can submit JSON `"apply": true` to commit. The client
is responsible for showing the preview and obtaining confirmation before that
call. A separate viewer-role user's token can still read and preview.
Successful applies log the tool, target IDs, workspace, user and a SHA-256
fingerprint of the token.

The reviewed set lives in `backend/mcp_server/registry.py`. The server logs
ignored configuration entries and responds to hidden tools with
`-32602 Unknown tool`. This includes new upstream write tools, deletes
(including recurring cancellation and account edits that can delete the
opening balance), payee merges and tax-ID replacement, rules that can rewrite
existing transactions, transaction edits that can update installment history,
and mutations of users, authentication, connections or provider credentials.
The create-payee rule applies to future processing. Transfer link/unlink
updates transaction links within Securo.

The [December 4 upstream audit](docs/fork-audit/AUDIT-2026-12-04-upstream-a0ac8e6.md)
covers two workspace-scoped routine reads and four routine proposals. The
proposals stay hidden even if named in `MCP_WRITE_TOOLS`. The in-app API can
still schedule routines, and a workspace owner can configure outbound MCP
servers. Keep the workspace server list empty and leave routines uncreated
or paused to disable those paths while keeping external MCP available.

### Database grants and rollback

The self-host role stays SELECT-only until a database owner explicitly enables
the corresponding writes. Apply the grants after the overlay's `db-roles`
job. Every run of that job resets privileges to the SELECT-only baseline.
Use your configured role name in place of `securo_mcp_ro`. For the two asset tools:

```sql
ALTER ROLE securo_mcp_ro SET default_transaction_read_only = off;
GRANT INSERT ON public.assets TO securo_mcp_ro;
GRANT INSERT ON public.asset_values TO securo_mcp_ro;
```

Add grants only for the tools you enabled. The existing SELECT grants cover
previews and readbacks. Reconnect MCP after grants change so new sessions use
the role's transaction mode.

| Enabled proposal | Additional privileges |
| --- | --- |
| `propose_create_asset` | `INSERT` on `assets` |
| `propose_add_asset_value` | `INSERT` on `asset_values` |
| `propose_update_transaction_notes` | `UPDATE (notes)` on `transactions`, including a paired leg |
| `propose_categorize` | `UPDATE (category_id, raw_data)` on `transactions`. Pending synced rows use `raw_data` to preserve user edits during sync. |
| `propose_link_transfer`, `propose_unlink_transfer` | `UPDATE (transfer_pair_id)` on `transactions` |
| `propose_create_category`, `propose_create_category_group`, `propose_create_payee_rule` | `INSERT` on `categories`, `category_groups`, or `rules` respectively |
| `propose_create_budget`, `propose_update_budget` | `INSERT` or `UPDATE` respectively on `budgets` |
| `propose_create_goal`, `propose_update_goal` | `INSERT` or `UPDATE` respectively on `goals` |
| `propose_create_payee` | `INSERT` on `payees` and `payee_mapping`, plus `INSERT` on `payee_tax_ids` when supplied |
| `propose_create_manual_account` | `INSERT` on `accounts`, plus `INSERT` on `transactions` for a nonzero opening balance |
| `propose_create_recurring_transaction`, `propose_update_recurring_transaction` | `INSERT` or `UPDATE` respectively on `recurring_transactions`, plus `INSERT` or `UPDATE` respectively on `recurring_transaction_category_lines` if creating or rescaling category lines |
| `propose_create_transaction` | `INSERT` on `transactions`, with additional grants for enabled features such as transfer matching and invoice reconciliation. |

Keep transaction creation off unless you review the active workspace
configuration. Matching can update `transactions.transfer_pair_id`. Shared
expenses can insert `transaction_splits` and `notifications`. Category
splits on creation can insert `transaction_category_lines`. Invoice
reconciliation can insert `invoice_allocations` and
`reconciliation_events` and update `invoices`. Suggestions use
`reconciliation_suggestions`. Transaction and recurring creation and
recurring updates can also upsert `fx_rates` when FX fetching is configured
and a rate is missing. Grant only the tables and operations your chosen path needs.

To revert, clear `MCP_WRITE_TOOLS`, rerun the overlay's `db-roles` job,
and recreate the MCP container. For a manually managed database role,
revoke the explicit write grants and set `default_transaction_read_only`
back to `on` before restarting MCP.

The baseline SELECT grant still covers `users`, including password hashes
and TOTP secrets. Revoking the table grant today breaks reads because MCP
auth and several tools load complete user rows. A follow-up should narrow
those queries and replace the table-wide grant with column-level grants.

## Self-hosting (`deploy/`)

The fork runs on one VPS reachable only over Tailscale. `deploy/` holds a Compose
**overlay** on top of upstream's `docker-compose.prod.yml` (which stays byte for byte
upstream) that applies the conditions of
[`docs/fork-audit/AUDIT-2026-11-29.md`](docs/fork-audit/AUDIT-2026-11-29.md):

| Path | What it does |
| --- | --- |
| `deploy/docker-compose.selfhost.yml` | Builds every image from this checkout, tagged `securo-fork-*:<SECURO_COMMIT>` (F-01). Forces off benchmarks, Tesouro Direto, plugins, email, SimpleFIN, OIDC, BrasilAPI and extra MCP servers (F-02); `REQUIRE_SECRET_KEY=true`; `REGISTRATION_ENABLED=false` (the first account is still created at `/setup`). Publishes the frontend (`:3000`) and the MCP server (`:8765`) on `SECURO_BIND_IP` (the Tailscale IPv4) and the API on `127.0.0.1:8000` only, never `0.0.0.0`. `AGENTS_ENABLED=true` so External MCP tokens can be minted; with no LLM connection configured it calls out to nothing. |
| `deploy/docker-compose.selfhost.yml` → `mcp-server` | Audit F-11. Replaces the inherited environment entirely: a `DATABASE_URL` for the SELECT-only role, the shared `AGENTS_MCP_JWT_SECRET`, and a throwaway `SECRET_KEY` of its own (`MCP_SERVER_SECRET_KEY`, never the app's). No provider secrets, no `REDIS_URL`, and only the `mcp` network, which it shares with the database and the API (for the in-app assistant) and nothing else, so no route to Redis, the Celery broker. Runs without the `agents` profile. |
| `deploy/db/mcp-readonly-role.sql` | Run by the one-shot `db-roles` service after every `migrate`. Reasserts role restrictions and grants SELECT on current and future tables, then removes all access to `instance_secrets` and `agent_mcp_servers`. The role can still read `users` (password hashes, TOTP secrets) because MCP auth and several tools load full user rows. |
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
curl -s http://$(tailscale ip -4):8765/health   # "tools": 28 with writes unset
```

Update: `git fetch && git checkout <new commit> && deploy/init-env.sh && docker compose up -d --build`
(re-run the delta audit below first). Host setup outside the repo (ufw allowing only
`tailscale0`, SSH key-only through Tailscale, unattended-upgrades) is described in the
deploy report, not automated here.

## Update procedure

1. Fetch both repositories, identify the upstream SHA and merge it on a branch
   from the fork's current main.

   ```sh
   git fetch origin main
   git fetch upstream main
   git switch -c sync/upstream-<short-sha> origin/main
   git merge --no-ff <full-upstream-sha>
   ```

2. **Re-apply / re-verify the divergence.** A merge conflict in `registry.py` or
   `main.py` is expected if upstream touched either file. Keep the write
   classifier, reviewed tool set and the shared exposure checks.
   Then, before anything is deployed:

   ```sh
   cd backend
   uv run pytest tests/test_mcp_read_only.py tests/test_mcp_opt_in_writes.py -q
   uv run pytest tests/ -q -k "mcp or agents"
   ```

3. **Re-run the delta audit on the new range**. See
   [`docs/fork-audit/`](docs/fork-audit/). Read `docs/fork-audit/AUDIT-*.md`, then audit
   `<old-audited-sha>..HEAD` again for: new outbound hosts (versus ADR 0016), new
   `postinstall`/`preinstall` scripts, new dependencies (`uv lock` / `package-lock.json`
   diffs), new GitHub workflows and changes to `install.sh`. Open a draft PR
   to fork main with the pinned SHA, audit and test evidence for owner review.

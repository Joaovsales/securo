# Upstream delta audit — 2026-12-04

## Scope and verdict

**GO-with-conditions** for the owner-reviewed fork build. The audited upstream range is
`efe7528293064a90049fe845d917a052b37e724b..a0ac8e6fddeca430d75cb1988b90fec76cb278b6`
(79 commits, 456 files). The fork merge base is `f42784ba86346a721c0bf4706078c72ad8dbb0ce`.
This updates the static review in [the November 29 audit](AUDIT-2026-11-29.md). The review
compared the source, manifests, migrations and lockfiles at both pins and checked the merged
fork separately. Tests used local fixtures and a disposable PostgreSQL instance.

Keep the conditions below before any deployment.

1. Use the fork-built images, Tailscale bindings and distinct secrets from the
   self-host overlay. Leave `MCP_WRITE_TOOLS` unset for external read-only MCP
   and run the overlay's `db-roles` job after migrations. Keep the existing
   outbound switches in the overlay off, including `PLUGINS_ENABLED`, and keep
   `AGENTS_EXTRA_MCP_SERVERS` empty.
2. With `AGENTS_ENABLED=true` for external MCP, leave each workspace's MCP server
   list empty and keep routines uncreated or paused. Remove any existing server
   to prevent owner-triggered checks. Leave voice input's provider unselected.
   Keep the in-app assistant unconfigured unless its model and its tool
   destinations are approved to receive workspace data. Base Compose defaults to
   `AGENTS_ENABLED=false`, which also disables the optional agents API and routine
   scheduling.
3. Keep the fork's `pdfjs-dist@6.5.438`. Plan for existing web sessions to require
   a fresh sign-in after upgrade. A password change leaves separately issued REST
   personal access tokens and external MCP JWTs governed by their own expiry and
   revocation controls.

## MCP tool inventory and database boundary

Comparison of all registrations in `backend/mcp_server/tools/` at the upstream
endpoints found six additions and zero renames or removals. The delta in
`tools/proposals.py` also changes the existing `propose_update_transaction` FX
preview. That tool remains write-classified and hard-denied.

| Added tool | Classification and fork exposure |
| --- | --- |
| `list_routines` | Read. Workspace-scoped query for routine instructions, schedules and the last run. |
| `read_routine_report` | Read. Workspace-scoped lookup for report content and run status. |
| `propose_create_routine` | Write. Proposal marker, `propose_` prefix and `apply` parameter. Hidden under every configuration. |
| `propose_update_routine` | Write. Same three markers. Hidden under every configuration. |
| `propose_delete_routine` | Write. Same three markers. Hidden under every configuration. |
| `propose_run_routine` | Write. Same three markers. Can enqueue work upstream. Hidden under every configuration. |

`registry.is_write_tool` classifies 31 writes. The shared exposure check used by
both protocol eras leaves 28 reads visible by default. All 31 writes return
`-32602 Unknown tool` in both eras with writes unset. The reviewed opt-in set is
unchanged. Its asset create and valuation proposals still have their preview,
role and explicit apply requirements. Closing an account now adds a live write
refusal in `mcp_server.auth.authorize_call` while the fork preserves the external
token fingerprint used for apply logging.

Reimbursement linking (#1776) adds scoped REST mutations in
`app/api/reimbursements.py`, with no new MCP registration. Knowledge document pin
and delete (#2063) tighten existing REST lookups by workspace and agent in
`app/agents/api/knowledge.py` and `app/agents/services/knowledge_service.py`.
`search_knowledge_base` remains a read tool. The reimbursement endpoints inherit
the REST personal access token's existing `/api/transactions` prefix mapping.
Reads require `transactions:read` or `transactions:write`, and the link replacement
requires `transactions:write` and a live workspace write role. Knowledge management
remains outside the personal access token route map. External MCP JWTs are a
separate credential and cannot call either set of REST paths.

Migrations 142–154 include new tables for workspace invitations, reimbursement
allocations, voice input settings, conversation read markers, workspace MCP
servers, routines and routine runs. The overlay grants SELECT to newly migrated
tables and resets explicit writes each time it runs. The two routine read tools
need only the existing SELECT policy. Migration 152 introduces credentials at
rest. Header secrets and plugin fields are encrypted, but a manual URL can hold a
credential in cleartext. The fork now revokes all access to `agent_mcp_servers`
from the standalone MCP role alongside `instance_secrets`. The built-in tools
have no query against that table. The app and its workers use their separate
database role for outbound MCP configuration.

The role can still read `users.hashed_password` and `users.totp_secret` through the
pre-existing table grant. `mcp_server.auth.authorize_call` loads a full user row,
and several tools do the same. No added token, response schema, MCP tool or log
includes these fields. The new session response discloses a password change stamp
and the 2FA path tests for an enrolled secret without returning it. Access to the
standalone MCP database role remains sensitive.

## Supply chain

- #2054 updates FastAPI 0.163.1 → 0.165.0, SQLAlchemy 2.0.57 → 2.0.58, Pydantic
  2.14.3 → 2.14.4 and its core wheel 2.50.4 → 2.50.5, Redis 8.1.0 → 8.2.0,
  PyOTP 2.12.0 → 2.12.1, pypdf 7.1.0 → 7.1.1, Ruff 0.17.5 → 0.17.6 and ty
  0.0.105 → 0.0.108. Package names, PyPI origins and artifact hash verification
  are unchanged. The application version moves to 0.24.0.
- #2050 updates Testing Library user-event, pins typescript-eslint at 8.72.2
  and updates existing dependencies including TanStack Query, React Router,
  Recharts, i18next browser detection, tailwind-merge and Vitest. Changed npm
  artifacts resolve from registry.npmjs.org with lockfile integrity hashes.
  No lifecycle entry is added to the app or the lockfile. `frontend/.npmrc`
  keeps `ignore-scripts=true`.
- #2049 updates uv 0.13.8 → 0.13.10 in the build image, lock helper and CI.
  The CI delta adds a local HTTP contract test for the nginx configuration.
  The CI workflow retains a read-only token. Base images remain tagged,
  and the unchanged Helm CI step still fetches kubeconform from a mutable
  upstream release URL.
- The upstream delta has no binary entries in Git's numstat and no checked-in
  executables, archives or opaque blobs. The dynamic-execution pattern scan
  surfaced test code and the task runner, with no added dynamic execution
  primitive in production application code. The install script is unchanged
  and was inspected without executing it. Gitleaks 8.30.1 reported zero leaks
  across the 79 upstream commits.
- `pip-audit` on the merged lock export reports advisories on cryptography
  46.0.7, ecdsa 0.19.2 and python-jose 3.5.0. All three are unchanged from the
  previous audit. MCP validates the configured issuer and audience and pins
  HS256. `npm audit --omit=dev` reports one affected package, `fast-uri@3.1.0`.
  `npm explain` traces it through Ajv and Workbox plus the optional Ajv peer
  of React Hook Form resolvers. The application uses Zod and has no import of the
  Ajv resolver. PDF.js has no advisory in this result. These are point-in-time
  advisory results.

## Outbound traffic and unattended operation

| Change | Destination and data | Gate |
| --- | --- | --- |
| #2202, ADR 0069 | HTTP MCP discovery and calls to a workspace owner's configured URL. Calls can send model-generated arguments containing workspace data. The server receives its configured headers, separate from Securo JWTs. | Agents enabled plus an owner-added server or installed enabled plugin. Discovery and owner checks can dial before a tool is enabled. Model calls require enabling that tool for the agent. |
| #2209, ADR 0070 | An unattended run contacts the selected LLM and any enabled external tools it chooses. Calls can have side effects at the remote service. | Agents enabled, a due active routine or a permitted Run now request, and a configured agent/provider. The minute-based beat job is installed with agents enabled. No routine is created automatically. |
| #2194, ADR 0066 | Audio is sent to the workspace's selected OpenAI-compatible transcription endpoint, using that connection's credentials. | Agents enabled and a workspace owner selects the transcription connection and model. Audio stays in memory during processing. |
| #2196, ADR 0067 | The configured agent model receives a normalized photo, bounded PDF text or rendered scanned pages. An approved external tool can then receive data derived from that input. | Agents enabled, a configured provider and a user submitting an attachment. |
| #2201, ADR 0068 | An accepted chat can continue calling its existing model and tools after the browser disconnects. | A user starts a chat. There is no new destination. |
| #2052 and #2102 | First access and workspace invitation links use the existing optional email relay. Invitations can also be shared by link. | Email configuration and an authorized user or operator initiating the action. |
| #2094 | The browser can navigate to an operator-configured account management URL. | Managed instance, configured URL and a user click. |

ADR 0016's original inventory predates these paths. ADRs 0066–0070 document the
agent additions explicitly. No new always-on outbound host or telemetry call
was identified. The overlay's empty instance server setting does not gate
workspace-managed servers. Owner-added manual servers can reach private
addresses by design. Plugin server URLs require HTTPS and a declared host,
and the transport checks public addresses at connection time. This is a new
trust boundary for a workspace owner. Only a separate allowlist or network
policy can constrain such a server's remote tool behavior.

Routine runs use the creator's current access and stop if that access is lost.
The in-app native proposal confirmation applies to Securo changes. External
services can carry out their tools' effects directly. Migration 154 enables the
six routine tools for existing agent configurations where no explicit choice
exists. The standalone fork MCP dispatcher still hides the four writes, and
existing routine reads expose instructions and reports to workspace members,
including external MCP tokens bound to that workspace. Keep sensitive data
out of routine instructions on workspaces used by outside MCP clients.

## PDF and authentication

- The chat's PDF preview uses a local blob URL opened by the browser's own
  viewer. Backend extraction uses pypdf and renders scan pages with the existing
  PDFium path. Bytes are bounded by the chat attachment caps, and message
  history stores only filename, kind and size. The configured LLM receives the
  extracted content. These paths do not invoke the frontend PDF.js worker.
- The transaction attachment viewer still uses fork-pinned PDF.js 6.5.438.
  [GHSA-hq66-cqwq-w95j](https://github.com/advisories/GHSA-hq66-cqwq-w95j)
  covers versions from 5.6.83 up to 6.2.108 and was fixed in 6.2.108. #2145
  corrects nginx's JavaScript content type for the worker's `.mjs` file in
  the container and Helm configuration. The MIME correction is independent
  of the dependency fix.
- #2052 allows operators to customize first-access mail and sign the account
  in after its initial password. `password_reset.reset_password` issues a
  session only for the first-access flow, using `session_service.issue_session`
  and preserving the 2FA step. This does not mint external MCP tokens.
- #2098 (`3a6d88d8`) stamps web session JWTs with the current password timestamp.
  `SessionJWTStrategy.read_token` rejects earlier or unstamped sessions.
  Password reset invalidates those sessions. External MCP tokens retain their
  distinct signing key, issuer, audience and lifetime, with live membership
  checks per call.
- `e6436bc4` adds `GET /api/auth/token-info`, a self-inspection endpoint for
  `sct_` personal access tokens. It returns the bound workspace and the current
  token's prefix, scopes, name and expiry. It adds no scope or mutation.
  Neither an ordinary web session nor an external MCP JWT can use it.
- #2102 requires invitations to be accepted by a signed-in account with the
  matching email. The database stores a token hash and expiry. Invitation
  routes remain closed to REST personal access tokens, and there is no MCP
  invitation tool. Current membership is still resolved on each MCP call.

The existing credential and deployment assumptions are in [FORK.md](../../FORK.md).

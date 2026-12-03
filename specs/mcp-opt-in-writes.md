# Fork MCP write tools

The fork exposes the existing 26 read tools by default. A server-side
`MCP_WRITE_TOOLS` comma-separated list may enable reviewed proposals.
Keep the existing classifier and share the exposure decision across both
protocols, dispatch and health. Ignore rejected names with a warning.

Delete and cancel tools with delete modes, merge tools, rules with
`apply_to_existing`, and identity or connection changes stay outside the
reviewed set. Categorization operates on explicitly supplied transaction IDs.
Only a JSON boolean `true` reaches the upstream apply gate as an apply request.
The existing external-token and current workspace role checks govern writes.

Add manual holding creation and append-only manual valuations using the
existing asset services and ASSETS module gate. Log successful applies with
tool, workspace, user, token fingerprint and target IDs.

Keep the self-host database role SELECT-only by default. Document table-level
grants, rollback, and recovery. Verify through MCP calls, run the backend
suite, and publish a fork-only draft against the fork's main branch.

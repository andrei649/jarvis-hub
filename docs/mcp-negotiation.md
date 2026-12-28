# Outbound MCP version negotiation

Nerva offers MCP `2025-11-25` in `initialize`. A server may select that revision or the supported older `2025-06-18` and `2025-03-26` revisions. Any other, missing, or malformed version fails the connection before `notifications/initialized`, tool discovery, or a tool call. Reconnect starts a new handshake; a previous connection's version is never reused. Streamable HTTP sends the selected version in `MCP-Protocol-Version` after initialization.

The older revision supports Nerva's tool, resource, prompt, and sampling paths. Nerva refuses server-initiated elicitation on that revision. Sampling and elicitation requests received before version agreement cannot reach the host. A failed reconnect closes the old transport; its tool list is kept only to route a later reconnect and is hidden from new model offers while disconnected. This compatibility does not enable the deprecated HTTP+SSE transport, loosen the owner-controlled HTTP flag, alter tool trust or approval checks, or retry a tool call after an ambiguous failure. A refused version appears as `unsupported_protocol_version` in the server's connection error.

Protocol basis: [MCP 2025-11-25 lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) and [Streamable HTTP transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

See the [independent consent trial](mcp-independent-consent.md) and [catalog change trial](mcp-catalog-change.md). Review runtime grants after reconnect. A refreshed credential cannot move a queued request to a replacement connection.

## Review the current tool before granting access

In desktop MCP settings, expand **Review tool inputs** for a write tool requiring
runtime consent. Check its current description, inputs and displayed cost. If the
listing changes while you decide, the panel reloads it and waits for another
decision. An older hub without definition identifiers needs an update before
this panel can grant access. Revocation remains available. Mobile stays frozen.

HTTP clients must read the tool's `definition_digest` from the owner-only
`GET /api/admin/mcp` listing and include that exact value with the reviewed
tool name in `POST /api/admin/mcp/{name}/consent`. Older callers that omit it
receive HTTP 422. A changed or removed definition returns HTTP 409. Fetch the
listing and ask for review again. Never retry a grant automatically with a new
digest. This check covers the listed description, schema and annotations.
Operators still need to trust the server implementation.

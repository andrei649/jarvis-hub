# MCP version negotiation, metadata and access

MCP has two kinds of protocol, and Nerva speaks both on stdio and Streamable HTTP:

- **Handshake** revisions `2024-11-05`, `2025-03-26`, `2025-06-18` and `2025-11-25`: the connection opens with `initialize`, which settles one version for it. Nerva offers `2025-11-25`; the server may select any of the four. If it refuses instead and its error lists the versions it supports (`error.data.supported`), Nerva sends `initialize` once more with the newest of the four on that list.
- **Stateless** revision `2026-07-28`: there is no handshake, session or ping. `server/discover` says what the server supports, and every request names its version, client and capabilities.

A server entry's `protocol` setting (`POST /api/admin/mcp`, or the saved list) picks the order:

| `protocol` | What is sent |
|---|---|
| `auto` (default) | `initialize`; if the server answers it with an error, one `server/discover` |
| `stateless` (also `modern`, `2026-07-28`) | `server/discover`, given five seconds; if the server is not stateless, `initialize` |
| `legacy` (also `handshake`) | `initialize` only |

Finding out what a server speaks sends only those two kinds of request, which have no effect. No tool is ever called to test compatibility. A server that answers the handshake with another, missing or malformed version, or shares no version, fails the connection before tool discovery with `unsupported_protocol_version`. The owner's MCP list shows the setting, the agreed version and the name the server gives itself. A server whose catalog is empty is connected and offers no tools; the list says how many tools your choice (or your `tools_allow` and `tools_deny` filter) hides, and how many are left out for the reason under [Headers](#headers-for-stateless-http-servers).

## Reconnecting

Reconnect starts a new negotiation; a previous connection's version is never reused. An HTTP server can be replaced or restarted without Nerva noticing. When it then refuses a call as invalid (JSON-RPC `-32600`, `-32020` or `-32022`), or with HTTP 400, 404, 405, 410 or 426 and no error that belongs to the agreed protocol, the call is reported as failed and not sent again. A server that is well can use the same answers for one bad argument, so Nerva then sends `ping` (to a stateless server `server/discover`), which has no effect. If that is answered, the connection stays; if not, the next use negotiates again at once. A failed reconnect closes the old transport; its tool list is kept only to route a later reconnect and is hidden from new model offers while disconnected.

Reconnecting never sends a tool call again. A call that never left, because the server could not be reached, is reported as `mcp_connection_lost`: it was not done, and what it would have cost is given back. When a write's answer is lost the caller reads `mcp_write_outcome_unknown` with `retry: false`; the action may have run, so check the destination; its cost is kept. The same is reported when a server answers a write with a kind of result this client does not know.

## Requests a server makes of the owner

A handshake server asks for sampling or elicitation with its own request in the middle of a call. Revisions `2024-11-05` and `2025-03-26` have no elicitation, so Nerva refuses it there. Requests received before version agreement cannot reach the host.

A handshake server over HTTP may also ask while no call runs. Nerva opens the event stream the protocol has for that when you turned `sampling` or `elicitation` on for the server, or when the server says that it tells of changed tools. The question goes to you as it does in a call, with the same limits: your answer, your refusal, or a cancel when you did not answer in time. At most two wait at once; one more is refused. A server that takes its question back takes the card with it. When a server says that its tools changed, they are read again at most once in ten seconds, and consent stays only for a tool whose definition is the same.

When that stream breaks off, Nerva opens it again after a wait that grows to a minute, from the last event the server numbered. It keeps trying when the server cannot be reached or refuses for now, such as with `409` while it still holds the broken stream. What the server asked in between arrives only if the server keeps its events and sends them again. If six tries in a row brought nothing because the server ended the stream at once or refused it, Nerva stops naming the last event. Being away or answering "not now" (`401`, `408`, `409`, `425`, `429`, `502`, `503`, `504`) does not count. Some answers change more than the wait:

- `401`: Nerva sends `ping`. If that is refused too, the sign-in is renewed as for a call, or, when only you can put it right, the connection ends. If only the stream is refused, the sign-in is renewed once for it.
- `404`, when the server had given a session: the session is over. Nerva connects again and the old questions leave your queue.
- `400`, `405`, `410`, `426`, or `404` without a session, from a server whose stream was open: Nerva sends `ping`, and connects again if the server no longer knows the connection.
- `405` or `501`: the server has no such stream, and Nerva does not ask for it again until the next connect. The same goes for any other refusal below `500` of a stream that was never open, except `401`, `408`, `409`, `425` and `429`.

If your answer to a question on that stream does not reach the server, it is sent again for up to five minutes while the connection lasts. The refusal of one question too many and the answer to a `ping` are sent once. After a stop, a cancel or a refusal goes out in its place. An answer that the server refuses, such as with `400`, is not repeated.

A stateless server may not send requests; one that does is ignored. It answers a call with `input_required` instead, having done nothing yet. Nerva puts the question to the same approval queue, under the same per-server `sampling` and `elicitation` settings and the same limit of two per call, then sends the call again with the answer. If the answer cannot be given or delivered, nothing was done and what the call would have cost is given back:

- `mcp_input_refused`: the owner rejected the question, let it expire or approved it without a field it requires, the setting is off (the default), or the server asked for more than the limit. A handshake server is told of a refusal, because its call is already running; a stateless one has not started and is not called to say so.
- `tool_authorization_changed`: access to the tool was taken back, or the server was disconnected, while the owner was asked.
- `mcp_connection_lost`: the server went away while the owner was asked. A stdio server that was started again meanwhile is another connection, and does not get the answer. An HTTP server has no connection to lose: if it can be reached when the owner answers, it gets the answer.

The same holds when the call is cancelled while the owner is asked. If the connection breaks after the answer was sent, the call may have run: it ends as `mcp_write_outcome_unknown` and its cost is kept. A call that the server answers with an error also keeps its cost.

A server waiting for the owner counts as in use: `idle_timeout_seconds`, `max_lifetime_seconds` and the keepalive leave it alone until the call is over.

## Headers for stateless HTTP servers

Each request repeats its version, method and target in `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name`. A tool can ask for an argument to be repeated in a header (`x-mcp-header`); a tool whose annotation breaks the specification's rules is left out of the list and logged.

None of this enables the deprecated HTTP+SSE transport, loosens the owner-controlled HTTP flag or alters tool trust and approval checks.

Protocol basis: [MCP 2025-11-25 lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle), [Streamable HTTP transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) and [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/basic).

## Metadata a server attaches

A tool result, a resource and a prompt can carry `_meta`. The keys a server's vendor adds (`com.example/trace`) reach the caller; the protocol's own (`io.modelcontextprotocol/...`, trace context) are left out. A key is judged as it reads once hidden characters are gone. The text is cleaned and scanned like everything else a server sends, and one result keeps at most 16,000 characters of it: an object that does not fit is dropped whole and the result says `meta_omitted`.

## When a client connects to this hub

Nerva's own MCP server answers `initialize` in the revision the client asked for, or offers `2025-11-25` when it does not speak that one. A request that names a revision it does not speak in `MCP-Protocol-Version`, `2026-07-28` included, gets HTTP 400 with the revisions it does, so a newer client can fall back to the handshake.

The hub answers other programs only while the owner lets it ([MCP_GUIDE.md](MCP_GUIDE.md#let-other-programs-ask-nerva)). With `mcp.oauth_required` on, as shipped, a client needs a token from `nerva mcp inbound token NAME`, the MCP page or `POST /api/mcp/token` (owner only). What a token opens is its scope: `mcp` (ask the agents), `mcp:read`, `mcp:events` or `mcp:owner` (`agents/core/mcp/scopes.py`). The answer carries a `token_id`. **MCP servers > Client tokens** lists the live ones and takes back one or all; over HTTP that is `GET /api/mcp/tokens`, `DELETE /api/mcp/tokens/{token_id}` and `DELETE /api/mcp/tokens`. A revoked token is refused from its next request on, also after a restart.

The hub keeps the id, client name, scopes and times of each token in `security/mcp_tokens.json` under its data folder, never the token. If that file is lost or damaged, every token with an id is refused; revoke all, then issue new ones. At most 256 can be live at once.

A token issued before tokens had ids is the exception. It keeps working until it expires or until you revoke all, and if the file is lost after that, one that has not expired is accepted again. The key that signs tokens is made at the first one and kept in the hub's encrypted store, so tokens outlive a restart.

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
digest. A `session_id` that no conversation has, or a `session_instance` that is not its current one, returns HTTP 404. This check covers the listed description, schema and annotations.
Operators still need to trust the server implementation.

# Independent MCP tool-catalog change proof

The H555 proof connects Nerva's outbound stdio client to a separate local server
running the official Python MCP SDK `mcp==1.22.0`. The SDK selects protocol
`2025-06-18` and records every inbound `tools/call` request before its own
argument validation. Each receipt is flushed and synced. All marker values are
synthetic. The test contacts no account or external service.

| Check | Result at Nerva | SDK receipt |
| --- | --- | --- |
| Malicious description | Tool quarantined, absent from model offer, direct call denied | None |
| Exact definition release | Released tool offered and called | `released` |
| Changed argument schema on reconnect | Old release yields `definition_changed` quarantine and blocks the call | None |
| Changed schema after fresh config load | Saved old release still blocks the call | None |
| Read-only trust | Write tool withheld and denied, read tool succeeds | `read-only-probe` only |
| Unchanged queued ToolRPC approval | Executes after approval | `current` |
| Stale bridge offer after schema change | Cannot queue a card until refreshed | None |
| Changed schema, old queued approval | Denied before and after bridge resync | None |
| Changed schema, unbound approval | Denied | None |
| Changed schema, fresh approval | Executes | `fresh` |
| Write tool becomes read-only | Old bound or unbound write card denied, fresh read succeeds | `new-read` only |
| Read tool becomes write-capable | Old read offer cannot call it, fresh write queues an approval | `new-write` only after approval |
| Unchanged read after supervised recycle | Reconnect succeeds and the read still works | `recovered-read` |

The changed schema keeps the tool name and description but adds an optional
`scope` argument. That changes the raw definition digest. A release for the old
malicious definition cannot release the new one. For ToolRPC writes, the card's
existing `class` field carries a digest of the reviewed definition, the server's
address or command, and its grant id, which an edit, a revoke, a sign-in, a
sign-out or a remove-and-add-again changes. Execution derives it again from the
current server. The bridge also passes the digest to Nerva's
last outbound dispatch check, so a reconnect between the card check and the
send cannot reuse the old approval.

A reconnect clears runtime grants. A catalog refresh on the same connection
keeps grants only for unchanged definitions. Previously queued MCP approvals
without a definition must be reviewed again. If the catalog refreshes or the
owner revokes access while a request waits for the transport, Nerva can refuse
other queued calls on that server too. Check the listing before submitting a
fresh request. Revocation cannot undo a request already sent.

The ordinary CI regression uses the Nerva test environment. It also checks
installation through the admin catalog. A synthetic manifest with a valid
hash passes preview. The shared launch policy refuses its command on confirmed
install. The test checks that no server is saved or started and no secrets
are stored.

`tests/test_h555_catalog_across_restart.py` starts one hub twice on the same data
and applies the same checks to a malicious catalog entry and to a definition
that changed while the hub was down. It runs in ordinary CI with a scripted
stdio server.

| Before the restart | After the restart |
| --- | --- |
| Catalog entry with a forbidden command refused at install | The same command added to the saved list, bare or behind `env`, refused at spawn for the same reason |
| Clean tool offered and called | Now lists a malicious description: withheld with the finding that another tool got on first sight |
| Malicious tool withheld, then released by the owner | Its schema changed: the release no longer applies and the call is refused |
| Clean tool offered | Unchanged: still offered and called |

The scan sees a definition, not intent. A changed definition with nothing
malicious in it is offered again, and any approval given for the old one no
longer runs.

```powershell
python -m pytest tests/test_h554_mcp_outbound_gate.py tests/test_h555_mcp_guard.py -q -p no:cacheprovider
```

The CI job `mcp-independent-peer` runs the process-level proof. To run it
yourself, use a separate SDK interpreter. Nerva's runtime dependencies do not change.

```powershell
$scratch = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
py -3.12 -m venv (Join-Path $scratch 'sdk-venv')
$sdkPython = Join-Path $scratch 'sdk-venv/Scripts/python.exe'
& $sdkPython -m pip install --require-hashes -r tests/fixtures/mcp_sdk_peer/requirements.lock
$env:NERVA_MCP_SDK_PYTHON = $sdkPython
$env:JARVIS_HOME = Join-Path $scratch 'nerva-home'
$env:JARVIS_USER_HOME = Join-Path $scratch 'user-home'
$env:HOME = $env:JARVIS_USER_HOME
$env:USERPROFILE = $env:JARVIS_USER_HOME
$env:JARVIS_TESTING = '1'
$env:PYTHON_DOTENV_DISABLED = '1'
python -m pytest tests/test_h555_independent_catalog.py -q -p no:cacheprovider
```

Without `NERVA_MCP_SDK_PYTHON`, pytest skips these process-level
checks. They do not prove protection against a hostile same-user process,
Streamable HTTP behavior, or every possible form of prompt injection. The
scanner's individual patterns and the admin catalog installation path have
separate tests.

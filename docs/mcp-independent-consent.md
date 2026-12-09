# Independent outbound MCP consent proof

H554 was exercised against the official Python MCP SDK `mcp==1.22.0`, running as
a separate local server over stdio and loopback Streamable HTTP. The HTTP
trial runs twice, once with event streams and once with JSON responses.
Nerva's real `MCPServer.connect()` and
`MCPServer.call_tool()` performed the `initialize`, `tools/list`, and
`tools/call` exchanges. The SDK selected protocol `2025-06-18`. No Nerva
transport or policy method was replaced in this test.

The SDK server records each incoming tool request before argument validation
and dispatch. It flushes and syncs its own file. The test checks receipts during
the run and again after shutdown. Successful reads at both ends establish that
each connection worked. Each run produced exactly seven receipts containing
only allowed markers. No
account, external service or real charge is involved.

| Case | Nerva result | SDK receipt |
| --- | --- | --- |
| Read control | Tool response | `read` and `end` |
| Write without consent | `consent_required` | None |
| One-use consent | First call succeeds. Second returns `consent_required` | `once` only |
| Session expires | First instance succeeds. Changed `session_instance` returns `consent_required` | `session` only |
| Revoke | Call before revocation succeeds. Next returns `consent_required` | `before-revoke` only |
| Spend ceiling | Two $0.25 calls succeed. Third exceeds the $0.50 chat ceiling | `budget-one`, `budget-two` only |

Here **expires** means the session grant stops matching after a session instance
change. It does not claim a wall-clock timeout. The budget uses configured synthetic prices.

Run the optional proof with an isolated SDK interpreter. The production Nerva
environment needs no new dependency. Run these commands in a disposable PowerShell session with the project test
environment active. Close the shell afterwards to discard the test settings.

```powershell
$scratch = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
py -3.12 -m venv (Join-Path $scratch 'sdk-venv')
$sdkPython = Join-Path $scratch 'sdk-venv/Scripts/python.exe'
& $sdkPython -m pip install 'mcp==1.22.0'
$env:NERVA_MCP_SDK_PYTHON = $sdkPython
$env:JARVIS_HOME = Join-Path $scratch 'nerva-home'
$env:JARVIS_USER_HOME = Join-Path $scratch 'user-home'
$env:HOME = $env:JARVIS_USER_HOME
$env:USERPROFILE = $env:JARVIS_USER_HOME
$env:JARVIS_TESTING = '1'
$env:PYTHON_DOTENV_DISABLED = '1'
python -m pytest tests/test_h554_independent_mcp.py -q -p no:cacheprovider
```

With `NERVA_MCP_SDK_PYTHON` unset, pytest skips these optional trials. The
HTTP fixture binds a temporary loopback port and enables the HTTP client for
that test only. Existing
H554 tests separately cover ToolRPC approval cards and the Action Kernel. This
proof begins at Nerva's outbound client, so it does not re-prove those upstream
gates. Hostile server isolation, remote TLS and live paid providers remain
outside the trial.

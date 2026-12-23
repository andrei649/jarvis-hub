# MCP servers: the catalog, installing, and signing in

Nerva can talk to MCP servers (tools other programs and services offer). Since G9 (2026-11-10)
you can pick one from a reviewed catalog instead of typing its details, install it after reading
exactly what will run, and sign in to a remote server that uses OAuth. Rows: H549 (catalog,
install, deep link), H550 (OAuth sign-in), H692 (sign-in when the browser and the hub are on
different machines).

## Where

- **HUD:** Console → Interop → **MCP Servers** (`/v2/console/mcp`). Your servers, each with its
  transport, how it signs in, which of its secrets are set (names only), connect, disconnect,
  remove, sign in and sign out; below, the catalog with a search.
- **CLI:** `nerva mcp catalog [--search Q]`, `nerva mcp install <name> [--as NAME] [--input K=V]
  [--yes]`, `nerva mcp login <server> [--port N] [--no-browser]`. All need the admin token.
- **Routes (admin):** `GET /api/admin/mcp/catalog?q=`, `POST /api/admin/mcp/catalog/preview`,
  `POST /api/admin/mcp/catalog/install`, `GET|DELETE /api/admin/mcp/{name}/oauth`,
  `POST /api/admin/mcp/{name}/oauth/start`, `POST /api/admin/mcp/{name}/oauth/callback` (relay).
  The browser returns to `GET /api/oauth/mcp/callback` (no token on a redirect; see below).

## The catalog

66 manifests from Hermes Agent's `optional-mcps/` (pin `9c0560f8`), vendored byte-identical as
data under `agents/vendor/hermes/optional-mcps/` with a `MANIFEST.json` row each
(`scripts/hermes_vendor.py mcp-catalog`, see `docs/hermes/ADOPT_LANE.md` → slice 5). Nerva
re-reads each file against its row every time the catalog is listed: a file whose bytes differ
is listed as `tampered` and cannot be installed. Each entry also shows `future_manifest` (a newer
manifest version), `invalid` or `unsupported` (a bootstrap step such as `git clone` + commands,
which Nerva does not run) with the reason. At this pin all 66 are remote HTTP servers: 56 use
OAuth (n8n also asks for your instance's URL at install), 10 need no account.

## Installing

1. **Preview.** The hub builds the plan: what will run (`spawn on this hub: <command line>` for a
   local server, `connect over HTTPS to <url>` for a remote one), the environment it gets, the
   names of the secrets it needs, the trust tier (`read-only`: only tools the server marks
   read-only can be called; change it later), the tool filter the manifest suggests, and the
   vendor's notes. The plan has a digest.
2. **Confirm.** The HUD's Install button stays off until you tick "I have read what will run";
   the CLI asks `Install it? [y/N]` (`--yes` is that answer for a script you read). The install
   request carries the plan's digest: if anything that would run differs from what you saw, the
   hub answers `plan_changed` with the new plan and installs nothing.
3. **Secrets.** Typed once (password field; the CLI reads them without echo), stored encrypted in
   the hub's secret store as `mcp.secret.<server>.<NAME>`, given only to that server (its spawn
   environment, or a header template such as `Bearer ${MCP_X_API_KEY}`), never written to the
   server config, never shown again, and deleted when you remove the server. The secret broker
   treats these names as internal: no `{{secret:…}}` handle reaches them.
   **A local server that would hold a real key is not started** (`raw_credential_refused`), so
   before the first connect choose one of two ways (H493). It can use its key without holding it:
   bind the key in the setting
   `security.credential_bindings`, for example
   `WEATHER_API_KEY https://api.weather.example header=X-API-Key base_env=WEATHER_API_URL`. The
   server then finds a token in `WEATHER_API_KEY` and an address on this machine in
   `WEATHER_API_URL`; it sends its requests there and the hub adds the key, for that service
   only. This needs a server that lets you set its service address; the rules are in
   `docs/hermes/code-execution-guide.md`. For a server that cannot do that, or whose key signs
   its requests, add the server's name to `security.raw_key_servers`: it then receives its keys
   themselves, and the network monitor lists it as holding them. `security.refuse_raw_child_keys`
   off lets every server start that way. A local server runs as the hub's own user, so this
   keeps a key out of its environment and command; it does not confine a hostile program.

   **What counts as a real key.** In the server's environment and among the arguments of its
   command, these stop it: a value the hub already knows as a key; a vendor's key format; a value
   behind a name that ends in what it is (`…_KEY`, `…_TOKEN`, `…_PASSWORD`, `--api-key …`,
   `--token=…`, `?api_key=…`, `{"apiKey": "…"}`) from 4 characters; one with letters and digits,
   from 8, behind a name that only contains such a word (`REPO_AUTH`); a `Bearer`, `Basic` or
   key header; the password in `scheme://user:password@host`; a long random part of an address
   (mixed upper and lower case with digits, or any long one in a `…WEBHOOK…` variable). A path, a plain
   address, `${PLACEHOLDER}`, a count, or a name that says something else (`AUTH_TYPE`,
   `SESSION_NAME`) does not.
   **Not recognised**, unless the hub knows the value from elsewhere: a key with no known format that
   stands alone, behind a one-letter option (`-k …`) or behind a name that does not say so; one
   made of letters only behind a name like `REPO_AUTH`; a lower-case random part of an address; a
   key inside an encoded value; and a key in a file the command names.

   A key written in the command cannot be bound, because the program reads it from there. If the
   program can read it from a variable, take it out of the command, set the variable for the hub,
   name it in `JARVIS_MCP_STDIO_ALLOWED_ENV`, and bind it as above.
4. **Nothing starts.** An installed server connects (a local one is spawned) only when you press
   connect. A remote server needs `JARVIS_MCP_HTTP_CLIENT=1` on the hub, as before.

An install goes through the same path as adding a server by hand: refused in safe mode, for a
name the load set holds, when an administrator pinned `mcp.servers` (managed configuration, 409
`managed`, audited), under the emergency stop, and for a name already in use (never overwritten:
install under another name). Every install writes an `mcp.install` row to the intent log (command
or URL, environment names, secret names, digest; never a value). Writes must come from Nerva's own
page (a cross-site request is refused, a non-JSON body is 415), because the admin guard trusts
loopback on a default install.

## Install links

`/v2/console/mcp?install=<catalog name>` opens the install card for a catalog entry.
`/v2/console/mcp?link=<name>&config=<base64 JSON>` opens it for a vendor's server that is not in
the catalog (`{"command": …, "args": […], "env": {…}}` or `{"url": …}`, at most 32 KB). A link is
inert: it only fills the card you then read and confirm. A link's environment **values are
dropped**: each name becomes a secret you type, so a link cannot plant a value; names that steer
an interpreter (`PATH`, `NODE_OPTIONS`, `LD_PRELOAD`, `PYTHONPATH` …) and any `headers` are
refused. The card says the server is not from the reviewed catalog.

**Names an install never stores (H270).** What an install stores as a server's environment (a
manifest's settings and inputs, a link's names) meets the same list as the Integrations and
Channels panels (`persistent_write_refusal` in `agents/core/code_env.py`): a program the server
would launch or the shell it uses (`EDITOR`, `PAGER`, `BROWSER`, `SHELL`, `SSH_ASKPASS`),
anything git reads (`GIT_*`, such as `GIT_ASKPASS` or `GIT_CONFIG_COUNT`, which can set
`core.sshCommand`), where its traffic goes (`HTTPS_PROXY` …) and the hub's own configuration
(`JARVIS_*`, `NERVA_*`, `HERMES_*`, `DEV_MODE`). The preview refuses such a link (`invalid_link`,
naming the variable) and installs nothing; a manifest that asks for one is listed `invalid`. A
saved server that holds such a name anyway (an older build, a hand edit) is not started: connect
reports `config_refused:env_write_refused`. A server your editor hands over for one session, and
a command line you type yourself, keep the narrower launch list.

## Signing in (OAuth)

For a remote server that requires it (`auth: oauth`), press **sign in** (or `nerva mcp login`).

- **Discovery.** The server's protected-resource metadata (RFC 9728) names its authorization
  server; the metadata's `resource` must be the server's own origin. The authorization server's
  metadata (RFC 8414 or OpenID) must name itself as issuer. Endpoints must be https (http only to
  a loopback or private address literal). A server that lists PKCE methods must offer S256.
- **Who Nerva is.** Dynamic client registration (RFC 7591) when the server offers it, as a public
  client, remembered per redirect address; otherwise a client the manifest pins, or one you set
  when you add the server (`oauth: {client_id, scope, client_secret}`; the secret goes to the
  secret store).
- **The flow.** Authorization code with PKCE (S256), a random state and the server URL as the
  RFC 8707 resource. At most 8 sign-ins wait at once, each for 5 minutes.
- **Tokens.** In the secret store (`mcp.oauth.<server>.*`), never in settings or the config. The
  access token is sent only to the server's own origin (a mismatch refuses the connect,
  `token_origin_mismatch`), refreshed a minute before it expires, and refreshed once when the
  server answers 401 mid-session (other calls refused with the same token wait for that refresh
  and reuse it; the refused call is retried once, safe because a 401 means nothing ran). A failed
  refresh (`invalid_grant`) asks you to sign in again. **Sign out** and **remove** revoke the
  tokens at the server (RFC 7009, best effort) and delete them.
- **Audit.** Each sign-in writes `mcp.oauth.sign_in` to the intent log (server, issuer, scope,
  expiry, how it came back); sign-out writes `mcp.oauth.sign_out`. Never a token.
- **E-stop.** Engaged, it refuses starting a sign-in, redeeming a callback and refreshing; sign-out
  and remove then delete the tokens without contacting the server (`revoked: "skipped_estop"`).
- **Where requests may go.** Every OAuth endpoint must be https, or a loopback/private address
  only when the MCP server itself is on that same host; never the hub's own address or a loopback
  address on the hub's port. So a public server cannot point registration, token or revocation
  requests at your hub's admin API.
- **Mix-up defence.** The authorization, token, registration and revocation endpoints must be on
  the issuer's own host or registrable domain; an `iss` in the response (RFC 9207) must name that
  issuer and is required when the server says it sends one. The first issuer a server signed in
  at is remembered (past sign-out); a different one is refused until you remove and re-add the
  server. The HUD and CLI show the host your browser is sent to.
- **Vendors without registration.** A manifest's client id (Asana's `ASANA_CLIENT_ID`, typed at
  install) is kept with the server; its exact return address (`http://localhost:27890/callback`)
  is required, so such a server signs in through `nerva mcp login` only.

### When the browser is not on the hub's machine (H692)

The browser has to come back somewhere after you approve. Three ways, none of which lets anyone
but you finish your sign-in:

1. **Back to the hub** (the HUD's default): the redirect is the hub's own address as your browser
   reached it, `…/api/oauth/mcp/callback` (https, or plain http only on loopback: a code must not
   cross the network in clear text). A redirect carries no admin token, so the start also set
   an HttpOnly cookie on that path holding a random **binding**; the hub redeems the code only
   with the waiting state and that binding, compared in constant time, once. A browser without
   the cookie gets "this sign-in was not started from this browser" and the sign-in keeps waiting.
2. **A loopback relay** (`nerva mcp login`): the CLI listens once on `127.0.0.1:<port>` on your
   machine, passes `http://127.0.0.1:<port>/callback` as the redirect, and relays only `code` and
   `state` (with the binding from the start) to the hub. It closes on the first return, Ctrl-C or
   after five minutes. Only the hub exchanges the code.
3. **Paste** (HUD): when the browser cannot reach the hub's address, paste the address it ended
   on; the panel relays its code and state with the binding.

The redirect is always either the hub's own callback route or a loopback address with a port of
1024 or more and a short plain path (no query, fragment or user info). The hub never redirects
anywhere itself, so the callback is not an open redirect.

## Limits

- No probe and tool checklist right after install: connect, then narrow tools with the trust tier
  and filters.
- No `nerva://` link registered with the operating system; install links are HUD addresses.
- No Client ID Metadata Document identity, no pinned loopback ports for a first-login exact match,
  no token-endpoint user-agent override.
- The catalog's `suggest` keywords and hosts are listed but do not drive suggestions in chat.
- The Gmail/Calendar/Spotify connectors keep their fixed loopback redirect; the relay serves MCP
  sign-in.
- Tested against a fake authorization server and a fake MCP server only; no live sign-in was made.

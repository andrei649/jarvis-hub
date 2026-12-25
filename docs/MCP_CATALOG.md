# MCP servers: the catalog, installing, and signing in

New to MCP, or something does not work? Start with [MCP_GUIDE.md](MCP_GUIDE.md): when to use it, a tutorial, and
letting other programs ask Nerva. This page is the reference for the servers Nerva connects to.

Nerva can talk to MCP servers (tools other programs and services offer). Since G9 (2026-11-10)
you can pick one from a reviewed catalog instead of typing its details, install it after reading
exactly what will run, and sign in to a remote server that uses OAuth. Rows: H549 (catalog,
install, deep link), H548 (tools shown and chosen before a server is saved), H550 (OAuth sign-in), H692 (sign-in when the browser and the hub are on
different machines).

## Where

- **HUD:** Console → Interop → **MCP Servers** (`/v2/console/mcp`). Your servers, each with its
  transport, how it signs in, which of its secrets are set (names only) and what keeps it down;
  add, test, edit, choose its tools, connect, refresh tools, log, revoke, disconnect, remove, sign
  in and sign out; below, the catalog with a search.
- **CLI:** `nerva mcp catalog [--search Q]`, `nerva mcp install <name> [--as NAME] [--input K=V]
  [--yes] [--tools A,B] [--trust read-only|full]`, `nerva mcp login <server> [--port N]
  [--no-browser]`, and the verbs under "Managing a server" below. All need the admin token.
- **Routes (admin):** `GET /api/admin/mcp/catalog?q=`, `POST /api/admin/mcp/catalog/preview`,
  `POST /api/admin/mcp/catalog/reviews`, `POST /api/admin/mcp/catalog/install`,
  `POST /api/admin/mcp/reviews` (a server you type), `POST /api/admin/mcp/{name}/review` (an installed
  one), `POST /api/admin/mcp/reviews/{id}/probe|install`, `DELETE /api/admin/mcp/reviews/{id}`,
  `GET|DELETE /api/admin/mcp/{name}/oauth`,
  `POST /api/admin/mcp/{name}/oauth/start`, `POST /api/admin/mcp/{name}/oauth/callback` (relay).
  The browser returns to `GET /api/oauth/mcp/callback` (no token on a redirect; see below).

## Managing a server

The HUD panel and `nerva mcp` use the same routes.

| What | HUD | CLI | Route |
| --- | --- | --- | --- |
| Test before saving | add a server → test | choosing its tools is the test | `POST /api/admin/mcp/probe` |
| Test a saved server, or an edit of it | edit or test → test | `test NAME`, `edit … --test` | `POST /api/admin/mcp/{name}/probe` |
| Add, with the tools you choose | add a server → choose its tools… | `add NAME --url U` or `--command C`, `[--tools A,B]` | `POST /api/admin/mcp/reviews`, then `…/reviews/{id}/install` |
| Choose its tools again | choose tools… | `choose NAME [--tools A,B] [--trust …]` | `POST …/{name}/review`, then `…/reviews/{id}/install` |
| Edit | edit or test → save | `edit NAME …` (alias `configure`) | `PATCH /api/admin/mcp/{name}` |
| Connect again | reconnect | `connect NAME` (alias `reconnect`) | `POST …/{name}/connect` |
| Read the tool list again | refresh tools | `refresh NAME` | `POST …/{name}/refresh` |
| Failures | log | `logs NAME`, `list` | `GET …/{name}/log` |
| End its access | revoke… | `revoke NAME [--credentials]` | `POST …/{name}/revoke` |

**A test** connects, lists the tools and closes. Nothing is saved, no tool is called and a typed
secret is not stored. A local server's program does start on the hub. At most two tests run at
once. The emergency stop, the kill switch, safe mode and managed configuration refuse it, for a
saved server too, changed or not. The rule for real keys (point 3 below) holds in a test as well:
the program gets a token for a bound key, and is not started when it would hold a real one.

**A failure has a class**, in the panel, the CLI and the reply (`failure.class`):

- `auth`: the server refused the sign-in or the key (401, 403), a sign-in expired, or a key is
  not set. Sign in or type the key again. Nerva then stops: a server that denied access is not
  connected again by itself, nor by a tool call, until you connect it, edit it or sign in, or the
  hub starts again. A sign-in is renewed once first; only a renewal that got no clear answer is
  tried again later.
- `configuration`: the address, the command or a Nerva setting is wrong (404, a redirect, a page
  that is not MCP, an untrusted certificate, a program that is missing or ends at once).
- `outage`: the settings may be right, the server does not answer (nothing listens, no DNS
  answer, a timeout, 429, 5xx). Nerva keeps trying a server you connected.
- `incompatible`: it answers with an MCP version or a tool list Nerva cannot use.
- `stopped`: the emergency stop, the kill switch, or you disconnected it.

`nerva mcp connect` and `test` exit 1 on a failure and print the class first.

**Refused during use.** A 403 to one tool call is reported for that call and the server stays
connected. A 401 to a server that was sent a key or a sign-in, which cannot be renewed, ends the
connection as above.

**Whether a local server is well** is asked with `ping`, once a minute. One that does not support
`ping` keeps its tools: its refusal is an answer. After any other error Nerva reads its list of
tools instead. A tool is never called to check a server.

**Beside each server** the panel shows its origin (the catalog entry and its pinned commit, a
link, edited since, or added by you), the scopes and the account of its sign-in, its health with
the last failure since the hub started, what its calls cost, and revoke. The account is the one the
authorization server names in an `id_token`; most name none, and the panel then says "not
reported", as it does for the scopes of a key. No token is shown.

**The log** holds the last 50 connection events since the hub started, the refused calls, and the
last lines a local server wrote to its error output, or a remote one's words when it refused the
connection. The values that connection was given (secrets, environment, headers, tokens, and hub
variables you let through with `JARVIS_MCP_STDIO_ALLOWED_ENV`) and every known key format are
masked, also after the key was deleted, replaced or signed out. With
`JARVIS_MCP_STDIO_ENV_BASELINE=0` a local server gets the hub's whole environment, and every value
in it is masked except the ones the baseline would have passed on (`PATH`, `HOME` and the like).
Log and values are kept in memory only, until the next connect. A value of fewer than four
characters is not masked, and a program that prints its key in another encoding is not caught.

**An edit** changes only the fields sent. It carries the `revision` the form was opened on; a
server changed since answers 409 `changed_elsewhere`. When the web origin, the command or the
working folder changes, the stored secrets are deleted (unless you tick "give … to the new
address too", `keep_secrets`), and the OAuth sign-in, the released tool definitions and the
guests' shares always end. On the same address, changing how the server signs in from OAuth to a
key or to nothing signs out and drops its OAuth client settings. A connected server is connected
again. A key is accepted for a plain `http` address only on your own network.

**Variables written into the settings.** A local server's variables are its keys: you give them by
name on the form or with `--secret`, and their values are kept in the encrypted store. The list of
servers (`mcp.servers`) can also be written without the page, with `nerva config set`, by a restored
backup or by hand, and such an entry may carry `env: {NAME: value}`. When the hub starts it moves each
value into the store under that server, leaves only its name in the settings, and records the move
(`mcp.env_moved`, names only). Copies of the settings made before, such as a backup, still hold the value.
What cannot be moved stays in the entry as it was and the server is not started. The page and
`nerva mcp logs` then name the variable and why: a name a server may not set, a value that is not one
line of text or that names another variable (`${GITHUB_TOKEN}`), a different value already stored, a
store that cannot be written, a remote server, which has no environment. Type it as a key, or remove it
on the form or with `nerva mcp edit <server> --remove-secret NAME`. `/reload_mcp` changes nothing while
an entry declares such a variable: restart the hub. In a managed configuration the hub moves nothing;
the administrator puts the variable in the hub's environment and names it in
`JARVIS_MCP_STDIO_ALLOWED_ENV`.

**What ends a grant.** Each server runs under a random grant id, which an edit, another choice of tools, a revoke, a
sign-in, a sign-out and a remove-and-add-again change. An approval card names it, so a card approved before
the change cannot run after it, even when the tool did not change. Revoke also disconnects the
server and clears consents, released definitions and guest shares; `--credentials` deletes the
stored secrets and signs out too. A request already sent cannot be taken back.

When a part of that cannot be done (a full disk, say), the answer is `ok: false`, the command exits
1 and `incomplete` names what is left: `signed_out` (the sign-in is still stored and can still be
used), `secrets_removed`, `shares_withdrawn`, or `settings` (the change was not saved, so the next
start of the hub undoes it; after a sign-out, that is the new grant id only). The server is
disconnected all the same; repeat the command once the hub can write its data folder. Where an
administrator manages the server list, an edit, a revoke and a removal are refused; a sign-out
works, but its new grant id lasts until the next start, so deny the approval cards that still
wait. A server whose secrets, sign-in or shares could not be removed stays in the
list, so its removal can be repeated. An edit whose secrets cannot be stored is not saved, and
leaves the stored secrets and the sign-in as they were. When the sign-in was deleted here but its
issuer did not confirm the end of every token, the message says so: end the access in your account
there.

**Secrets** of a server you add by hand: `secrets: {NAME: value}` (a null removes one in an edit).
A local server gets them in its environment; a remote one with `auth: api_key` takes `API_KEY` in
`key_header` (default `Authorization: Bearer`). The CLI asks for each `--secret NAME`; a value on
the command line is refused.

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
2. **Confirm.** The HUD's button stays off until you tick "I have read what will run"; the CLI
   asks `Start it and list its tools? [y/N]` (`--yes` is that answer for a script you read). The
   request carries the plan's digest: if anything that would run differs from what you saw, the
   hub answers `plan_changed` with the new plan and starts nothing.
3. **Secrets.** Typed once (password field; the CLI reads them without echo). The hub keeps them in
   memory while you look, and stores them only when you install: encrypted, in its secret store, as `mcp.secret.<server>.<NAME>`, given only to that server (its spawn
   environment, or a header template such as `Bearer ${MCP_X_API_KEY}`), never written to the
   server config, never shown again, and deleted when you remove the server. The secret broker
   treats these names as internal: no `{{secret:…}}` handle reaches them.
   **A local server that would hold a real key is not started** (`raw_credential_refused`), so
   before you check it choose one of two ways (H493). It can use its key without holding it:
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

   **Its network.** While you refuse websites (`security.website_blocklist`) or list the only hosts
   programs may reach (`security.child_network_hosts`), a local server's connections are held to that.
   A server that connects without the proxy variables (a database driver, an older library) then
   reaches nothing, and on a machine that cannot hold it, it is not started
   (`child_network_not_held`). Add `mcp:NAME` to `security.child_network_open` to give that server the
   machine's own network again. See `docs/EGRESS_INVARIANTS.md`.

   **What counts as a real key.** In the server's environment and among the arguments of its
   command, these stop it: a value the hub already knows as a key; a vendor's key format; a value
   behind a name that ends in what it is (`…_KEY`, `…_TOKEN`, `…_PASSWORD`, `--api-key …`,
   `--token=…`, `?api_key=…`, `{"apiKey": "…"}`) from 4 characters; one with letters and digits,
   from 8, behind a name that only contains such a word (`REPO_AUTH`, `{"apiKeys": ["…"]}`); a
   `Bearer`, `Basic` or key header; the password in `scheme://user:password@host`; a long random
   part of an address (mixed upper and lower case with digits, or any long one in a `…WEBHOOK…`
   variable). Options are read the same way inside a variable (`SERVER_ARGS="--api-key …"`) and in
   a list in JSON. A path, a plain address, a page's title and a Google document's number in an
   address, `${PLACEHOLDER}`, a count, or a name that says something else (`AUTH_TYPE`,
   `SESSION_NAME`, `CLIENT_ID`, `KEY_ID`) does not.
   **Only when it is long.** `SORT_KEY`, `CACHE_KEY`, `PRIMARY_KEY` and the like, and `SESSION`, stand
   before an ordinary word as often as before a key. There a value counts from 16 characters, with
   letters and digits. After an option that mostly takes no value (`--use-token …`), and when the
   value begins with `--`, it counts from 8 with letters and digits; so `--token --http2-only` stops a
   server that means two switches.
   **Not recognised**, unless the hub knows the value from elsewhere: a key with no known format that
   stands alone, behind a one-letter option (`-k …`) or behind a name that does not say so; one
   made of letters only behind a name like `REPO_AUTH` or after `--use-token`; a short one behind
   `SORT_KEY`, `SESSION` and their like; a lower-case random part of an address; a key inside an
   encoded value; and a key in a file the command names.

   A key written in the command cannot be bound, because the program reads it from there. If the
   program can read it from a variable, take it out of the command, set the variable for the hub,
   name it in `JARVIS_MCP_STDIO_ALLOWED_ENV`, and bind it as above.
4. **Look.** The hub starts the server (or connects to it) apart from your other servers, lists
   its tools and stops it again. No conversation is offered it and nothing is saved. A remote
   server needs `JARVIS_MCP_HTTP_CLIENT=1` on the hub, as before; one that needs a sign-in asks
   for it here. For each tool you see what it says it does, its arguments, whether the server
   marks it read-only, what it costs in the prompt, and what the definition scan found. The
   answer says why when the server does not start, and you can check again.
5. **Choose.** Ticked at first are the tools the manifest suggests that can be called at the
   server's trust tier. A tool the scan flagged cannot be chosen. The other tier is `full`, which
   also lets tools that make changes be called (their calls ask for approval).
6. **Install.** The hub connects the server as it will be saved and checks that it still offers
   exactly the list you saw (`tools_changed` with the new list otherwise) and that a conversation
   would get exactly the tools you chose. Only then does it store the secrets and the sign-in,
   save the server and keep it connected. If any step fails, nothing is left: no server, no saved
   row, no stored secret. Your check stays open, so you can try again.

The choice is saved as exact names (`tools_selected`), so a tool the server adds later stays
hidden until you choose it under **choose tools…**. When you edit the server's command, address or
working folder, none of its tools is offered until you choose again. A changed choice that cannot be saved leaves the
earlier one. A check ends after 15 minutes, when you cancel it, or with the hub. A cancel does not
wait for the server: what the hub is asking it is given up and the program is stopped. The same
happens when the page or the terminal that asked goes away before the tools are listed. Typed secrets are
then gone and a sign-in made for it is revoked (a hub that is stopped meanwhile only forgets it).

**A server you type** (HUD "add a server", `nerva mcp add`, `POST /api/admin/mcp/reviews`) takes the
same steps 4 to 6. Its definition is checked before it is started: a command shaped like an
attack (a shell that sends data out, a listener) is refused as `config_refused` with the
findings. `POST /api/admin/mcp` alone saves nothing (428 `review_required`). For a server that is
not running yet, `"unchecked": true` in the body (`nerva mcp add … --unchecked`) saves it without looking: its row then has no
`tools_selected`, and its tools show when it connects. The catalog has no such way round.

To be asked before each tool that can make changes, tick that box in the form or pass
`--ask-before-changes`: [how it works](mcp-independent-consent.md#turn-it-on-for-your-own-server).

A command is a program and its arguments. Put a part with a space in double quotes. On a Windows
hub a backslash is part of the path, so `C:\tools\server.exe D:\data` can be typed as it is. Only before a
double quote does it escape: write `"D:\my data\\"` for a quoted path that ends in a backslash. On other
systems the command is split like a shell's, where a backslash outside quotes escapes the next character.

An install goes through the same path as adding a server by hand: refused in safe mode, for a
name the load set holds, when an administrator pinned `mcp.servers` (managed configuration, 409
`managed`, audited), under the emergency stop, and for a name already in use (never overwritten:
install under another name). The intent log gets `mcp.check` when a server is started for a look,
`mcp.install` when it is installed (command or URL, environment names, secret names, digest, the
chosen tools), `mcp.install_undone` with the reason when nothing was left of it, and
`mcp.configure` for another choice; never a value. Writes must come from Nerva's own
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
`core.sshCommand`), where its traffic goes (`HTTPS_PROXY` …), what a compiler, a package manager
or a cloud client loads (`CC`, `PIP_*`, `KUBECONFIG`) and the hub's own configuration
(`JARVIS_*`, `NERVA_*`, `HERMES_*`, `DEV_MODE`). The preview refuses such a link (`invalid_link`,
naming the variable) and installs nothing, also when the name is assigned inside the command line
(`env EDITOR=… server`); a manifest that asks for one is listed `invalid`. A
saved server that holds such a name anyway (an older build, a hand edit) is not started: connect
reports `config_refused:env_write_refused`. Writing the `mcp.servers` setting directly meets the
same list, and an API call that adds or edits a server with an `env` object is refused
(`env_not_accepted`): its variables go under `secrets`. A server your editor hands over for one session, and
a command line you type yourself, keep the narrower launch list.

## Signing in (OAuth)

For a remote server that requires it (`auth: oauth`), press **sign in** (or `nerva mcp login`).

- **Discovery.** The server's protected-resource metadata (RFC 9728) names its authorization
  server; the metadata's `resource` must be the server's own origin. The authorization server's
  metadata (RFC 8414 or OpenID) must name itself as issuer. Endpoints must be https (http only to
  a loopback or private address literal). A server that lists PKCE methods must offer S256.
- **Who Nerva is.** The first of these that serves:
  1. a client the manifest pins, or one you set when you add the server (`oauth: {client_id, scope,
     client_secret}`; the secret goes to the secret store);
  2. a document you published about your hub, where the server takes one ([below](#one-identity-for-every-server));
  3. dynamic client registration (RFC 7591) when the server offers it, as a public client, remembered per
     redirect address. When the server answers `invalid_client` to it, the next try registers a new one.
- **The flow.** Authorization code with PKCE (S256), a random state and the server URL as the
  RFC 8707 resource. At most 8 sign-ins wait at once, each for 5 minutes.
- **Tokens.** In the secret store (`mcp.oauth.<server>.*`), never in settings or the config. The
  access token is sent only to the server's own origin (a mismatch refuses the connect,
  `token_origin_mismatch`), refreshed a minute before it expires, and refreshed once when the
  server answers 401 mid-session (other calls refused with the same token wait for that refresh
  and reuse it; the refused call is retried once, safe because a 401 means nothing ran). A
  refresh the authorization server refuses (`invalid_grant`, `invalid_client` or an error code of
  its own) asks you to sign in again; one it is too busy to answer is tried again. **Sign out** and **remove** revoke the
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

### One identity for every server

Some authorization servers accept a web page as the client's identity (a Client ID Metadata Document) instead of
registering each client. The hub publishes nothing by itself. If you have a web address of your own:

```
nerva mcp identity --url https://example.org/nerva-client.json --hub-url https://hub.example.org
nerva config set mcp.client_metadata_url https://example.org/nerva-client.json
```

The first command prints the document: its own address, the name Nerva, and the addresses a sign-in may return to
(`127.0.0.1:27891` for `nerva mcp login`, and your hub's callback when it is reached over https). Nothing in it is
secret. Put it at that address, then save the setting. Everybody who runs the page can say who your client is, so
use an address only you can change.

At each sign-in the hub reads the page first. When it is missing, names another address, or does not list the
return address, the hub registers as before, or says what is wrong where the server has no registration.
`nerva mcp login` listens at the port the document names (27891). When another program holds that port it uses a free
one, which works only where the server registers clients; otherwise it says that the port is in use. At a server the
hub registered with before, it uses the port of that registration, or any free one when that names none; to sign in
there with the document, run `nerva mcp login <server> --port 27891`.

When the server tells the hub that it does not take the document (`invalid_client`, `unauthorized_client`,
`invalid_request` or `invalid_client_metadata`, on the way back from its sign-in page or when the code is exchanged),
the next try registers instead, if the server registers clients. That lasts until you run `nerva mcp logout <server>`,
remove the server or change the document's address. A server without registration is offered the document again.

A server may show the refusal only on its own page and never send the browser back, or answer with a general error.
The hub cannot tell that the document is the reason, and offers it again. Clear the setting and sign in once more: the
hub then registers, where the server allows it. The setting is one for all servers. You can put it back after that; the
sign-in you made keeps working, and the next one to that server names the document again.

```
nerva config set mcp.client_metadata_url ""
```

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

- The check lists what a server says about its tools; it calls none of them, so it does not show
  that a tool works or that "read-only" is true.
- A tool's cost in the prompt is the hub's estimate, not a provider's count.
- `${NAME}` placeholders are not filled in for a server you type.
- No `nerva://` link registered with the operating system; install links are HUD addresses.
- No token-endpoint user-agent override.
- The catalog's `suggest` keywords and hosts are listed but do not drive suggestions in chat.
- The Gmail/Calendar/Spotify connectors keep their fixed loopback redirect; the relay serves MCP
  sign-in.
- Tested against a fake authorization server and a fake MCP server only; no live sign-in was made.

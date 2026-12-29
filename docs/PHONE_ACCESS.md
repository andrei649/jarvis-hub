# Phone / second-device access — the supported LAN path

> By default Nerva is **not reachable from a phone, by design**: `serve.py` binds
> `127.0.0.1`, and the guards below refuse anything else unless you make an explicit,
> token-gated decision. This page is that decision, written down — what each guard
> refuses, what you set, and what stays closed. The installer never does this for you.

## The three guards (what refuses what)

| guard | where | refuses | unless |
|---|---|---|---|
| `assert_safe_bind` | `agents/core/boot_guards.py`, run by `serve.py` and the app lifespan | **starting** with `JARVIS_HOST` set to a non-loopback address (`0.0.0.0`, a LAN IP) — the process exits with `Refusing to bind to non-loopback host …` | `JARVIS_USER_TOKEN` and/or `JARVIS_ADMIN_TOKEN` is set (authenticated), or `JARVIS_ALLOW_INSECURE_BIND=1` (acknowledged-insecure; not the path this page recommends) |
| `_user_guard` | `agents/web.py` — every user-facing route: `/chat`, memory, notes, code execution, the HUD's API | a request whose peer is **not** `127.0.0.1` / `::1` / `localhost` → **403** `user routes disabled from network — set JARVIS_USER_TOKEN to enable remote access` | `JARVIS_USER_TOKEN` is set **and** the request carries `X-User-Token: <value>` (a valid `X-Admin-Token` also passes: admin ⊇ user). With the token set but missing/wrong → **401** |
| `_admin_guard` | `agents/web.py` — `/admin`, approvals, settings, exports | the same shape one tier up: non-localhost → 403 without `JARVIS_ADMIN_TOKEN`; wrong/missing token → 401 | `X-Admin-Token` matches |

Two consequences worth knowing before you start:

- Behind a reverse proxy the guards **fail closed**: when forwarding headers are
  present and the peer is not a listed proxy, the client is treated as non-localhost,
  so the localhost exemption never applies and the token is required. List the proxies
  you run in `JARVIS_TRUSTED_PROXIES` (networks or addresses, e.g. `127.0.0.1/32` for a
  same-box Caddy); only then is `X-Forwarded-For` believed, walked right-to-left past the
  listed hops, for the localhost gate and for rate limiting. The old `JARVIS_TRUSTED_PROXY=1`
  now means *loopback only* and warns once.
- The `Host` header is checked on every request (DNS-rebinding defence): loopback names, IP
  literals such as `192.168.1.20:8000`, the bind address and `JARVIS_ALLOWED_HOSTS` entries
  pass; a Tailscale or Caddy name must be listed there (`JARVIS_ALLOWED_HOSTS=nerva.<tailnet>.ts.net`),
  anything else is `400`. The two health addresses still answer such a name, with a bare
  verdict only ([what an unlisted name can still read](#what-a-name-the-hub-does-not-answer-to-can-still-read)).
- Unauthenticated network clients are rate-limited (`JARVIS_RATE_LIMIT`, 120/min per
  IP); a wrong-token attempt counts, also a wrong owner token sent beside a valid guest token, and
  is answered 429 past the limit. The right token, a signed-in browser session and a waiting backup
  ticket still pass then, so the limit does not replace
  a long random token. The hub's audit holds each guess as a row or in a row's count;
  a hub that stops can lose up to about two minutes of counts
  ([test manual 08.14c](test-manual/08-security-privacy.md)).

## Do this (LAN, same Wi-Fi)

1. **Mint a token** on the box (any long random string; keep it out of chat logs):
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. **Set the bind and the token in the environment you start Nerva from** — not
   only in `.env`. The bind check (`assert_safe_bind`) runs in `serve.py` *before*
   the orchestrator loads `.env`, so a `JARVIS_HOST` line in `.env` is never seen by
   it and a token that lives only in `.env` cannot satisfy it either; the request
   guards do read `.env` late (`ENV-039`), which is why the token may *also* live
   there for day-to-day use.
   ```bash
   # Linux/macOS
   export JARVIS_HOST=0.0.0.0                 # or the box's LAN IP, e.g. 192.168.1.20
   export JARVIS_USER_TOKEN=<the value from step 1>
   export JARVIS_ADMIN_TOKEN=<another value>    # yours alone: see "Who has the user token" below
   ```
   ```bat
   :: Windows (same window that will run START.bat)
   set JARVIS_HOST=0.0.0.0
   set JARVIS_USER_TOKEN=<the value from step 1>
   set JARVIS_ADMIN_TOKEN=<another value>
   ```
   `python scripts/doctor.py` now reports `bind_is_loopback: non_loopback_with_token`
   — the same rule `assert_safe_bind` applies at boot, checked before you start
   (`non_loopback_without_token` means the boot would be refused).
3. **Restart** (`./start.sh` / `START.bat`). The boot log prints
   `[SECURITY] binding to non-loopback host … (authenticated)`.
4. **On the phone**, on the same network:
   - **Browser:** open `http://<box-LAN-IP>:8080/v2`. The sign-in screen opens: press
     **I have a guest token**, type the value from step 1 and press **USE TOKEN**. The HUD
     remembers it (`localStorage` key `hud.user_token`).
     Text works this way, but the microphone does not: phone browsers hide it from a page
     opened over plain `http`, and the Voice button says *microphone needs HTTPS*. The steps
     are in [HTTPS for the microphone](#https-for-the-microphone).
   - **Mobile app** (`mobile/`): Settings → hub address `<box-LAN-IP>:8080` (scheme is
     added), user token = the same value; it is sent as `X-User-Token`. Add the admin
     token only if you want to approve actions from the phone (`X-Admin-Token`,
     admin-gated routes only). See `mobile/README.md`.

### Who has the user token

The user token opens every page that is not the owner's: the chat, memory, notes, code
execution. What its holder sees of your conversations depends on the second value:

- **With `JARVIS_USER_TOKEN` alone**, the hub cannot tell you from the person you gave it to.
  Whoever has it sees the list of all conversations, reads yours and writes in them. Give
  it to nobody, and set the owner token before you do.
- **With `JARVIS_ADMIN_TOKEN` set too**, whoever has only the user token keeps to
  conversations of their own. You sign in with the owner token, or with a
  [one-time code](#sign-in-as-the-owner-without-the-owner-secret-on-the-phone), and see all of
  them. The setting `memory.guest_conversations` = `shared` lets the holder of the user token
  into yours again; it ships as `own`.

To go back to loopback-only: unset `JARVIS_HOST` and restart. The token can stay. While
`JARVIS_USER_TOKEN` is set, the hub asks for it on its own computer too: the browser there
asks once, in a small window, and remembers it. Unset it as well if you do not want that.

## HTTPS for the microphone

A browser gives the microphone only to a page it opened over `https`, or on the hub's own
machine at `localhost`. So voice from a phone needs a proxy on the hub's machine that
answers `https` and passes requests on to the hub. Choose one of the two below. With either,
the hub itself can stay on loopback: leave `JARVIS_HOST` unset.

Both need the same three settings, in the environment you start Nerva from:

- `JARVIS_USER_TOKEN`: the token from step 1 above. A request that came through a proxy is
  never treated as local.
- `JARVIS_ALLOWED_HOSTS`: the name the phone opens, without `https://` or a path.
- `JARVIS_TRUSTED_PROXIES=127.0.0.1/32`: so that the hub believes this proxy when it says
  that the page was opened over `https`.

**Tailscale Serve** (the phone and the hub's machine are in the same tailnet; it also works
away from home):

1. In the Tailscale admin console, on the **DNS** page, turn on MagicDNS and HTTPS
   Certificates. The certificate puts the machine's name in a public log.
2. On the hub's machine run `tailscale serve --bg 8080`. It prints the address, like
   `https://<machine>.<tailnet>.ts.net/`.
3. Set `JARVIS_ALLOWED_HOSTS=<machine>.<tailnet>.ts.net` with the other two settings and
   restart Nerva.
4. On the phone open `https://<machine>.<tailnet>.ts.net/v2`, press **Voice** and allow the
   microphone.

To undo: `tailscale serve reset`. Do not use `tailscale funnel`: it opens the hub to the
public internet.

**Caddy** (your own network only, no account):

1. Choose a name, for example `nerva.home.arpa`, and make your router's DNS answer it with
   the address of the hub's machine.
2. Give Caddy this configuration and start it:
   ```caddyfile
   nerva.home.arpa {
   	tls internal
   	reverse_proxy 127.0.0.1:8080
   }
   ```
3. Install Caddy's own root certificate on the phone, or its browser will not trust the
   page. It is `pki/authorities/local/root.crt` in Caddy's data folder; copy only that file,
   never the key beside it. An iPhone also asks you to switch it on under **Settings**,
   **General**, **About**, **Certificate Trust Settings**.
4. Set `JARVIS_ALLOWED_HOSTS=nerva.home.arpa` with the other two settings, restart Nerva,
   open `https://nerva.home.arpa/v2` on the phone, press **Voice** and allow the microphone.

If the page says `400 host not allowed`, the name in `JARVIS_ALLOWED_HOSTS` is not the one
the phone opened. If Voice still says that the microphone needs HTTPS, look at the address:
it must begin with `https://`. The ten checks to do on a real phone are in the
[physical phone check sheet](MANUAL_TESTING.md#physical-phone-check-sheet).

## Sign in as the owner without the owner secret on the phone

The owner secret (the admin token) lasts until you rotate it, so it is better not typed or kept
on a phone. Over HTTPS (either proxy above) the sign-in screen takes two other things. For both,
the hub needs an owner token (`JARVIS_ADMIN_TOKEN`, or one from `scripts/token_recover.py`) and
`JARVIS_USER_TOKEN`, without which the assistant's own pages stay closed to other devices.

**A one-time code.** In a browser where you are already the owner, press **SIGN IN ANOTHER
DEVICE**: under **Settings**, **Configuration**, or behind **OWNER · SIGNED IN** in the corner.
On the phone choose **I have a one-time code** and enter the ten characters. The code works once,
within five minutes, and follows the same rules as the owner secret (HTTPS, five wrong tries). The
phone then has a session of its own: it lasts as long as the first browser's could still have
lasted (seven days at most, one day without use), it stays when that browser signs out, and it ends
with **SIGN OUT EVERYWHERE** or when the owner token behind it is rotated or revoked. A code that
was not used yet ends when the browser that asked for it signs out, or the hub restarts.

### Sign in with an identity provider

You can also sign in with your own account at an OpenID Connect provider, for example Google,
Authelia, Authentik or Keycloak. You do not need one
([why](ADMIN_PARITY.md#is-a-hosted-identity-needed)), and it is off until you set it up:

1. At the provider, register a web client for Nerva with the redirect address
   `https://<the name the phone opens>/api/auth/oidc/callback`.
2. Set in the hub's `.env`, and restart Nerva:
   ```bash
   NERVA_OIDC_ISSUER=https://auth.home.arpa          # as the provider writes its issuer
   NERVA_OIDC_CLIENT_ID=nerva
   NERVA_OIDC_CLIENT_SECRET=...                      # leave out for a public client
   NERVA_OIDC_OWNER=you@example.com                  # or the account's subject
   NERVA_OIDC_NAME=Home login                        # optional, the text on the button
   ```
3. On the phone press **Sign in with Home login**.

Only the accounts in `NERVA_OIDC_OWNER` get in, each as the owner; everybody else at that provider
is refused. An e-mail address counts only when the provider says in the ID token that it verified
it. Some, such as Authelia by default, leave it out: the refusal page then shows the account's
subject, which you can put in `NERVA_OIDC_OWNER` instead (one with an @ in it counts only as a
verified e-mail address). Take the account out and restart, or use **SIGN OUT EVERYWHERE**, and its
sessions on the hub end; signing out at the provider, or rotating the owner token, does not end them.
The hub keeps nothing the provider sends. It asks the provider only when somebody signs in, over
`https` (`http` only for a provider on the same machine), and the provider may be in your own network.

The live connections of a page (the Kanban board, the Hermes runtime, two-way chat) open with a
ticket that works once, within 30 seconds. The owner token is never in the list of protocol names,
which proxies write to their logs, and the hub refuses it there.

## What stays closed even after this

- **The kernel's approval floor is unchanged.** Money, locks, security disablement and
  exposing private video never rise above the approval queue no matter which device
  asks; a phone with the *user* token can chat and read, and needs the *admin* token
  to approve.
- **Cleartext.** This is plain HTTP on your LAN. The mobile app allows cleartext to
  local networks on purpose; beyond a trusted LAN put TLS in front (a reverse proxy
  such as Caddy/Tailscale Serve) and keep the tokens.
- **Browser sign-in needs HTTPS from another device.** The HUD's sign-in screen, which
  exchanges the admin token, a one-time code or your account at an identity provider for a
  session cookie, answers `https_required` over plain HTTP
  unless you set `JARVIS_ALLOW_INSECURE_SIGNIN=1` on a network you trust. A port forward on
  the hub's own machine does not make a phone local. An SSH or socat forward, or Windows
  netsh portproxy in front of WSL, makes the phone's requests arrive from loopback, but the
  hub also checks the address the phone opened: anything other than `localhost` or a
  loopback address gets these rules. The hub reads that address from the request, where a
  browser always puts the name it opened. A script sent through the forward can put
  `localhost` there instead and is then treated like a browser on the hub's machine
  (sign-in over plain HTTP, wrong secrets not counted), so against it only the admin
  token's strength protects sign-in. A proxy that rewrites the name to `localhost` does
  not make a phone local either: the page states the address it was opened by, and that
  has to be a loopback one too. A guest's user token typed into the HUD works either way. Nerva
  Workspace sign-in follows the same rule.
- **Not the public internet.** Nothing here opens a port on your router. If you want
  Nerva off-LAN, use a private overlay (Tailscale/WireGuard) so the bind stays inside
  your network; port-forwarding `:8080` is not a supported topology.
- **No cloud hop is implied.** A phone talking to your box does not change which
  agents may use a cloud model; those stay per-agent opt-ins in Admin → settings.

## What a name the hub does not answer to can still read

A web page can point its own name at your box and then talk to the hub from your own
browser (DNS rebinding). The `Host` check above refuses such a name with `400` on every
route except two health addresses. They stay open so that a monitor polling the box by
another name still gets an answer, and under such a name they say only this:

- `GET /healthz` answers `200 {"status":"ok"}`.
- `GET /readyz` answers `200 {"ready":true}`, or `503 {"ready":false}` while the hub is
  not ready yet.

The uptime, the safe-mode state, the model backend, the agent and channel counts, the
warm-up state and the reason the hub is not ready are shown only under a name the hub
accepts. The command line's profile check (the `X-Nerva-Profile-Run` header) never matches
under such a name, so these two addresses do not reveal which profile is running either.
`GET /metrics` is refused like any other route. Setting `JARVIS_METRICS_ALLOW_ANY_HOST=1`
lets a monitor scrape it by an unlisted name, but then any such name, a rebound page
included, reads the full counters, so leave it unset unless you need it.

The live connections (the Kanban board's events and the Hermes runtime) are not ordinary
requests, so each one checks the name itself. Under a name the hub does not accept, or from
a page on another site, the connection is closed before it opens. No reason is given, and
the answer is the same whatever credential was offered.

If a monitor needs the full health details, point it at the hub's IP address or list its
name in `JARVIS_ALLOWED_HOSTS`.

## Rotation and recovery

Static env tokens are the bootstrap credential. Managed tokens (issued, rotated,
revoked, with TTLs) live in the token store and supersede them once rotated:

```bash
python scripts/token_recover.py issue  user  30     # 30-day user token, shown once
python scripts/token_recover.py rotate admin
python scripts/token_recover.py revoke all --revoke-env
python scripts/token_recover.py list
```

These are the token store's own verbs (`python -m agents.core.security.token_store …`), run
after the hub's `.env` files are loaded: when the data folder is moved only in a `.env`
(`JARVIS_USER_HOME`; `JARVIS_HOME` is read from the process environment only), the bare store
CLI would write a `tokens.db` the hub never reads. The script names on stderr the file it
wrote; check that path, since a mistyped `JARVIS_USER_HOME` gets a new, empty data home.

A packaged build ships no Python to run either. To recover from a lost or expired admin token
there, stop the app and follow `docs/PACKAGING.md` → "Recovering a lost admin token": **first**
remove every `JARVIS_ADMIN_TOKEN`/`JARVIS_USER_TOKEN` — under **both** spellings, so also
`NERVA_ADMIN_TOKEN`/`NERVA_USER_TOKEN`, which is how a new install's `.env` spells them — from the data home's `.env`
(`~/Documents/Nerva/.env`, or `<JARVIS_USER_HOME>/.env`) **and from the environment the app
starts from** (step 2 above puts the phone's token there), unset `JARVIS_HOST` (and `NERVA_HOST`) for the restart,
then remove `security/tokens.db` under the data root. The order matters: that file also records
which env tokens were rotated away or revoked, and a token left in either place works again
without it, a lost phone's included (review-H273h m2, review-H273i m1). With no admin token
left, the app trusts this machine again until a new one is minted; mint the phones' tokens
again, then set the bind back. With no admin token ever configured, a caller on this machine
stays admin whatever happens to the user tokens: the user-token lock binds callers from other
machines (`revoke all --revoke-env` closes it for this machine too).

If every token is lost, that offline CLI on the box (filesystem access) is the root of
trust — there is no network recovery path, by design.

## Why this is documented and not automated

`install.sh` / `INSTALL.bat` / `scripts/bootstrap.py` never write a bind other than
`127.0.0.1` and never generate a token. Exposing the assistant to a network is an
owner decision with a blast radius (chat, memory, code execution), so it lives in a
page you read, not a flag an installer flips. `doctor` tells you which posture you are
in before you start; the guards tell you again at boot.

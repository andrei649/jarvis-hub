# Nous account setup in Nerva

You can sign in with a Nous Research account and use it for pictures and, once you allow it,
for chats, for [web search and page reading](#send-web-search-and-page-reading-through-the-portal) and for
[programs on this computer](#let-programs-on-this-computer-use-it). Signing in alone does not select a vision provider, change the main model or enable
cloud routing. Chats use the account only after the steps under
[Use the account for chat](#use-the-account-for-chat). No live Nous login or provider registration has been verified here.

## Connect an account

Configure `JARVIS_NOUS_CLIENT_ID` on the hub, or enter it on the Nous Portal line of
**Connect → Integrations**, with a public OAuth client identifier
registered for this application. The source reference uses its own `hermes-cli`
registration; Nerva does not silently reuse that identity or invent a working ID.
Without this setting, login explains the missing configuration before any request.

Use an owner-authenticated hub connection, normally `JARVIS_ADMIN_TOKEN` with the
existing `NERVA_HUB_URL` settings:

```sh
python -m agents.cli.nerva auth nous login --profile default
python -m agents.cli.nerva auth nous status --profile default --json
python -m agents.cli.nerva auth nous logout --profile default
```

The desktop does the same in **Connect → Integrations**, on the Nous Portal line: connect
shows the code and the link and notices when you are done; disconnect is the logout below.

Login prints the Portal verification link and user code, then polls at the provider's
interval. Complete authorization in your own browser. Ctrl-C stops waiting; the
pending flow expires without changing an existing account. Status is local and
makes no network request. Logout clears that profile's local credentials and pending
flow; it does not revoke the account at the provider. If you allowed the `default`
profile for chat, logout is the withdrawal below. Other profiles remain intact.
Profile names use 1–64 ASCII letters/digits/underscores/hyphens, starting with a letter
or digit. Access tokens, refresh tokens and private device codes remain on the hub.

## Use the account for chat

Your Nous Portal account can also answer chats. It is off until you allow it, and it answers
only where you choose it. No routing of Nerva picks it, and it cannot become the hub's cloud
provider. On the desktop: **Connect → Integrations → Nous Portal for chat**. In a
terminal:

```sh
nerva portal                 # where you are, and what comes next
nerva portal setup           # all steps, one after the other; stop anywhere and go on later
nerva portal models          # the account's chat models with their size and list price
nerva portal model NAME      # set the account up for one of them
nerva portal try             # one short test message, with its cost
nerva portal usage           # what used the account, and for what
nerva portal info            # all of it: the sign-in, who does each tool, and the proxy
nerva portal open            # opens the page of your subscription (--print only prints its address)
nerva portal withdraw
```

1. **Allow.** You read what the portal gets, what it costs and how to stop, and agree. This flow
   contacts the portal only after that. If the text or the portal's address changes, the account
   is not used until you read it and agree again. (`nerva auth nous login` above, which serves
   pictures, signs in without it; chats still need it.)
2. **Sign in** with a code in your own browser. This needs the client id from the start of this page.
   A sign-in to another account keeps your agreement and asks for the model again.
3. **Choose a model** from the account's own list. A price above your question line, or no price
   in the list, asks a second time. A model without a price cannot be used under a daily limit.
4. **Try it.**
5. **Use it** for one message (the model menu beside the message box, `nerva chat --provider
   nous-portal --model NAME`), one conversation (`/model nous-portal:NAME`), one agent
   (`llm.agent_overrides`), one channel (`llm.channel_overrides`), or as the last row of the
   [fallback list](model-fallbacks.md) (`nerva portal fallback on`).

The rules for every cloud model hold here as well: `llm.chat_cloud_models` must be on and
`llm.cloud_fallback` not `never`; the web chat asks before earlier messages go; the daily cloud
limit counts each request at the price of the portal's list; guests do not use the account unless you
share it. `frigga`, `ultron` and `howard` never use it. With `JARVIS_STRICT_LOCAL`, in safe mode
and while the emergency stop is on, nothing is sent. If the account cannot answer, the message is
refused with the reason and no other model answers in its place.

### What the portal is told, and what you are told

Every chat request is marked with `"tags": ["product=nerva"]`. Beside the text of the request, Nerva
sends no name, conversation id, file name, computer name or program version. The portal sees the
account, your internet address and that text. Picture requests (below) carry no mark.

On your side, each request is recorded with its conversation, agent and purpose (`chat`, `try`,
`pictures`, `subagent`, `job`, …), its tokens, the part read from the portal's cache, and its cost:
`nerva portal usage`, or **what used it** on the page. Both list the requests of the last 30
days, the newest 100 first; **show older**, or the command that the list ends with (`--before ID`), goes on from there
to the first. The command also adds up all requests of the period by purpose and agent (`--days N`). The record holds no text. It is kept for 400
days; when you delete a conversation, its id is removed from the record. Requests from before this
version are listed without a conversation.

### The sign-in is kept while you use it

Every 15 minutes the hub looks whether the sign-in has less than half an hour left. It renews it
only if your agreement stands and the account is chosen somewhere (for chats or pictures). If the portal
cannot be reached, it tries again later and later, eight times at most; the next message that uses
the account tries again. If the portal refuses, Nerva does not ask again: the page, `nerva portal` and
`nerva doctor --providers` say that you have to sign in again.

### Withdraw

**withdraw** on the page, or `nerva portal withdraw`. It is there also when the text changed and you do not
want to agree again, and when the stored sign-in can no longer be read (`nerva portal withdraw --yes`). It:

- deletes the agreement and the sign-in from this hub, first. A turn that is already running cannot
  send another request; an answer that is being written at that moment still finishes.
- takes the account out of the conversations, next messages, channels, agents and the fallback list
  that named it, and says who answers each conversation from then on.
- turns off its web tools and the proxy. Web search goes back to the service you had before.
- asks the portal to end the sign-in, if the portal publishes a way to do that. On 2026-12-25
  the real portal published none, so there you end it on your account page; the answer says which
  of the two happened.

`JARVIS_ROLE_VISION_PROVIDER=nous` in the hub's environment is not changed: pictures use the same
sign-in and are refused until you sign in again.

### Send web search and page reading through the portal

The portal has a gateway that does tools for you at other companies and puts them on your Nous bill. Nerva
can send two of them there. Both are off, also after you allowed the account for chat, and each has
a text and a question of its own:

```sh
nerva portal tools                   # every tool of the portal and who does it now
nerva portal tools on web_search     # shows what is sent, then asks
nerva portal tools on web_extract    # page reading
nerva portal tools off web_search
```

On the desktop they are under **details** on the same row. You need to have allowed the account and signed in;
a chat model is not needed.

| Tool | With the portal | Without it |
|---|---|---|
| `web_search` | every web search: a model's, a scheduled task's and Nerva's own look for new technology. Not: research for a new skill (your own SearXNG), a guest with a key of its own | the service you chose ([web search](WEB_SEARCH.md)) |
| `web_extract` | the pages that this tool reads. An address on this computer or in your network is not sent | this computer opens the page |

- The words of the search, or the address of the page, go with your sign-in to
  `firecrawl-gateway.nousresearch.com` and from there to Firecrawl.
- While search goes through the portal, `NERVA_WEB_BACKEND` is `nous-gateway`. If your `.env` sets that
  variable, Nerva does not change it and tells you so. Choosing another service under **Connect → Integrations**
  also stops the searches there.
- If the account may not use a tool, or the gateway fails, the tool says why. No other service is asked in its
  place, also with `NERVA_WEB_RESCUE=1`.
- `frigga`, `ultron` and `howard` are refused, and so are guests unless you share `web_search:nous-gateway`.
  With `JARVIS_STRICT_LOCAL`, in safe mode and while the emergency stop is on, nothing is sent.
- The portal bills these requests. Nerva knows no price for them, so the daily cloud limit does not count them.
  `nerva portal tools` says how many there were, and the Network page lists them.
- If you sign in to another account, both are off again, and the searches go back to the service you had before.

Pictures, speech, the browser and the cloud terminal are in the portal's list too. Nerva does not send those there.
They use your own keys or this computer. Nerva also does not register its desktop as an app at the portal.

The addresses and the form of these requests are those of Hermes Agent. Nerva's tests use a stand-in for the
gateway; no call with a real account has been verified.

### Let programs on this computer use it

An editor or a script that speaks OpenAI's API can ask the model you chose for the account, without
getting your sign-in. This is off until you turn it on:

```sh
nerva config set openai_api.enabled on
python -m agents.core.openai_api keys issue "my editor" --owner    # prints the key once
nerva portal proxy on                                               # shows what it means, then asks
nerva portal proxy                                                  # how it stands, and the address
```

In the program, set the base URL to `http://127.0.0.1:8080/v1/nous` (the address of your hub, plus `/v1/nous`)
and the key to that `nrv-…` key. It can ask `GET /models` and `POST /chat/completions`, streamed or whole.

- Only a program on this computer with an *owner* key gets an answer. A guest key is refused. A hub in Docker may see
  the programs of its host as another computer, and refuses them then.
- Only the model you chose can be asked.
- Nerva passes the messages, the tools the program describes and the settings of the answer on. It adds no memory
  and no instructions, and runs no tool. It leaves out other fields, such as `user` and `metadata`; the answer's
  header `X-Nerva-Left-Out` names them. A tool that the company would run itself, such as its own web search, is refused.
- The rules of a chat with this account hold here too: `llm.chat_cloud_models`, `llm.cloud_fallback`,
  the daily limit, `JARVIS_STRICT_LOCAL`, safe mode and the emergency stop. `nerva portal usage` lists each request
  as `proxy`.
- The program never sees the sign-in, and its own key and headers are not sent to the portal.

This is another address than `/v1`, where a program talks to Nerva itself
([OpenAI-compatible API](OPENAI_COMPATIBLE_API.md)).

## Endpoints and persistence

Default Portal: `https://portal.nousresearch.com`. Set `JARVIS_NOUS_PORTAL_URL` only
for a deliberate operator override. Credentials and pending flows are bound to the
issuing Portal and configured client ID; changing either requires a new login.
`JARVIS_NOUS_INFERENCE_BASE_URL` is a runtime endpoint override. Network-returned
inference URLs are restricted to the canonical inference/welcome hosts.
A sign-in of a portal of your own is never sent to the default tool gateway: set `JARVIS_NOUS_TOOL_GATEWAY_URL`
to that portal's gateway, or its web tools cannot be turned on. Remote HTTP,
URL credentials/query/fragment and redirects are rejected; loopback development
HTTP is supported for explicit overrides.

State is encrypted with Nerva's existing SecretStore cipher in a dedicated
`security/nous-auth.sqlite3` under the configured Nerva data root. Its cipher key
material follows the existing `JARVIS_SECRET_KEY`/restricted local key-file contract.
No files under `.hermes`, shared Hermes auth stores or other profiles are imported.
Transactions serialize refresh across processes; an already rotated usable peer
token is adopted instead of redeeming a single-use refresh token twice. Explicit
terminal OAuth rejection quarantines the dead account credentials; rate limits,
edge challenges and temporary transport failures retain them for a later attempt.
JWT parsing checks usability metadata only; the provider validates signatures.

Owner routes are `GET /api/oauth/nous/status?profile=NAME` and
`POST /api/oauth/nous/login`, `/poll`, `/logout`. POST bodies accept a profile;
poll additionally requires the login_id returned by login. Responses are no-store
and never return account credentials. The chat steps are under `/api/admin/nous-portal`
(owner only). No public endpoint returns prepared inference
credentials or permits manual refresh-token injection.

## Select Nous for images

The Portal picks the upstream provider for a model itself and refuses a request that names
one, so the `llm.openrouter_*` limits (allowed providers, data collection and so on) do not
apply here and are not sent. The image screen shows this next to the unknown data handling
you confirm.

Set `JARVIS_ROLE_VISION_PROVIDER=nous`. `JARVIS_ROLE_VISION_PROFILE` chooses the
logged-in account, defaulting to `default`. An explicit
`JARVIS_ROLE_VISION_MODEL` pins the model on the normal inference endpoint. Without
one, composer status discovers the Portal's public vision recommendation and saves
the selection under the encrypted profile; the welcome endpoint uses
`nous/welcome`. A known free account uses only the free recommendation. Paid or
unknown entitlement tries paid then free, and an absent recommendation falls back
to `google/gemini-3.6-flash`.

The account owns its inference endpoint and bearer credential. Set
`JARVIS_NOUS_INFERENCE_BASE_URL` only as a deliberate account endpoint override.
Any `JARVIS_ROLE_VISION_BASE_URL` must exactly match the prepared endpoint;
`JARVIS_ROLE_VISION_KEY` must remain empty. A separate role key cannot silently
replace OAuth. `JARVIS_NOUS_ANTHROPIC_WIRE=chat` is the default. Setting `native`
uses Anthropic Messages only for `anthropic/*` models. `auto` and invalid values
currently stay on chat/completions; the wire choice is part of the reviewed image
destination.

`GET /api/vlm/composer/status` may prepare credentials and fetch recommendation
metadata; `refresh_catalog=true` refreshes the public catalog without forcing an
OAuth token rotation. Normal credential preparation can refresh an unusable token.
Image POSTs and role/policy reads use the prepared local selection and never
refresh OAuth or discover a replacement model. A selection expires on logout,
account or configuration drift, or credential expiry. Remote image sends still
need the existing destination, training and cost confirmations. Local-only image
consumers remain local, and inherited Nous video is unavailable until its own
adapter exists.

Automatic main → OpenRouter → Nous → DeepInfra selection, credential-pool breadth,
anonymous-account lifecycle, HUD/native account controls and live provider acceptance
remain separate open work. Tests use synthetic credentials and intercepted native HTTP transports;
successful tests do not establish that an OAuth client registration is accepted
by the live provider.

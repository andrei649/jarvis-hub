# Nerva — User Guide

> Get Nerva running and learn the daily flow. Nerva is a **local-first, self-hosted
> personal AI cabinet**: it runs on your machine, binds to loopback, and keeps your data
> on your disk. Pair with the [FAQ](FAQ.md), [UPGRADE](UPGRADE.md), and [PRIVACY](PRIVACY.md).

## 1. Requirements

- **Python 3.12+** (the supported floor — see [`COMPATIBILITY.md`](COMPATIBILITY.md)).
- **A local model server** for local-first use: **LM Studio** or **Ollama** running on your
  machine. (You can instead opt specific agents into a **cloud** LLM — see §5.)

## 2. Install

One step per OS; every path ends with a passed install smoke and the **Command
Center** open at `http://127.0.0.1:8080/v2`, bound to loopback only. Full detail,
flags and troubleshooting-by-reason: [`INSTALL.md`](INSTALL.md).

**Linux/macOS — one line:**
```bash
curl -fsSL https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.sh | bash
```
(or `./install.sh` inside a checkout; `--no-start` installs without launching).
**Apple Silicon (M-series)** is supported. On macOS, CI runs only the parts that touch the
system itself; the rest is checked by the community, and a report from a real run on an
M-series Mac is still wanted.

**Windows (no terminal needed):** double-click **`INSTALL.bat`** — it checks Python
3.12+, runs `scripts\bootstrap.py` (venv + hash-pinned deps + install smoke) and
offers to start Nerva right away.

**Docker:** `docker compose -f docker-compose.quickstart.yml up --build`.

**Manual (any OS):**
```bash
python3 scripts/bootstrap.py        # refuses Python < 3.12 with a named reason
python3 scripts/doctor.py           # check-up: one named reason per row, changes nothing
```

## 3. Start

- **Windows:** double-click **`START.bat`** (`START.bat doctor` runs the check-up).
- **Any OS:** `./start.sh` (or `python serve.py`) → the Command Center opens at
  **http://127.0.0.1:8080/v2** once `/readyz` answers (`--no-browser` to skip;
  `--doctor` runs the check-up).
- **In the background:** `nerva hub start` starts the hub without keeping a terminal busy and
  returns when it is ready, or says why it did not start. `nerva hub status` tells whether it is
  starting, ready, stopping, hanging or not running. `nerva hub stop` lets it finish what it is
  answering and then ends it; `nerva hub restart` does both, on the same port. They work alike on
  Windows, macOS and Linux and act on this computer's hub of the selected profile
  (`nerva -p work hub stop`). `--json` answers a program: a start that failed has a name in
  `result`, such as `port_in_use`.
- **With your sign-in:** `nerva service install --now` makes it a service of yours: a systemd user
  unit, a launch agent on macOS or a task on Windows, one for each profile that has its own
  (`nerva -p work service install --port 8081 --now`). `nerva service status` says how it fares
  and, when the hub keeps ending, why. `nerva service start`, `stop`, `restart`, `list` and
  `uninstall` do what they say. Details: `deploy/systemd/README.md`, `deploy/windows/README.md`.

Key surfaces:
- **Command Center (V2 HUD):** http://127.0.0.1:8080/v2 (also at `/`; legacy at `/v1`).
- **Admin panel:** http://127.0.0.1:8080/admin
- **CLI REPL:** `python agents/run.py`
- **Commands:** `python scripts/nerva.py --help`. If you come from Hermes,
  [`cli-command-families.md`](cli-command-families.md) says what each of its commands became.
- **Health:** `GET /healthz` (live), `GET /readyz` (ready).
- **From a phone / second device:** not reachable by default, by design — the
  token-gated LAN path is [`PHONE_ACCESS.md`](PHONE_ACCESS.md).
- **Another Nerva hub** (on this computer, over https or through SSH): add, test and open it
  under **Settings → Gateways**; see [`GATEWAYS.md`](GATEWAYS.md).

## 4. The cabinet

Nerva has one **orchestrator, Jarvis**, who routes a cabinet of specialist agents — e.g.
**Stark** (engineering), **Ultron** (security), **Frigga** (family/home, strictly local),
**Gecko** (finance), **Howard** (your emerging digital
twin), and more — each with its own role, model tier, and capability/network scope. You
talk to Jarvis; it delegates.

Open an agent (its row in the Console's **Agents** list) to see its folder, its description and how
many skills it can use, and to **give it a picture**: a PNG, JPEG or WebP up to 4 MB. Nerva keeps a
small copy of the pixels only, without the place or the camera the file may name, in your data
folder. A rename and a retirement keep the picture; **Remove picture** brings the glyph back.
`nerva agents list` shows the folder, the description and the skills in the terminal. An agent whose
persona has no description of its own is described by its role.

### Give Howard your message history

Howard recalls what you wrote in chats you import. Everything stays on this computer.

1. **WhatsApp:** in a chat choose *Export chat* without media, and put the `.txt` file into
   `ingestion/whatsapp/` in the data folder (`memory_logs/` unless you moved it). An iPhone sends a
   zip: unpack each one into a folder of its own there (the folder name becomes the chat's name).
   Exports from Android and iPhone are read, with `/`, `.` or `-` in the date, day, month or year
   first, 12 or 24 hours. When slashes can be read both ways the file itself decides: a day above 12,
   then the order of the messages, then the United States style (`3/4/26, 2:32 PM` is March 4), else day first.
2. **Facebook Messenger:** download your messages as **JSON** and put the `inbox` folder into
   `ingestion/facebook/messages/`.
3. In **Admin → Configurări Globale → Howard: exporturi de mesaje** set the names these exports use
   for you, exactly as they show them, separated by commas (`memory.export_owner_names`). Howard
   recalls only messages from those senders; everyone else's text stays marked as outside text.

The files are read at the next background pass, and again when you change a file or the names. If memory
writes wait for your approval, so does each of these imports. The same page, and **Memory → Provenance**,
shows how many messages the last import read and how many are yours; if none is, it says so and lists the
senders it found. It also names a WhatsApp file that gave no message.

## 5. Configure a model

Point Nerva at your local server (LM Studio's OpenAI-compatible endpoint or Ollama) in
the **Admin panel → settings**, or opt a specific agent into a cloud provider by adding its
API key there. **Strict-local agents are never forced to make a cloud hop.** If the local
server is down, Nerva degrades gracefully with a clear message rather than hanging.

### Several models for one question

A preset of several models (Mixture of Agents) answers a question together: two to six advisors are
asked at the same time, then one model writes the reply. Make presets in **Agents → Committees** or with `nerva moa set council --proposers lm-studio:model-a,ollama:model-b --aggregator local`.

- **Ask one.** `/moa council which one is cheaper?` asks the preset for that message only.
  `/model moa:council` sets a conversation to it, the message box offers presets under
  **Options → Model for this message only**, `nerva moa run council "…"` asks it from the terminal
  outside any conversation, and an app that uses the OpenAI-compatible API with an owner key can name
  `moa:council` as the model. One agent asks the preset and answers alone, also when several could take
  the question. In a conversation set to a preset, Howard still answers his own questions with his own
  model, and a line under the reply says so. A preset that is active for the whole hub is asked by each
  agent that answers, and the reply that joins them may leave the marks below out.
- **Where they differ.** The model that writes is told to end with the points on which the advisors
  contradict each other, with marks such as `[M1]`, and Nerva adds which model each mark is. The line
  under the reply counts those points, and says so when the reply cites a model that gave no answer.
  It is the writer's own reading: `/moa last` shows what each advisor said. That text is kept in
  memory for the last answer of a conversation, and is gone after a restart.
- **What it costs.** Every model costs what it costs alone, and each has its own row in the day's
  spend. The line under the reply shows each one's time, tokens and price; what a provider did not
  report reads "cost unknown".
- **One budget for the whole answer.** A preset has seconds, output tokens and dollars that all its
  models share: `nerva moa set council … --max-seconds 90 --max-output-tokens 8000 --max-cost 0.05`, or
  the fields under **Budget of one answer**. A new preset gets 600 seconds and 65,536 output tokens and no
  limit in dollars; 0 is no limit, and a preset from before has none until you set one. The advisors
  together get at most 60% of each, and what they leave is the writer's, over all its rounds with tools.
  Before a request goes, each model is told how much it may write, and a cloud request that could cost more
  than is left is not sent: with a limit in dollars, that includes every cloud model whose price is not
  known. A model that said nothing about its tokens counts with the most it was allowed. A ChatGPT plan
  takes no such number: only its time is limited, and what it wrote is counted afterwards. If a server of
  your own refuses a number above its context window, set a smaller `--max-output-tokens`, or 0. When the
  writer has nothing left there is no reply, and Nerva says which limit it was. The line under the reply
  shows what was used of the budget, and **Tokens and cost** under a saved reply keeps who advised and who wrote. When a
  preset is active for the whole hub, each agent that answers has the budget for itself. Your daily limit
  and the time for one answer hold beside it.
- **Time.** Each model has the preset's limit (45 seconds unless you change it). An advisor that is
  late is left out and named. With fewer answers than the preset needs, or when the writer fails,
  there is no reply and Nerva says who did not answer.
- **What leaves this computer.** A preset with a cloud model needs `llm.chat_cloud_models` on, as
  that model alone would, unless you make the preset active for the whole hub. In the desktop chat a
  cloud advisor gets your message, not the conversation; when the writer is a cloud model, the
  local advisors get only that too. **Only models on this computer** (`--local-only`) refuses any
  other member when you save, and checks each request again. Agents that work only on this computer
  never ask a preset that has a cloud member. A question for one of them (security, family) stays with
  it when the conversation or the message box is set to such a preset; `/moa` and the API ask the
  preset you name. A model that Ollama runs in its own cloud is refused as a member, also under another
  name.
- Only the writer can use tools. Advisors see no tool and no tool result.

### Integrations: keys, accounts and endpoints, in the HUD

**Connect → Integrations** is the one place for what needs your setup: the models in
use now, the accounts you sign in to (ChatGPT plan, Google, Spotify, Nous), the cloud model
providers that take a key (native and the ones adopted from Hermes Agent), the search, image,
video and voice services, your local model servers, your own endpoints, and a link to the
Hermes skills catalog. The buttons at the top jump to each part. To teach Nerva a procedure of your
own, see [Write a skill](SKILL_AUTHORING.md).

- **In use now** shows what a chat would use at this moment: the local model, the chosen cloud
  provider (or Gemini, when it answers instead) and Anthropic, each with its model, host and
  the last four characters of its key. Under each it says which agents' chats use it, and when
  that changes (a long message, no local model running, a `/model` choice, an active
  Mixture-of-Agents preset). This is the router's own answer, so with `llm.cloud_fallback` at
  `never` it still names the agents that are set to a cloud model (athena, vision and steve as
  shipped): `never` only stops the others from moving to the cloud. If a choice cannot work, the
  line says why. Below the list is your fallback list, when you have one.
- **Send a test message** proves it: Nerva sends one short fixed sentence (nothing of yours)
  through that same route, looks at the request as it leaves, and tells you whether it carried
  the key saved now, where it went and what the provider answered. It is a real call: a cloud
  provider bills it and it counts towards the day's cost. Nothing is sent where no chat could go
  (`JARVIS_STRICT_LOCAL`, the daily limit reached, no agent that uses the provider).
  The result disappears when the key, the address or the model changes.
- **State of your keys** lists the tools, services, accounts and connectors of this build that need a
  key or a sign-in (what a skill or an MCP server asks for, the Nous and ChatGPT sign-ins and a
  connector's second account are not in it), with what is set for it: *not set*, *set*, *working*, *expired*, *revoked*, *refused* or
  *unreadable*, and the step that mends it. The state is what the service last answered to a
  request that carried the key: *revoked* means that it worked before and is refused now (or that
  the service says so), *refused* that it never worked here, *set* that no answer about it was
  seen yet. Opening the list asks no service, and it shows names, never a value. A plugin whose
  key is no good is not called live in the plugin list either. In a terminal,
  `nerva config env --credentials` says the same without a running hub
  ([more](credential-readiness.md)).
- **Its models, with price and abilities.** Open a provider's line and you see the models Nerva
  offers there, from its own records and the model list below: the list price for a million tokens in and out, how much each reads at once, whether
  it takes images and tools, and which reasoning efforts it accepts. What nobody has recorded reads
  "unknown". No provider is asked for this. "read the list from …" asks the provider once for all
  the models it has; OpenRouter's list is public and comes with its own current prices, before you
  have a key there. Pick a row or type a model ID, then choose it. Gemini and Claude answer as soon
  as their key is set, so there the button changes only their model.
  After a choice Nerva asks the provider, for free, whether the key works and whether its list has that
  model. A name it does not have stays as you chose it, with the closest names beside it. When a list
  cannot be read whole, Nerva says that it does not know. This proves the name and the key; only a
  test message (above) proves an answer.
  In a terminal, `nerva model` shows the same facts and `nerva model --pick` chooses and checks.
- **Try it without choosing it**, on a provider's own line: type a model and Nerva shows which
  agents' chats it would answer, where they would go, with which key, and what choosing it asks
  first. "send one test message" then makes one real, billed call through it. What you use now
  stays in use. Gemini and Claude answer as soon as they have a key, so their lines have no such
  button. In a terminal, for those two as well: `nerva model --try PROVIDER MODEL`, with `--send`
  for the message.
- **Find a model**, under the list: type a name such as "opus" or "glm" to see which providers
  serve it, with each one's ID, limits and list price. A click opens that provider with the ID
  filled in. The list comes with Nerva and
  works offline; "update the list from models.dev" reads the public one once. More in [Choose a cloud model](model-fallbacks.md).
- **Another model in the settings.** A model, provider or address saved in the Admin settings, an
  import, a reset or its undo is in use as soon as it is saved. One written another way (the
  terminal, a restored backup) is in use within half a minute; until then the line says what the
  settings choose and what still runs, and a test message is not called "proven". Nerva connects
  to its model servers anew for what comes next. A reply that your local model is writing just then
  goes on to its end, also when it uses tools. One from Gemini, Claude, or an endpoint or provider you
  added yourself goes on too, but can stop with an error when it still has to use a tool; send that
  message again. The local line also says when your server
  does not list the model you chose (load it there, then save it again), or when another one was
  loaded since; "use … now" goes back to yours.
- **Accounts.** "connect" opens the provider's own page in your browser, and the line changes by
  itself when you are done; "disconnect" removes the sign-in from
  Nerva at once. A sign-in waits ten minutes, and only the browser that opened it, or the
  line that began it, can finish it. If your browser is on another computer than the hub, it ends
  on a page it cannot open: paste that address into the line. In the terminal: `nerva accounts list`, `nerva accounts connect gmail` (or
  `calendar`, `spotify`; `--no-browser` over SSH) and `nerva accounts disconnect gmail`. When the
  provider ends a sign-in, the line says so at the hub's next attempt to renew it. Gmail and Google Calendar share one Google sign-in: Google asks for both
  permissions, connecting one connects the other, and ending one ends both; Google is asked to
  end it too. If you leave a box unticked on Google's page (or signed in before Nerva asked for
  both), that service shows "no permission": connect it again. Spotify, Nous and ChatGPT keep their own record of the
  sign-in; remove Nerva there as well if you want it gone everywhere. Google and Spotify ask for
  your own app first, Nous for a client id registered with it: type the client id (and secret) in
  the line and "connect" appears, without a restart. They are stored like a key and "remove your
  app" takes them out. A stored sign-in that can no longer be read shows as "damaged sign-in":
  connect again, or disconnect to remove it.
- **Your Nous Portal account as a chat model.** On the **Nous Portal for chat** row press "set up"
  and follow the steps: read what the portal gets and agree, sign in, choose a model, send a test
  message. It then answers only where you choose it, and the row lists what used it. "withdraw"
  ends it everywhere. In a terminal: `nerva portal`. [All details](nous-auth.md#use-the-account-for-chat).
  Under "details" you can also send web search and page reading through the account, and let programs on this
  computer ask its model. Each is off until you read its own text and agree.
- **Your ChatGPT plan instead of API credits.** On the **ChatGPT plan** row press "Continue with
  ChatGPT", allow it on OpenAI's page, then choose a model. Your messages in the desktop chat are
  then answered with the allowance of your Plus or Pro plan. The row names the account, and "send a
  test message" proves that the request carries that account's sign-in and no key.
  OpenAI's access lasts an hour: Nerva renews it when you write, and each renewal is a row in the
  audit log. If you are offline the message fails and the sign-in stays; if you removed Nerva in
  ChatGPT's settings, or did not use it for 30 days, the row says that the sign-in has ended. No
  other model answers in its place, except from a fallback list you made yourself. The plan answers text in your own desktop chat: tools,
  Telegram, scheduled jobs and guests need a key or a local model, and Frigga, Ultron and Howard
  stay local.
- **A Claude plan cannot be used.** Anthropic's [rule](https://code.claude.com/docs/en/legal-and-compliance)
  (read on 24 December 2026): it "does not permit third-party developers to offer Claude.ai login into
  their own applications, or to route requests through Free, Pro, Max, or Ultra plan credentials on
  behalf of their users". Claude therefore needs an Anthropic API key here.
- **Local servers.** Set where LM Studio and Ollama listen; it is used at once, here and in the
  Admin settings. Accepted are this machine and names or addresses Nerva knows as your own network
  (`192.168.…`, one-word names, `.local`, `.lan`). For another one that is yours, such as
  `host.docker.internal` or a Tailscale address, set `JARVIS_LM_STUDIO_URL` or `JARVIS_OLLAMA_URL`
  on the hub and restart; an address set there is shown on the page and edited there. "saved, not
  in use yet" means that something else changed the setting: it is used within half a minute, or at
  once when you press "save address".
- **Your own endpoints.** Any other server that speaks the OpenAI protocol, with or without a key.
- **Key.** Open a line, type the key, save. It is stored encrypted in Nerva's secret store
  (`<data>/security/secrets.enc`) and works at once, without a restart. It is never shown
  again: only "set" and its last four characters. "remove key" asks once more, then takes it
  out at once; the key stays valid at the provider, and the line links to the page where you
  make or end keys. A key that several rows read reaches the model in use whichever row saved it.
- **Codex OAuth** (images) takes a sign-in instead of a key: `tokens.access_token` from
  `~/.codex/auth.json` after `codex login`. Saving it is the consent to use it; it runs out after a
  while and the line then says so. Images also need the plugin `cloud-image-codex` switched on, as
  Krea needs `cloud-image-krea`, and each image is still approved by you.
- **Several keys for one provider.** While a list of keys such as `GEMINI_API_KEYS` or `ANTHROPIC_API_KEYS` is
  set in the hub's environment, chats use those keys and not one saved here; the line says so.
- **`.env` still works and wins.** A key or search choice set in `.env` (or the hub's
  environment) is shown as "set in .env" and cannot be changed or removed from the panel.
  At start, a key stored from the panel is used only when `.env` does not set that name.
- **A key can also come from your password manager or vault.** Bind it on the machine Nerva
  runs on with `nerva secrets`, as [`SECRET_SOURCES.md`](SECRET_SOURCES.md) shows. Nerva then
  reads it only there: when the source says it is missing, expired or revoked, the key is
  refused, even if `.env` or this panel has an older copy. "Where each key comes from", at the
  end of the panel, names the place in use for every key and the other copies.
- **The key to your stored secrets** opens everything kept encrypted here. It is stored in plain text in a
  file until you move it into the computer's keychain, in that part of the panel or with
  `nerva secrets keychain on`. The same part moves keys out of `.env` into the encrypted store
  ([`SECRET_SOURCES.md`](SECRET_SOURCES.md#the-key-to-what-nerva-stores)). Keep the recovery key first: a
  backup made after that opens these secrets on another computer only with it.
- **Names a settings screen never stores.** A value saved here ends up in the hub's own
  environment, which every program the hub starts inherits. So the Integrations and Channels
  panels refuse, with a message naming the variable (never your value), any name that decides
  what programs load, launch or trust (`PATH`, `LD_PRELOAD`, `PYTHONPATH`, `NODE_OPTIONS`,
  `EDITOR`, `GIT_*` …), where traffic and packages come from (`HTTPS_PROXY`, `PIP_INDEX_URL`
  …), or the hub's own configuration (`NERVA_*`, `JARVIS_*`, `HERMES_*`, `DEV_MODE`, except the
  search and video choices, the Codex sign-in and the Nous client id); the
  refusal is in the audit log. A stored value under such a name (an older build, a hand edit)
  is skipped at start. If you really need one, set it in `.env` or the hub's environment: a
  value set there keeps working. The one list is `persistent_write_refusal` in
  `agents/core/code_env.py`. The panels also store only names they declare (a provider key the
  Integrations panel lists, an account's app, a Channels secret, the search and video choices); any other name is
  refused before anything is stored (H270). Installing an MCP server from the catalog or a link
  ([`MCP_GUIDE.md`](MCP_GUIDE.md)) meets the same list (`docs/MCP_CATALOG.md`), and so do a skill's own keys, the names passed to
  scripts, credential bindings, the names mapped to a password manager or vault, and an imported or synced
  settings file.
- **Shared key names.** A name several providers read (`DASHSCOPE_API_KEY`) is one key: the
  panel asks whether it is the same key for all of them, shows it as "shared key" on the
  others, does not test it there, and removing it from one provider keeps it for the rest.
- **Gemini** answers as soon as its key is set, so its key asks for your consent when saved.
- **Search services from Hermes** (Exa, Brave Search, Parallel) answer only when chosen
  ("Use", or `NERVA_WEB_BACKEND` in `.env`); automatic search never picks or falls back to them.
- **Test** asks that one provider or search service whether the key works, in plain words.
- For a second and third choice when a model is rate limited or down, see
  [model fallbacks](model-fallbacks.md).
- **Use** picks the search service or the cloud model provider (with its model). If the
  choice needs your acknowledgement (data handling not verified, no known price), one card
  shows the facts and "I understand, use it" records your consent in the audit log.
- Only an admin token opens the panel.

**Guests do not spend your keys.** A guest is a HUD user token, a paired chat sender who is
not you, a guest API key or a remote room member. A guest's turns use local models and none
of your keys, MCP servers, search services, skill setup values or secret handles until you
share that one integration. Use **Trust → Posture → credentials shared with
guests** to share it.

- **Every guest:** pick the kind (cloud model provider, MCP server, web search backend,
  skill setup values or secret handle), type its name (`openai`, `github`) and choose
  **share with guests**.
- **One guest only:** after the name, type `@`, the guest's channel and its sender ID. The
  guest can see both with `/whoami`. For example, `openai@telegram:7` shares your OpenAI
  provider with Telegram user 7 only. A guest API key is named `openai_api:apikey:<key id>`
  (`python -m agents.core.openai_api keys list` shows the ID). Any other sender on that
  channel is refused, and the same ID on another channel is refused too.
- HUD user tokens and the website widget do not give a sender ID. These guests can use only
  an integration shared with every guest.
- Each share records who made it and when, and is written to the audit log. "Stop sharing"
  removes that one share immediately. A share for every guest and a share for one guest are
  separate, so stopping one leaves the other in place.
- **A key of the guest's own.** Under **guests' own keys** on the same page, choose a model
  provider, a cloud voice or a search service, type the guest (`telegram:7`) and its key. That
  guest's messages then use that account whenever Nerva would use that provider; if the
  provider refuses the key, yours is not used instead. The key is encrypted, never shown
  again, and used for nobody else. The provider must be one your hub is set up to use, because a
  guest's key does not add a provider. What such a chat costs is counted as "guest-key" and
  adds nothing to your spending (a committee of models that also uses one of your keys is
  counted as yours), but once your own daily cloud limit is reached it holds guests' cloud
  messages too. MCP servers, skill setup values and secret handles can only be
  shared.

**Whose conversation is whose.** Every message is kept, whichever way it came in: the HUD,
the terminal, voice, a chat channel, the website widget, a webhook, an API key or an MCP
client. Each kept conversation also records who spoke in it, and that decides who may read it.

- **You**, with the admin token or your signed-in browser, can search and open all of them.
- **People on the user token** talk in a conversation of their own and see only
  conversations in which nobody but them has spoken. They cannot list, open, resume, clear
  or write in yours. If you write in one of theirs, it becomes yours from then on, also for
  a message of theirs that was still waiting: it moves to a conversation of their own, or is
  refused. Every conversation from before this version is yours too, as nobody recorded who
  spoke in it. The hub cannot tell one person on the user token from another: they share one side.
- The assistant treats them as guests on every page: in chat, a room, the arena, notes
  or a workflow it is not given your remembered conversations, your imported message
  archive or the tools that search them, and it answers with a local model unless you
  allowed more (see above). This also holds with only one token set up.
- Copies of what was said follow the same rule: messages found through memory search, and the
  opening words in traces, workflow and agent run history and the review queue, are left out
  for them. So is the text of what you asked for elsewhere: the task of a sub-agent, the
  arguments of a tool call that waits for approval, the title of a background task and why you
  decided it, also in the day report and the signed audit, the title, goal and steps of a mission or a
  company run, the question of an arena match, the prompts of your own workflows, what you
  wrote in a skill bundle, the prompt of a companion you hatch, what passive capture took in, and the
  note on a watched stock. They see that something runs or waits, not what it says. A task,
  mission or watched stock they added themselves is blank for them too,
  as the hub does not keep who added it.
- On the canvas and among the attachments they see only what guests put there. The images Nerva made
  are left out of their gallery.
- They cannot run a workflow you saved, only the built-in ones, and evals are yours alone: both would
  put your words before the assistant again and show them the answer.
- The channel inbox, which holds your phone chats, is yours alone: they see no
  thread in it and cannot answer in one. Nor can they start a reflection, which reads the
  conversation you are on; its lessons are left out of the status they see.
- **Shared pages.** Everybody who can open the hub reads every room, the notes, the Workshop projects,
  the research reports, the saved facts, the knowledge graph, the file vault and the Obsidian vault you
  connected. Whatever you put there, they can read. Names you give to things, such as a companion, a
  profile or a device, are not hidden either. What plays on a device is shown too, unless you marked it
  private: then they read only that the device is in use. In a room the
  assistant answers you as it does in chat, so its answer can repeat something from your own
  conversation, and everybody who opens that room reads it. You can make one room ask you more
  than the rest: open it in Rooms and set "asks at least" to Ask or Off. What is asked in that
  room, or by its members on another computer, then waits for you even while the approval mode is
  Auto. The setting only adds asking. A discussion of the agents in a room is yours to start and to stop.
  A guest renames or deletes only the rooms a guest made.
- **A chat guest, a website visitor, a webhook and a guest API key** each have a conversation
  of their own and cannot list any other. A webhook that starts a workflow runs it in that
  conversation too, one delivery at a time. The widget names its conversation with a random
  ID that lasts as long as the page is open.
- **An MCP client** gets one conversation per credential: clients that sign in with the same
  token share one. With your admin token, or a token you made with the `mcp:owner` scope, it counts as you. Any
  other client finds no message of your conversations with the tools it is offered, also with only one token
  set up.
- Conversations that only website visitors, webhooks or other people's MCP clients spoke in
  are listed apart, under **visitors** in Work → Sessions, so they never crowd out yours.
  After 7 days without a message each is archived; the next message brings it back. They are
  deleted only when you delete them or have turned retention on.
- `latest` never opens a conversation that only a guest or a visitor spoke in. Neither of them
  changes which conversation the hub is on, what the nightly reflection learns from, or what it comes
  back to after a restart.
- The hub's own microphone cannot tell who is speaking. Those messages are marked
  **unidentified** and the conversation is treated as yours.
- This needs both an admin token and a user token. With only one of them the hub cannot tell
  you from a guest, and everyone it lets in shares the conversations, as before.
- To let people on the user token see and continue your conversations again, set
  **Settings → Memory → People signed in with the user token** to `shared`.

### What you use Nerva for, in figures

**Home → Usage and cost** begins with **Insights** for the last 7, 30, 90 or 365 days: model calls, tokens
and estimated cost by day and model; which tools replies called and which one follows another; how often each
tool failed, why and on which day; at which hour
and on which day messages came in; how often each agent's runs ended without an error; the skills used, with
uses apart from views; and how many facts and skills were learned. `nerva insights --days 30` prints the same
in a terminal, and `/insights 7` in a chat gives the short version.

Under **Models and cost** each day and each model has a row, and a click on a heading sorts by it. The page says
what the figures rest on: how many calls carry the provider's own token count and how many were estimated here,
which calls have no known price, which nobody measured, and which days have no record. The cost is worked out from
the tokens and the published prices. Beside it stands what the cloud providers' own counts come to, request by
request, and how much more it can be for the requests that no provider confirmed. A day whose tokens were never
kept says "not recorded" and is never shown as zero.

Every figure is read from this hub's own records and no model is asked. The period is whole UTC days; hours
and weekdays are on your clock (**Settings → General → Timezone**). A chat you deleted is no longer counted,
and one imported from another assistant never is. When something could not be read, it is named and its
figures are left out. "At least" means that some chats or older runs could not be counted.

**Tool failures** are counted when a call that a model asked for ends, by day, also for scheduled work and for chats
you deleted later. Counting begins with the version that has it, and the page says since when. A call that was
refused counts as failed. A call that waits for your approval counts as neither, and what became of it after you
approved is in the Decision Inbox. Calls that a script made while it ran are not counted one by one. Only the
tool's name, the day, how the calls ended and the short reason are kept, for 400 days.

**Monitoring**, at the end of the page and with `nerva monitoring status`, says whether each of these records is
being kept, since when, when it was last written, and what to do when it is not. The command exits with 1 when
something needs a look. As shipped, Nerva sends its measurements to no collector.

**What one turn did and cost.** Nerva keeps a line for each turn for fourteen days, also over a restart: the
agents, models, tokens, times and the amount the cost ledger took for each model call, without your words or the
answer. To see why last Tuesday was dear, ask for the dearest turns of that UTC day:

```bash
nerva traces list --day 2026-12-22 --by-cost
nerva traces export --out turns.jsonl
```

The second line writes all of them as OpenTelemetry JSON lines; the button under **Monitoring** saves the same
file. Work outside a turn, such as titles and reviews after a reply, is in `nerva usage` and not here.

**To a tool of your own.** Programs that take OpenTelemetry over HTTP as JSON, such as the OpenTelemetry collector, can
show these turns as they happen. Nerva's tests use a stand-in for one. This is off until you switch it on and name the address:

```bash
nerva config set observability.trace_export_endpoint http://127.0.0.1:4318
nerva config set observability.trace_export_enabled true
nerva monitoring status
```

| Setting under `observability` | As shipped | What it does |
|---|---|---|
| `trace_export_enabled` | off | sends traces to the address below |
| `trace_export_endpoint` | empty | the collector; `/v1/traces` is added. https, or http on this computer |
| `trace_export_sample_rate` | 0.1 | the share of the turns that is sent, 0 to 1; never more than 60 a minute |
| `trace_export_content` | none | `text` adds your question and the answer, with keys and personal numbers masked |
| `trace_export_max_chars` | 500 | where each of the two is cut, 0 to 4000 |
| `trace_export_environment` | empty | a name for this installation, such as `home` |
| `trace_export_key_name` | empty | the name of a stored secret, sent as `Authorization`. Write the secret as `Basic …`, or the bare key for `Bearer` |

`nerva monitoring status` says how many were sent and left out, and why the last request was not taken. A request
that fails is tried once more and then given up; the turns stay in the history. What leaves, and what never does, is
in [Privacy](PRIVACY.md).

### What cloud models cost, and the daily limit

**Settings → Provider quota → Daily spend**, or `nerva usage` in a terminal, shows one UTC
day. **Requests to cloud providers** has a line for each provider and model: how many requests,
the tokens as the provider counted them (those read from its cache too) and what they come to. It
covers chats, tool rounds, background work, image questions, video questions and the approval judge.
OpenRouter reports what it charged for each answer, and that amount is used as it is; for the others
Nerva uses the prices it has recorded.

**What one answer may spend.** `llm.turn_cost_cap_usd` in Settings (0 is no limit of its own) is a
second limit, for one message: every agent that answers it, their tools and the sub-agents they wait
for count together. It is held in the same way as the daily limit below, and can only refuse more. An
answer that reaches it ends there and says which tools ran.

**The other limits of one answer.** **Usage and cost → Limits of one answer**, or `nerva limits`, shows
what the hub holds an answer to now: its time, how often the model may be asked, how often a failed
request is sent again, and the time and number of its sub-agents, each with its setting and what
happens there. An answer with tools is asked to finish when four fifths of its time or of its model
turns are used, and gets one last word without tools. If the model gives none, the reply lists the
tools that ran and how each ended. Time in which Nerva waits for your approval does not count.

**Change in Settings** sets the daily limit in dollars (`llm.daily_cost_cap_usd`, 0 is no limit).
With a limit:

- Before a request leaves, Nerva sets aside the most it is expected to cost: its text counted
  generously plus the longest answer it allows. If that no longer fits, the request is not sent and
  the reply says so with both amounts. Two chats that ask at the same moment cannot both use the
  same last cents, also when one of them runs in another Nerva process on the same profile.
- When the provider's counts arrive, the real cost replaces the amount set aside. A request that was
  stopped or cut off keeps it for the rest of the day and is shown as *not confirmed*, because the
  provider may have billed it. A request the provider refused costs nothing.
- While less is left than the smallest request that did not fit, automatic turns go to a local model.
- A model whose price nobody recorded is refused, since the limit could not be kept with it.

A very small limit can refuse the first request: a long chat with a large model can set aside some
tens of cents. The amount set aside is an estimate, so the last request of a day can still end a
little above the limit.

**To check the bill:** **Check with OpenRouter** (or `nerva usage --check`) asks what your key was
charged today and says whether it agrees, whether a difference fits in the requests that were not
confirmed, or that something else used the key. The other providers show a bill only on their own
pages: choose the same UTC day there and type the amount and the tokens under **Compare with**. What
you type is not saved or sent.

**Not counted:** cloud voices and transcription, the making of images and videos, web search
services, the hourly fee for text Google keeps in its cache, guests who use their own key, your other
Nerva profiles, and other programs that use the same key. A model behind a proxy on this computer
without a recorded price is counted after the turn, not before it.

## 6. Daily use

- **Chat** in the HUD (or the CLI). Replies stream; conversation memory + real-embeddings
  recall give continuity across sessions.
- **Session commands** in any chat: `/new`, `/undo`, `/retry`, `/branch`, `/open`, `/save` and
  `/compress` (manage the conversation), `/plan` (plan without changing anything), `/loop`
  (repeat a prompt on a cadence), `/btw` (a side question), `/context`
  (what fills the model's window), `/verify` (detect and run a project's tests and build,
  with an evidence ledger), `/sethome` and `/channels name <name>` (choose the Telegram chat
  Nerva's own messages go to, and name chats you can send to as `#name`), `/verbose` (what a long
  Telegram turn shows while it works). See
  [SESSION_COMMANDS.md](SESSION_COMMANDS.md).
- **Your clock and language:** Settings → general → `timezone` is the zone you live in, any
  [IANA name](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) (shipped as
  `Europe/Bucharest`). Every date and hour follows it, also when the hub runs in a container or
  abroad: the pages, what the model is told, reminders and jobs, new calendar events, the day
  report and the night, when Nerva does only what can be undone. A scheduled job follows a new
  zone after a restart. EN/RO at the top of the page sets the language, and the way dates are
  written with it. Reminders understand both: a part of the day ("mâine la 9 seara", "diseară la
  8", "tomorrow at 9 in the evening"), "poimâine la 9", a date ("pe 28 octombrie la 9",
  "28.10.2026 la 18:30"), "în fiecare seară la 9", "de luni până vineri la 8 și jumătate". A
  reminder with a word Nerva does not understand ("luni viitoare la 9") is refused and names the
  word; nothing is scheduled. "luni la 9" is asked back: once, or every week. In Romanian, the
  reminder is confirmed or refused in Romanian. With EN/RO set to RO, the pages are in Romanian, the names of
  the settings too, and so are the requests that wait for your approval, in the Decision Inbox and in
  Telegram. In the chat, `/help` and the commands you use every day (`/status`, `/stop`, `/queue`, `/new`,
  `/undo`, `/sessions`, `/approvals`, `/memory`, `/jobs`, `/remind` and others) answer in Romanian. Still in
  English: what a page repeats word for word from the hub or from a provider (the reason of a refusal, the risk
  of a command, a log, the one word for a state), the answers of the rarer commands (the table of `/context`, `/goal`, `/model`, `/worktree`, `/diff`,
  `/checkpoints`, `/egress`, `/suggestions` and others) and the `nerva` commands. A text of a page that
  has no Romanian yet is shown in English. The `nerva` commands tell the hour on the
  same clock. In the two nights
  when the clock changes, see
  [Choose a time when clocks change](automations-operations.md#choose-a-time-when-clocks-change).
- **Programs that take long:** an approved command can keep running in the background while you go on (a
  build, a server), also on a machine you reach over SSH, where it goes on when Nerva is off. `/processes` or **Background programs** reads and stops them, and `/verify start`
  starts a project's own server; see
  [/processes](SESSION_COMMANDS.md#processes--programs-that-run-in-the-background-h302).
- **Voice** (optional): push-to-talk dictation + spoken replies. Ask for a voice note or a sound file and it stands in
  the answer, also on Telegram; a voice that is not on this computer waits for your approval first. See [VOICE.md](VOICE.md).
- **Autonomy:** Nerva can work proactively (watchers → proposals → an **approval queue**
  for anything reversible/irreversible). Proactive pushes are capped (**≤4/day** interrupt
  budget), and a runaway is halted by the kernel's budget/loop breaker.
- **Your Telegram bot** is connected from a terminal while the hub runs: `nerva channels setup telegram`
  asks for the token from @BotFather, checks it with Telegram, stores it encrypted and starts the bot,
  without a restart. Give it your numeric Telegram user id and the bot hears only you, or press Enter and
  pair your phone with the link it prints. Behind a network that blocks Telegram, name a proxy
  (`http://host:port` or `https://host:port`) in the same place: the bot then goes through it and no other
  way. `nerva channels trial telegram` sends you a few test messages and two test files and says what
  arrived. With `--all` it also checks formatting, the command menu and a group's topics, and cuts the bot
  off from Telegram for about 20 seconds to see it come back by itself; you press two buttons and send one
  command. With `--steps voice` it asks you for a voice note and follows it to the spoken answer. To find a
  command or a skill from any Telegram chat, type the bot's name and a word
  ([search as you type](SKILL_COMMANDS.md#search-as-you-type-in-telegram)). `nerva channels status`, `test` and `activate` show the connection, check it and start it again after
  a change. The same is in **Connect → Channels**: the Telegram card has the steps, the test, a switch, a link
  to pair a phone and the people who may write, whom you approve or revoke there. The browser and voice
  channels have cards of their own. A channel you switch off (`nerva channels deactivate telegram`, `web` or
  `voice`) stops at once and stays off after a restart. When you set owner ids, the bot answers only those,
  also when you approve someone else; the card says so. A bot reads messages by asking Telegram for them; Nerva
  has no webhook mode and speaks only to `api.telegram.org`.
- **From your phone, in the chat with your bot,** you decide with buttons. A request that waits for you arrives
  as a card: the first button shows the whole request, and the message it opens has the button that approves it.
  When Nerva has to ask you something, the answers are buttons too, with **Other** for your own words. That needs
  a model that may use tools (`llm.tool_loop_enabled`).
  `/model` alone shows which model answers there and a list to tap: providers first when there are many models,
  eight on a page, the one in use marked. A tap sets the model for that conversation, as
  `/model <provider>:<model>` would, and **Let Nerva choose** takes it back. A model that would send your messages
  off this machine asks once more, with the provider and the price (for a preset of several models, of each one
  in the cloud), and is offered only when
  `llm.chat_cloud_models` allows it. Only the owner gets the list. It works for 15 minutes, until you use it, ask
  for a new one or restart the hub.
- **Plugins & channels** (weather, news, Telegram, Gmail, …) are **opt-in** and run under a
  declared network/data policy; nothing reaches the cloud unless you enable it.

### Choose what the bottom bar shows

Every page except Glance ends with a bar of live readouts. Choose **Readouts**
(**Indicatoare**) at its right end, or right-click a readout, to show or hide each
one. A readout you add is shown at every window width; the bar takes another
line for it. The choice is kept in this browser.

| Readout | Shown at first | What it says |
| --- | --- | --- |
| Agents, This machine, Channels, Active sessions | yes | who works or waits for you, memory and GPU, connected channels, recent sessions |
| Running reply | no | for the reply being written in this tab: the time since you sent the message, the words so far as an estimate of tokens, and its tool calls; then how many more messages wait behind it |
| Context used | no | how full the model's context was at its last call, as the hub measured it |
| Time in this chat | no | since this window opened the chat |
| Next scheduled job | no | the time and name of the next job the scheduler has |
| Incoming webhooks | no | how many are on, or that receiving is off |
| Search key | on a wide window | the key that opens the search sheet |
| Interface version | no | the version of the page this tab runs |
| Nerva version and runtime | always | the hub's version; it warns when the page, the hub and the code on disk differ |

**Running reply** and **Context used** follow the reply that is being written.
They read what the reply already sends to this tab, so they ask the hub for
nothing more. Context is **not reported** until a model call ends and the
provider gave its token count, or when `status_bar_fields` in **Settings →
Display** leaves out `context_detail` and `context_pct`. The job and webhook
readouts are read once a minute and need the owner's sign-in.

A channel that lost its connection is named also when **Channels** is hidden.
What leaves this computer, the microphone and the approval mode are in the bar at
the top of the page. They are always shown and are not part of this list.

### Attach a picture

Paste, drop or choose up to eight pictures of at most 4 MiB each in the desktop chat, or use
`nerva chat --image PATH`.

- **What it is comes from the file itself**, not from its name. PNG, JPEG, GIF and WebP go on as they
  are; BMP, TIFF and AVIF become PNG. The desktop draws an SVG first; elsewhere export it as PNG.
- A JPEG, PNG or WebP photo is turned the way the camera noted, and its EXIF, XMP and IPTC notes,
  which can hold the place it was taken, are removed before it is stored or sent. A picture without
  such notes, and with nothing to turn or convert, keeps its exact bytes.
- An empty, damaged or animated picture, a TIFF of several pages, a HEIC photo, or one of more than
  8,192 pixels on a side or about 17 million pixels is refused with the reason. The model is not
  asked and nothing enters the conversation.
- If the model's server refuses the question because the pictures are too large, Nerva sends smaller
  copies once and says so with the answer. After any other refusal the pictures are not sent again.
  Where the answer is a place on the screen (a click, or finding an element), no smaller copy is sent.

A picture the agent opens with `file_read` goes through the same reader, with the limits of that
tool, and so do a Telegram photo and the **SCREEN REFLEX** and **VLM · DESCRIBE** panels. An
image address given to `POST /api/vlm/describe` is read by Nerva, never by the model's server, and
an address inside your network is refused.

## 7. Admin panel (`/admin`)

Settings & secrets (encrypted at rest), the **security audit log** (verifiable), the
**network monitor** (`/api/admin/network/calls` — prove local-only agents make zero
outbound calls), **capability readiness** (`/api/metrics/capabilities`), **north-star +
guardrail** metrics (`/api/metrics/north-star`), APM, and the **kill-switch**.

### Find and change a setting

- **Search every setting** by any words of its name or description, in any order, with or
  without diacritics.
- The name of a setting is a link to its own field. An address that ends in
  `#setting=memory.context_engine` opens the page with that field found, marked and ready to edit.
- **Save** sends only what you changed and names it when the hub has stored it. An edit that
  comes back to the stored value is no change. Nothing is saved while you type: several settings
  decide what Nerva may do, so a change is always a step of its own.

### Settings → Configuration

One box that changes any value by its name, and the map of where everything is:

- Type a name (`EXA_API_KEY`, `NERVA_PORT`, `TELEGRAM_ALLOWED_USER_IDS`, `llm.tool_loop_max_iterations`)
  and its value. A key goes to the encrypted store, a plain variable to your `.env` file with the
  rest of the file kept. A name the build does not declare is refused with the closest one.
- The answer says whether the value is in effect or waits for a restart; what waits is listed.
- **reload files and keys** has the running hub take what you changed in a terminal or an editor.
  A `.env` file that is a link or a pipe is only read at start: it is named, and its values stay.
- The hub's security switches, limits and folders are not changed here: edit `.env` and restart.
- Below, what differs from the defaults and where each value comes from. The full page is
  [`CONFIGURATION.md`](CONFIGURATION.md).

In a terminal: `nerva config set NAME`, `unset NAME`, `reload`, `effective`, `map`.

## 8. Your data & controls

Everything lives under a gitignored data root on your disk. You can **export** (`POST
/api/admin/export`), **forget/delete** (`POST /api/admin/forget`), set **retention** TTLs,
and **back up** (`POST /api/admin/backup`, encrypted; keep a copy of the key the answer names). See [PRIVACY.md](PRIVACY.md)
for what (optionally) leaves the machine, and [SECURITY.md](../SECURITY.md) /
[THREAT_MODEL.md](THREAT_MODEL.md) for the defenses.

### Plan a task and review the result

The board is under **Projects**. It is off until you turn on **Owner Kanban board tools** (`llm.kanban`) in
Settings; agents can start cards when **Governed Kanban worker dispatch** (`llm.kanban_dispatch`) and the agent
tool loop (`llm.tool_loop_enabled`) are on too. The board says which of them is missing.

1. **New task** makes a card. In **Triage** it is only an idea: one line is enough. A model on this computer can
   estimate it, give it a clearer text (**Specify**; your own words stay on the card as a comment) or split it into
   two to five linked cards (**Decompose**), each for the agent whose description fits it best. When the model finds
   that the card is one piece of work, Decompose writes it out as one clear task instead. It can be wrong, and it
   only writes cards. Details are [below](#let-the-local-model-plan-your-cards).
2. Choose an agent on the card and move it to **Ready**. Under **Orchestration** you can set the agent that is
   chosen for new cards when you name nobody.
3. **Request dispatch** asks for your approval, card by card. An agent starts a card only after you approve it.
4. What an agent hands in waits in **Review**. On the card, under **Review**: **Request changes** sends it back
   to the agent that made it, which reads what you wrote; **Reopen without a comment** sends it back as it is;
   **Accept as done** finishes it. The folder of the card is left as it is.

The hub also asks you whether an agent may review the card: the one that was named as reviewer, now or the last time
it was handed in, or, when nobody was ever named, the agent the card is assigned to, which is usually the one that made it. When you decide first, that question
is withdrawn. While a reviewer is at work the card is its own: wait, or terminate its run and unblock the card, which
is then in review again. When the card was handed in again since you opened it, the buttons under **Review** refuse
your decision and ask you to read the new result. Dragging the card, its status menu and the terminal do not check that.

**Stop the worker and review** takes a card from an agent that is still working on it. It needs a reason. The
card's history keeps who did it, why, and which run ended; what the agent already did is not undone, and nothing
it still tries to write on the card counts. A card with a judge (below) goes to review without the judge then.

In a terminal or your own chat (`/kanban …`): `nerva kanban request-review <card> [--reviewer <agent>]`,
`request-review <card> --force --reason '…'`, `request-changes <card> '…'`, `reopen-review <card>`,
`complete <card>`.

### Let the local model plan your cards

- **Read first.** Under **Orchestration**, *Let me read new cards first* keeps the cards that Decompose makes blocked
  until you unblock them (`nerva kanban unblock <card> …`), also over a restart. Without it they are ready at once,
  or wait for the card they depend on. Either way an agent starts a card only after you approve it.
- **By itself.** *Auto decompose* lets the hub do it for the oldest cards in Triage, on every board that is not
  paused, while its workers are on (`llm.kanban_dispatch` and the agent tool loop, and the autonomy mode is not off).
  It is off as shipped. A pass takes one card; `llm.kanban_auto_decompose_per_tick` (1 to 10) changes that. The hub
  leaves alone what came back to Triage after a worker was on it or after it was planned before, and every card of an
  imported board: those wait for you. A card the model has no plan for is not tried again until you change its title
  or description; its history says why. While the model reads a card,
  the hub goes on with other approved work.
- **The limit.** Estimate, Specify, Decompose and the hub's own pass may ask the model `llm.kanban_planning_daily`
  times a day together (40; 0 switches them off). **Orchestration** shows how many are used. A request that reached no
  model is not counted, nor is a card that is too long to send; one that the model was asked and did not answer is.
- **In a terminal or your own chat**: `nerva kanban create "sort out the garage sale" --triage`, then
  `nerva kanban decompose <card>` or `specify <card>`. `--all` takes the ten oldest cards in Triage.

### Let several agents work and one check them

A **swarm** is one goal for several agents: up to eight workers side by side, a verifier that checks what they hand
in, and a synthesizer that writes the answer. **New swarm** on the board makes it, or:

```bash
nerva kanban swarm "Compare two routers for a flat of 90 m2" \
  --worker "vision:Read about router A" --worker "veronica:Read about router B" \
  --verifier athena --synthesizer jarvis
```

It writes ordinary cards and links them, all of them or none; `--idempotency-key` makes sure that the same swarm sent
twice is made once. The verifier must be an agent that is not one of the workers. You approve each card before it starts, with the
results it builds on in the text you approve.

- The verifier's agent can only finish its card by saying that the results hold. Otherwise it blocks the card and says
  why, and the answer is not written. The swarm then waits for you: unblock the card to have it checked again, or
  finish it yourself to accept the results as they are.
- A worker that fails holds the verifier back in the same way. Archiving a card lets the ones after it go on without it.
- The workers share a **blackboard**, notes that all of them can read. Each card of the swarm shows it with the state of the
  whole swarm; `nerva kanban show <first card>` prints both.

### Let a judge decide when a card is done

Tick **Goal mode** when you create a card (`nerva kanban create "Monthly report" --goal --assignee jarvis`)
and write in the description what the result must have. The worker cannot finish such a card by itself.
What it hands in is read by a judge: one request to a model on this computer, which gets the card, the
hand-off and the names of the attached files, and nothing of the worker's conversation. If something is
missing, the worker gets the reason and goes on. After 20 turns or 20 refused hand-offs (or the number you
chose, 1 to 50) the card stops and waits for you.

- What you hand in goes to the same judge, on the card's page (**Judge**), with `nerva kanban complete`, or in
  a move of several cards.
- The judge reads words. It does not open files or run anything, so it can be wrong.
- When no local model answers, the card is not done; it waits for you. **Accept without the judge**
  (`nerva kanban complete <card> --accept`) finishes it on your word, and the card's history says so.
  A card that stops twice for the same reason is moved to Triage; you can accept it there too.
- The model is the one you set for side questions (`JARVIS_AUX_ONESHOT_MODEL`), else your active local model.

### Hear on Telegram how a card goes on

Press **Subscribe channel** on the card, or `nerva kanban notify-subscribe <card>`. You get one message when
the card is done, stops and waits for you, gives up after failed attempts, is ready for review or is sent
back; several changes since the last message come together. Cards that depend on it, and cards its worker
makes, are subscribed too.

- Messages go to your home channel, or to your own chat with Nerva. A chat you gave a name can have its own
  subscription: `--chat-id '#dev'`. No other chat can be named.
- They wait during your quiet hours and while the emergency stop is on.
- A message that did not arrive is tried again. One that may have arrived (Telegram did not answer) is not
  sent twice; the card and `nerva kanban notify-list` say so.
- The message has the card's title and the first words of the result or reason. For a card of an agent that
  never leaves this computer (Frigga, Ultron, Howard) it says only that something changed.

### Let a card answer in the chat that asked for it

Type `/kanban notify-subscribe <card>` in your desktop chat, or in your own direct chat with Nerva on Telegram.
That conversation hears how the card goes on. `--delivery-mode` says how:

- `notify` (the default): a line in the chat, with the same words as above.
- `wake`: when the card is done, stops and waits for you, gives up or is ready for review, Nerva reads the card in
  that conversation and answers in its own words.
- `notify+wake`: both.

A turn that a card starts is a turn nobody sat down for, so it has the limits of one:

- It runs on this computer's model. The card's text counts as somebody else's words: an action that needs your
  permission waits for it, also one that your settings would let through in an ordinary message of yours.
- It counts as one interrupt of the day (`autonomy.interrupt_budget`). When they are used up, in your quiet hours,
  under the emergency stop, in plan mode or while you are writing in that chat, it waits and runs later.
  `nerva kanban notify-list` says what a turn waits for.
- It runs once. A turn that failed, or that a restart cut off, is not run again; after a failure the chat gets the
  line instead.
- After `/new` or `/undo` the subscription goes along with the chat. If the Telegram chat shows another
  conversation by then (`/open`), it gets the line, and nothing is woken.
- Cards made under the card inherit the subscription and send lines only. So does a card of an agent that never leaves
  this computer.

In a group nothing can be woken. `/kanban notify-unsubscribe <card>` in the same chat ends it; from a terminal, add
`--chat-id session:<id>` as `notify-list` prints it. To be told about every card that you or Nerva make in a chat,
turn on **Tell the chat in which a Kanban card is made** (`llm.kanban_auto_subscribe`, off by default): lines, no turns.

### Move a board to another computer

1. On the old computer: `nerva kanban boards export` (or **Export board** in the board's menu). It can
   be in use meanwhile. The answer names the archive; it never writes over a file that is there.
2. Copy the archive into the `kanban` folder of Nerva's data on the new computer.
3. There: `nerva kanban boards import <archive>` (or **Import board**). You always get a new board; when
   the name is taken it gets a number.

The cards keep their numbers, their text, what waits for what, their history and attachments. What
belongs to the old computer stays there: running workers, folders, the chats that asked to be told,
approvals. Nothing on the new board starts by itself, since the old computer may still be working on
the same cards: a card that could run is **blocked** until you unblock it, one by one
(`nerva kanban unblock <card> …`) or by selecting several in the HUD. The answer also says how many
cards worked in a folder (give the board its folder here), had a project this profile does not know,
or came without an attachment. A parked card keeps its date (below); one whose date passed on the way is
blocked like the others. A board on which dispatch was paused arrives paused.

A board appears only when it is complete. When Nerva stops in the middle of an import there is no board;
import the archive again.

### Park a card until a date, or pause a board

- `nerva kanban schedule <card> --at '2026-12-31 09:00'` parks a card until then; `--at +2h`, `'in 3 days'`
  and `'tomorrow at 9'` work too, on your clock, up to a year ahead. In the HUD it is **Goes on by itself**
  on the card. Do the same again to change the date; `nerva kanban unblock <card>` lets the card go on now.
  Without `--at` it waits until you unblock it.
- On its date the card is ready again, or waits in **Todo** while a card it depends on is open. Nerva looks
  once a minute (setting `system.autonomy_tick`). When Nerva was off or stopped by the emergency stop, the
  card goes on at the first look after that. It starts no work by itself: a worker still needs your approval.
  An approval that was already waiting when you parked the card with a note is out of date: answer it either
  way, and the card is proposed again.
- With agent work on (`llm.kanban_dispatch` and the agent tool loop) Nerva then asks you to approve its worker, on
  whichever board the card is. (Cards without a date are only asked for by themselves on the default board; on another
  one press **Dispatch**.) When it cannot be started, because it has no agent, its folder may not be used, its last
  attempt has to rest, or Nerva's rules for actions refuse its worker, the card's history says why, and the other cards go on. Put that right and it is asked for.
  When every place is taken (`llm.kanban_max_workers`), it waits for one.
- When you say no, Nerva does not ask again by itself until something on the card changes or its next date comes. To be
  asked now, press **Dispatch** or type `nerva kanban dispatch`.
- `nerva kanban boards pause <board>` (or **Pause dispatch** in the board's menu) keeps a board from
  proposing or starting anything, also after a restart. What you had approved waits and runs after
  `boards resume`. A worker that is on a card finishes it, and dates still come.

All of this works as `/kanban …` in your own chat as well.

### Follow a board in the terminal

`nerva kanban watch` prints what happens on your current board as it happens: cards made, taken by a worker, finished,
blocked. `--assignee`, `--tenant` and `--kinds completed,blocked` narrow it down, and `nerva kanban --board <board> watch`
follows another board. `nerva kanban tail <card>` prints the whole history of one card and goes on with it. Ctrl+C ends
both. When Nerva is started again in between, they wait for it and go on where they were. In a chat, use
`/kanban show <card>`, or `/kanban notify-subscribe <card>` to be told.

### When a card is stuck or keeps failing

- **Its worker is gone** (Nerva stopped while an agent worked on the card). The next Nerva releases such
  cards by itself, on every board, also with worker dispatch off or the board paused. To do it now: **Check
  and recover interrupted run** on the card, or `nerva kanban reclaim <card>`.
- **You want to stop a worker that runs**: **Terminate run** in the card's worker history, or the same
  `reclaim` command. **Stop the worker and reassign** (`nerva kanban reassign <card> <agent> --reclaim`)
  also gives the card to another agent.

Either way the card is then **blocked** until you unblock it, so you can first look at what the worker
already did: what it changed is not undone. Nothing that worker still tries to write on the card counts.
A result it had already recorded is kept.

A card that fails twice in a row stops by itself and says so. Change that number for every card with the
setting `llm.kanban_failure_limit` (1 to 20), for one card with `--max-retries` when you create it, or for
one round with `nerva kanban dispatch --failure-limit N`. Unblock the card to let it try again, or give it
to another agent; the count starts from zero. Stopping Nerva or terminating a run is not counted.

**What is wrong and what to press.** A card in trouble shows a warning at the top of its page, and **Stats &
diagnostics** above the board lists all of them. Each warning has its buttons, the suggested one first:

- *It stopped after failures*, *it waits in Blocked for a day*: **Let it try again** or **Let it go on**, answer it
  with a comment, or give it to another agent (you choose which one).
- *Its worker claimed cards that do not exist*: stop that run and take the card back, or stop it and give the card
  to another agent.
- *It is ready and nobody started it*: ask to start the ready cards of the board. You still approve each start. If it
  cannot be asked for, the button is off and says why: the board is paused, dispatch is off, there is no free
  place or no agent of that name, other cards come first, or the start already waits for your approval.
- *It waits for a review and holds up the cards after it*: say what was done and complete it, or unlink the two
  cards. *It runs before a card it depends on is done*: unlink them.
- *Its summary names a card that does not exist*: correct the summary.
- *It is in triage and this hub has no local model to plan it*: move it on yourself.

A press is only done if the card still has the status, the run and the history you saw. If something other than a
comment happened to it in the meantime, nothing is done and the page shows the card as it is now. The warnings are worked out anew each time and go away when the trouble does. `nerva
kanban diagnostics` (or `/kanban diagnostics`) prints them with the command for each way out; moving a card out of triage is only on its page. When a
card counts as stuck is up to you: `llm.kanban_diag_blocked_hours` (24), `llm.kanban_diag_ready_minutes` (30) and
`llm.kanban_diag_block_cycles` (3, in a day).

## 9. Upgrading

See [UPGRADE.md](UPGRADE.md) (close Nerva, then `UPDATE.bat` on Windows or `python3
scripts/update_repair.py --update`; the venv is reused and schema migrations apply automatically).
An update that was cut off is put right by the next start, or by the same program.
Uninstall: **Settings → Restart and update → Uninstall** shows exactly what goes and asks for your approval, or `./uninstall.sh --confirm` / `UNINSTALL.bat` with Nerva stopped. Your data stays unless you choose to erase it too.

# Extending Nerva: which seam to use (H569)

The most common contributor mistake is building against the wrong seam. This table says,
for each thing you might want to add, where it goes, whether someone outside this
repository can add it without a pull request, and what governs it. Hermes publishes the
same kind of "I want to add X" map (acp-mcp-dev.plugin-interface-map).

| I want to add… | Seam | Out-of-tree today? | Governed by |
|---|---|---|---|
| a tool the assistant can call, an owner slash command, or an observer of lifecycle events | a declarative extension (`docs/EXTENSIONS.md`; `agents/core/extensions/`) | **yes** — an author folder, a Python distribution (`nerva.extensions` entry point) or a pack, installed with `nerva extensions install`; start from [the example](examples/extensions/tide_notes/README.md) | static checks, sealed sandbox verification, an `extensions.install` approval card, consent to the declared surface, isolated activation |
| a page of your own in the desktop app | a UI plugin: a manifest, scripts and styles in a GitHub repository or a folder ([guide](developer/ui-plugins.md); `agents/core/ui_plugins/`) | **yes** | the owner reads every file, a `ui_plugins.install` approval card binds them, and the page runs in a sealed frame without the hub, the network or a sign-in |
| a script that runs on a lifecycle event and can block a tool call | an owner hook (`docs/HOOKS.md`; `agents/core/hooks/`) | **yes** — any program, in any language | a `hooks.define` approval card binding the argv and file hashes; `hook.exec` with the kernel on |
| a model provider (request shaping hooks, catalog) | a signed provider package (`agents/core/llm/providers/packages.py`, Settings → Provider packages, `nerva provider package`; [how](#a-model-provider-as-a-package)) | **yes** | quarantine, signature, owner admission, sandboxed hooks (`agents/core/llm/providers/hook_runtime.py`) |
| one more server that speaks the OpenAI chat protocol | your own endpoint (Connect → Integrations → Your own endpoints, or `nerva provider custom create`) — no code | **yes** | your activation of that address, model and data policy; its key is kept encrypted for that address |
| a cloud model provider that ships with Nerva | one `ProviderProfile` in `BUILTIN_PROFILES` (`agents/core/llm/providers/__init__.py`): identity, dialect, address, key names, default headers, request limits, models, data policy. The router, the settings, the Integrations page, the model picker, the key check, fallback models, helper tasks and job pins read it, so a new one needs no line in any of them | no — in-tree only | the declaration is checked when it is written; a new dialect also needs an adapter in `agents/core/llm/backend_factory.py`; agent policy and strict-local agents are decided before it |
| text-to-speech or speech-to-text through a local command | a config-driven command provider (`agents/core/voice/provider_registry.py`) — no Python | **yes** | owner-approved voice command settings (`settings.voice_command` card) |
| a tool server speaking MCP | an MCP server entry (`docs/MCP_GUIDE.md`, `docs/MCP_CATALOG.md`; `agents/core/mcp/`) | **yes** | per-server configuration, timeouts and the tool surface's approvals |
| a skill (instructions, optionally signed code) | the skills pipeline (`docs/SKILLS_CATALOG.md`; `agents/core/skills/`) | **yes** | signing, quarantine, `skill.install` / `skill.generation` gates, skill sources (`skills.tap_add` card) |
| a password manager or another source of keys | a described adapter, a JSON file that fixes one program and its arguments (`docs/SECRET_SOURCES.md`; `agents/core/security/secret_sources/command.py`) — no code | **yes** | the owner's approval of the exact description and program (`nerva secrets command approve-extension`) |
| a web search backend | `SearchProvider` (`agents/core/plugins/web_providers.py`) | no — in-tree only: it sees every query and the configured keys | a pull request; at run time the egress manifest it dials under |
| an image or video backend | `ProviderBase` + `ProviderRegistry` (`agents/core/media_providers.py`) | no — in-tree only, no implicit discovery | a pull request |
| a browser | the driver behind an approved browser plan (`agents/core/browser_playwright.py`) | no — in-tree only, and Chromium only: no other browser can be held to checked addresses (`agents/core/browser_transport.py`) | a pull request |
| something that starts the hub for its next scheduled job when it is not running | `jobs.wake` = `file`: your scheduler reads `jobs/wake.json` and runs the command in it ([how](automations-operations.md#have-the-hub-started-for-its-jobs)). Or a class with `arm` and `disarm`, given to `register` in `agents/core/autonomy/jobs_wake.py`; its name is then a choice of that setting | the file **yes**, a class no | the owner's setting, off by default; what is run only starts the hub, whose own scheduler fires the job with every check it has |
| a place to run commands | a terminal target (`agents/core/environments/targets.py`), one of the kinds built in | the target **yes**, a new kind no | `JARVIS_TERMINAL_SSH_HOSTS` for a machine over SSH, and the approval every command there needs |
| a messenger with an HTTPS address that can be asked for new messages | an extension that declares `channels` ([how](EXTENSIONS.md#add-a-messenger-h091); `agents/core/channels/packages.py`) | **yes** | as any extension, then your own switch (`nerva channels enable`); its code is sealed, Nerva makes each request to the one declared host, under `channel.send` |
| a chat platform that needs an open connection, media or buttons | `ChannelAdapter` (`agents/core/channels/base.py`) | no — in-tree only | a pull request |
| a memory store | `VectorStore` (`agents/core/memory/store.py`) and its row in `PROVIDERS` (`agents/core/memory/providers.py`) | no — in-tree only: it holds the owner's own words | a pull request |
| a model backend class (not a request-shaping package) | `LLMBackend` (`agents/core/llm/base.py`) | no — in-tree only | a pull request |

## The growth contract: new methods come with defaults

An implementation written against one of the seams above must keep working when Nerva
adds a method to it. So a seam grows only through methods that have a default
implementation; the set of abstract methods each seam requires is frozen and pinned by
`tests/test_h569_seam_growth_contract.py`:

| seam | required (abstract) methods |
|---|---|
| `ProviderBase` | `name`, `kind` |
| `LLMBackend` | `generate` |
| `ChannelAdapter` | `start`, `stop`, `send` |
| `VectorStore` | `add`, `get`, `remove`, `remove_where`, `search`, `search_by_sender`, `search_by_text_subset`, `clear`, `__len__` |
| `SearchProvider` | `configured`, `search` |
| provider package hooks | required: `prepare_messages`, `build_extra_body`, `build_api_kwargs_extras`; optional (with defaults): `get_max_tokens`, `supported_reasoning_efforts` |

Adding an abstract method, or a required provider-package hook, fails that test. The
change is then deliberate: give the method a default instead, or change the fixture and
this table in the same commit and say which implementations it breaks. The test also
builds a minimal implementation of each seam with only the required methods, so a
method that loses its default is caught the same way.

A `ChannelAdapter` also names, in its `descriptor`, the governed kinds it sends under
(`send_kinds`): the channel manager does not register one that names none, one whose `send`
is no coroutine function, or anything that is not a `ChannelAdapter`. `send` answers a `SendResult`; sending again, the typing sign and the
order of a conversation's turns come from the base class.

When a plugin may come with Nerva instead is in [PLUGINS.md](PLUGINS.md#when-a-plugin-is-allowed-to-come-with-nerva).

What is not yet open: third-party packages cannot register a memory store, a chat
platform, a media backend or a web search backend; those seams are in-tree classes
selected by configuration.

## What each replaceable part promises

What an implementation is handed, what it answers with and how it fails is a contract of
its own for each capability. The routing around it (who may use it, what it may reach, what
is asked first) stays where it is when the implementation changes.

| capability | it is handed | it answers with | how it refuses | added, chosen, removed | when it cannot answer |
|---|---|---|---|---|---|
| models: `LLMBackend`, or a provider package's hooks | the messages, the model's name, the limits of the call; a package's hooks get data only, no network | the reply's text; a hook answers with the changed request | an exception; a package that breaks its declared shape is not used | a package is quarantined, admitted by the owner, removed or rolled back in Settings → Provider packages; the model is chosen per task | the routes the owner put in the fallback chain, in order |
| memory: `VectorStore` | vectors with their text and metadata, and filters | rows with a score; how many a removal took away | an exception: the write is reported as not kept | chosen with the setting `memory.vector_backend`, or `VECTOR_BACKEND`, read at start; `nerva memory move` changes it live, with the texts | a file on this computer: beside a service there is always one ([the life of a memory provider](#the-life-of-a-memory-provider)) |
| web search: `SearchProvider` | an HTTP client bound to one egress identity (`plugin_id`), the search settings, the query, how many rows | rows of `title`, `url`, `snippet`; the caller marks them as text from outside | `ProviderFailure` with a reason, or `PolicyBlock` when a rule refused the request | `register_search_provider` and `unregister_search_provider`; `JARVIS_WEB_BACKEND` names one, `auto` takes the first the owner configured | with `auto`, one other backend the owner configured, named in the answer (`rescued_from`); never after a `PolicyBlock`, and never for a backend the owner named, unless `JARVIS_WEB_RESCUE=1` |
| browser: `BrowserProvider` (`agents/core/browser_providers.py`), which hands over a driver as in `agents/core/browser_playwright.py` | one approved plan and the addresses it may reach, already resolved | what the plan asked for, cut to a limit | a named reason; the plan stops there | in-tree; `JARVIS_PLAYWRIGHT_BROWSER` names one, `JARVIS_BROWSER_*` says what it may reach | nothing takes over |
| speech: a command (`agents/core/voice/local_providers.py`) | an argument list with whole-word placeholders: `{output}` (one time), `{text_file}` and `{lang}` to speak; `{audio}` (one time) and `{lang}` to write down; without `{text_file}` the text comes on stdin | a WAV file, or the text on stdout | an exit code other than 0, a time limit, a file that is no sound | a `settings.voice_command` card binds the argument list and the program's content; removed in the voice settings | to speak, the next engine of the chain; to write down, the answer says so (`[STT error: …]`) |
| secrets: an adapter (`agents/core/security/secret_sources/command.py`) | an argument list with one named value in each `{parameter}`, the unlock value in the one variable it names | the key on stdout | an exit code listed in `missing_exits` for "no such entry", any other for a refusal | `approve-extension` and `remove-extension` (`docs/SECRET_SOURCES.md`) | nothing takes over: a name bound to a source never falls back to an older copy |

`tests/test_h569_adapter_lifecycle.py` takes one search backend that nothing else knows through
all of it: unknown, added, chosen, failing with another one taking over, blocked by a rule with
nobody taking over, and removed, after which neither its name nor its remembered answers are used.

## A model provider as a package

A package is one directory with `provider.json` (`schema_version` 1, `id`, `aliases`, and `replacement_target` when it
takes the place of one of Nerva's own), `main.py` with `register_provider()` and its hooks, and, if the author wants,
`profile.json`: a proposal with `display_name`, `default_base_url`, `auth_type`, `backend_kind`, `api_mode`,
`capabilities`, `fallback_models` and `hooks`. The owner sees the proposal and can change every line. What the vendor
does with prompts is not in it: only the owner states that, and it is "unknown" until they do.

It reaches the hub in one of two ways: put the directory in the folder that `nerva provider package list` names, or
install it with pip in the hub's own environment, with an entry point in the group `nerva.model_providers` that names the
Python package holding these files. From pip, Nerva takes only files whose sha256 is the one pip recorded. It never
imports the package. (`pip` itself runs an author's build code for a source archive: use a wheel,
`pip install --only-binary :all: --no-deps NAME`.)

Before the first one, `nerva provider package list` says what the hub still needs: `NERVA_PROVIDER_PLUGINS=1`,
`NERVA_ACTION_KERNEL=1`, a sandbox image pinned by its digest in `NERVA_ACQUISITION_SANDBOX_IMAGE`, Docker, and a signing
key (`nerva provider package signing-key`, once). The same steps are buttons in Settings → Provider packages.

| Step | Command | What holds |
|---|---|---|
| Copy and sign | `nerva provider package stage NAME` (`--source pip` for one from pip) | The hub keeps its own signed copy. Later changes in the folder do not reach it. None of its code runs |
| Read | `nerva provider package show ID` | Address, models, key type, hooks, files, image, and the hash of all of it |
| Approve | `nerva provider package approve ID --hash SHA256` | For exactly that hash. `deny` refuses it |
| Install | `nerva provider package activate ID` | The Action Kernel is asked again. The model that answers does not change |
| Key | `nerva provider package credential-set PROVIDER` | Read from stdin, kept encrypted, bound to this copy. The package's code never gets it |
| Choose | `nerva provider package select PROVIDER --acknowledge-unknown-price` | Also asks for `--acknowledge-data-policy` when the vendor may train on prompts or its policy is unknown |
| Stop | `nerva provider package clear`, or `revoke PROVIDER` | `clear` gives the usual route back. `revoke` also deletes the key, and that copy can never be installed again |
| Update | `revoke PROVIDER`, then approve, install and key the newer copy | One copy of a provider is active at a time from each source. Revoking withdraws earlier approvals for that provider too |
| Forget | `nerva provider package discard ID` | For a copy that is not active. The hub keeps up to 64 copies |

The signing key is in the folder `acquisition/signing` of the hub's data. If it is lost or cannot be read, no package can
be checked: every step refuses and names the folder to put back from a backup, whole, because the file that opens the key
is in it too (with `NERVA_SECRET_KEY` set, that value is needed as well). A new key is not made while something is there
that the old one signed, an acquired skill or extension included. The console's Acquisition page can make the same key and
keeps to the same rule. Without a backup those packages are lost. With the hub stopped, move `provider-plugins/packages`
away, `acquisition/packages` too if it holds any, and `acquisition/signing` if a key is there that cannot be read. Then
start again from `nerva provider package signing-key`. `nerva provider package clear` works without the key.

## A context engine

What becomes of the older messages of a long conversation is the choice of a context engine
(`agents/core/context_engines.py`). To add one, subclass `ContextEngine`, give it a `name` and
`does` (the end of a sentence that starts with "older messages"), and list it in `ENGINES`;
name it in the choices of `memory.context_engine` in `agents/core/settings_db.py` too, and a
test holds the two lists equal. Override one or both of:

- `select(window, saved, budget)`: the messages for this request. `window` is the latest ones,
  `saved` the whole conversation. Return messages out of `saved`, in its order, ending as
  `window` does.
- `stay(older, room)`: the positions in `older` that stay when the request is over its budget.

An engine answers for one request and cannot write: when to act, the images, the first and the
latest messages, the required copy and the lineage row are the same for every engine. An answer
with a message that is not in the conversation, a failure or an answer that takes longer than
`ENGINE_SECONDS` (or half of `memory.compression_preflight_timeout_seconds`, when that is less)
sends the request to the default engine and tells the owner. `select` and `stay` get copies of the
messages and run in a thread. Engines are part of Nerva's code; none is loaded from a folder or a
package.

## The life of a memory provider

`PROVIDERS` in `agents/core/memory/providers.py` lists every place search memory can be kept: `sqlite` (a file in the
profile, the default), `memory` (gone after a restart) and `qdrant` (a service). `GET /api/memory/providers` and the
**Remember for search** page show the list. Nothing found in a folder, a skill or an extension can add to it or replace
an entry. A new one is a class with the methods of `VectorStore` and a row in that table. A service of its own sets
`service=True`, and then these rules hold for it without code of its own:

| Step | What happens |
|---|---|
| Chosen | By the owner only. The check asks the service first, and names what is wrong |
| Agreed to | A service on another computer gets nothing until the owner has named its address: `nerva memory provider qdrant --allow HOST:PORT`, the tick on the page, or both lines in the hub's own environment. Another address needs another yes |
| Taken back | `nerva memory provider --revoke`, or **withdraw agreement** on the page. The running hub asks for the yes before each request, so no text and no question goes there any more, and new texts stay in the file on this computer. What is there already can still be deleted, exported and moved back. A yes given by `VECTOR_BACKEND` in the hub's own environment ends there, or with a move, and the command says so |
| Used | Every request is in the record of what leaves the hub (`search-memory` in **Network**). Each profile has a collection of its own |
| Off for a while | New texts are kept in a file on this computer and found there. The memory page says so. When the service answers, it gets them |
| Deleted from | A deletion the service could not do is written down. No search finds that text any more, and the service deletes it as soon as it answers. The hub says which one still holds it |
| Exported | The owner's export (`python -m agents.core.data_export`) has the texts of every place, and names one it could not read |
| Left | `nerva memory move sqlite` copies every text back, asks both places the same questions (not a service whose yes was taken back), switches, erases the collection and takes back the yes to its address. When the owner changes the setting instead, the texts stay there, and a forget still reaches them |

`tests/test_h432_recall_across_stores.py` and `tests/test_h600_withdraw_memory_consent.py` hold these steps, and the first that all stores give the same answers with the same
scores. No service that keeps memory for you on its own servers is included, by the decision in H431: what it is sent
could be neither checked nor proven deleted.

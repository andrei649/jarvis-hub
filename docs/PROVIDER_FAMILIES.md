# Who does what for Nerva

More than one program or service can keep your search memory, search the web, make a picture, speak or browse
for Nerva. Each of these kinds of work is a family. Its providers are listed in Nerva's own code, and the
work goes to the one that you chose from that list. When the chosen name does not exist, or is not set up,
Nerva says so and does not quietly take another. Three families have a stand-in. When a voice cannot speak, another
engine may read the reply; only a program that you named yourself and that is gone is replaced by nobody. When a
context engine does not exist or fails, `summary` does its work, and the reply says so. While a Qdrant service does
not answer, or you have not agreed to its address, new texts of search memory wait in a file on this computer, and
**Remember** says so.

**Connect → Integrations → Who does what** and `nerva backends` show, for each family, who does it now, who
else could, and what is missing. `nerva backends web` shows one family. Neither of them asks a provider
anything: "can be used" means that it is set up here, not that the other side answers.

## What Nerva has

| Family | Providers that come with Nerva | One of your own | You choose it with |
|---|---|---|---|
| `memory` | `sqlite`, `memory`, `qdrant` | a Qdrant service at any address you agree to | **Remember**, `nerva memory move` |
| `web` | `tavily`, `searxng`, `duckduckgo`, `exa`, `brave-free`, `parallel`, `nous-gateway` | [an address that answers JSON](MEDIA_BACKENDS.md) | **Connect → Integrations**, `NERVA_WEB_BACKEND` |
| `image` | `comfyui`, `openai`, `openai-codex`, `fal`, `openrouter`, `krea`, `xai`, `deepinfra` | [a program on this computer](MEDIA_BACKENDS.md) | its name, with each picture |
| `video` | `fal`, `xai`, `deepinfra` | [a program on this computer](MEDIA_BACKENDS.md) | **Connect → Integrations**, `NERVA_VIDEO_PROVIDER` |
| `tts` | `piper`, `kokoro`, `edge`, `xtts`, `openai`, `elevenlabs`, `fish`, `command` | a program you approve | **Settings → Voice** |
| `stt` | `whisper`, `server`, `command` | a program you approve | **Settings → Voice** |
| `browser` | `chromium` | your own browser: `nerva browser attach` | the name of the attached one, in the plan |
| `context` | `summary`, `recent`, `matching` | none | **Settings → Memory** |

`openai` under speech out is any server that speaks OpenAI's speech protocol, also one on this computer. The
context engines decide what becomes of the older messages of a long conversation.

Being in a list gives a provider no right. A picture or a video still waits for your yes, a browser plan too,
and a search still goes only to the hosts its entry names.

## What it leaves out

Hermes Agent ships about 35 such plugins. Nerva does not take these over:

| Left out | Why |
|---|---|
| Hosted and extra memory services: ByteRover, Hindsight, Holographic, Honcho, Mem0, OpenViking, RetainDB, Supermemory | “Keep Nerva's own memory stack and vault indexer. No mem0, Letta or Graphiti.” |
| Browsers in a cloud: Browserbase, Browser Use, Firecrawl | “Nerva's own governed operator.” They are services of others that would see each page and sign-in. |
| Sign-in plugins for the pages: password, shared secret, Nous Portal, OIDC | “No new messaging platform, SSO, business connector or house/camera work.” Nerva checks [your own keys](manual/access.md). |
| Managed cron: Chronos | “It runs locally, needs no account or paid service by default, and its licence allows it.” Chronos has the servers of Nous Research wake a hosted agent that sleeps. Nerva's own scheduler runs on your computer. |
| More search services: Firecrawl, Keenable, xAI | A search service joins only [when it finds a page that no other does](WEB_SEARCH.md#when-a-provider-is-added). Until then you can register an address of your own. |

The words in quotation marks are from the owner's [decision of 25 November 2026](decisions/2026-11-25-nerva-finish-line.md).

## Adding one

A program of your own for pictures, videos, searches and speech needs no change to Nerva: register it as one of
[your own media backends](MEDIA_BACKENDS.md). A provider that comes with Nerva takes a change in its code, with a
test. No folder, skill or extension can add one.

- **Search memory**: a `Provider` in `agents/core/memory/providers.py`. It says where the texts are, how the
  store is opened and why it could not be used.
- **Web search**: a `SearchProvider`, as in [Web search](WEB_SEARCH.md#adding-a-provider-first-party-plugins).
- **Browser**: a `BrowserProvider` in `agents/core/browser_providers.py`. It hands over a driver. The site list,
  the addresses and the approval stay with the runtime.
- **Long conversations**: a `ContextEngine` in `agents/core/context_engines.py`.

`tests/test_h357_provider_families.py` compares the first table with the code, and asks for work of each family
where you would, to see that the registered provider and nobody else does it.

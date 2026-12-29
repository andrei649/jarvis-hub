# Plugins: what each may do, and who decides

Three kinds of plugin exist. One list shows them all: **Build → Extensions → What plugins may do** in the desktop
app, or `nerva plugins list` in a terminal.

| kind | who made it | how it gets here | how it runs |
|---|---|---|---|
| comes with Nerva | this repository | with Nerva; a manifest in `agents/core/plugin_gate.py` (`BUILTIN_PLUGINS`) | inside the hub, through the one HTTP client that asks its manifest at each request |
| extension | anybody | you accept a card, agree and activate ([EXTENSIONS.md](EXTENSIONS.md)) | in a sealed container without a network |
| UI plugin | anybody | you read its files and accept a card ([guide](developer/ui-plugins.md)) | in a sealed frame on its own page |

```console
nerva plugins list                # all of them; add an ID for one, --json for a program
nerva plugins off news            # stays off after a restart and after an update
nerva plugins on news
nerva plugins review news         # what an update added; asks before it allows it
nerva plugins review --all
```

These commands and the list are for the owner.

## What a row says

Whether the plugin is on; which network it may use (none, your own network, named addresses, any address on the
internet) and the addresses; where your data goes; which agents may use it, those you granted it to included; and what
else it may do. An address stands for the names under it as well: `fal.media` includes `v3.fal.media`. An address you
typed into the settings yourself is marked *from your settings*. A plugin that asks only such addresses says so, and names
each once the hub has used it.

The list says what the hub enforces for the plugins that come with Nerva: a request to an address that is not named is
refused, and so is each request of a plugin that is switched off, from that moment on. The exceptions are the video
services: they are shipped switched off, and one is on while you have chosen it for videos. `JARVIS_STRICT_EGRESS=0`
turns the refusal of an address into a warning; one that is switched off is still refused.

Not every connection is a plugin. **Telegram Bot** in this list is what an agent sends a message with; the chat over
Telegram goes on when it is off, and is switched under **Connect → Channels**. In the same way **Cloud LLM Fallback** is not
the provider your chats use. Model providers and MCP servers have pages of their own.

A kind that cannot be read now is named with the reason. Extensions are not in the list while
`acquisition.enabled` is off, and none runs then.

## When an update asks for more

The first start of a hub writes down what each plugin that comes with Nerva asks for
(`plugins/permissions.json` in the data folder). Each later start compares.

- **A new address, network, agent, use of the model or of the answers** waits for you. The plugin goes on with what it had.
- **A new plugin, or one whose data goes further than before,** waits as a whole. There is no smaller part of it that
  could go on.
- **Less than before** is no question. If a later version asks again for what you had already, that is no question either.

What waits is on the list, in `/status` and in the hub's log, and the refusal of a request names the command. Your yes
counts for exactly what was shown: when something else is asked for by then, you are asked again. It is written to the audit log first.
To say no, leave it or switch the plugin off. When the record cannot be read, everything waits.

An extension works the same way through your agreement ([Consent](EXTENSIONS.md#consent-agree-to-a-surface-not-to-a-name)),
and a UI plugin through the card of its new version. A plugin that is off stays off through all of it.

## Remove one

- An extension: `nerva extensions remove ID`, or **remove** in the card under the list.
- A UI plugin: **remove** on **Build → UI plugins**.
- One that comes with Nerva is a part of the program and has no files of its own to remove. Switched off, it is refused the
  network at once and is not loaded at the next start. When a version of Nerva leaves a plugin out, your switch for it stays
  without effect, and the list names it.

## How plugins are found and switched on

- Nerva loads no plugin because a file lies in a folder. A plugin that comes with Nerva is a manifest in the code, and
  the hub builds the ones in `agents/core/plugin_manager.py`. An extension or a UI plugin is there after a card you accepted.
- A plugin that needs an account or a key does nothing until you gave it one. Those that send a picture order to
  a paid service are shipped switched off, except OpenAI's, which also needs a key and asks for each picture.
- `loadset.plugins_only` turns it round: only the plugins you name are on. See `nerva config list loadset`.

## When a plugin is allowed to come with Nerva

Everything else is better as an extension: it can come and go without a new version of Nerva. A plugin is added to
the repository only when all of this is so:

1. An extension cannot do it, because it needs the network, a key or a part of the hub, and an MCP server or an owner hook
   does not serve as well.
2. Its manifest names each address, the narrowest network, where the data goes, and only the agents that use it. `full`
   needs a reason beside it in the code.
3. It uses `PluginHTTPClient` under its own name, so that the list above is what is enforced.
4. Without its key or account it says so and does nothing. It never shows made-up data as real.
5. What it changes outside this computer goes through an approval card.
6. It has tests that run without a network, and it brings no new dependency for those who do not use it.
7. If it can cost money, or sends your files to somebody, it is shipped switched off.

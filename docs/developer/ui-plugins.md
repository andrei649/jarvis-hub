# Write a UI plugin

A UI plugin is a page of yours inside Nerva: a few scripts, styles and pictures that somebody else can
review and install. It is shown under **Build → UI plugins**, in a frame that is sealed from everything
around it. For a tool or a command that the assistant can use, write an [extension](../EXTENSIONS.md) instead.

## Start from the example

`docs/developer/ui-plugin-example/` counts the words of a text. Copy it into a folder of its own below
`ui_plugins/folders/` in Nerva's data folder (the page shows the exact place), then:

1. open **Build → UI plugins → From a folder on the hub's computer**, choose it and press **read this folder**;
2. read what the page shows, and press **ask to install**;
3. approve the card on **Decisions**. The hub installs the plugin within about a minute;
4. press **open**.

After a change, read the folder again: the page shows the changed lines, and the new version needs a card
of its own. To publish, push the same files to a GitHub repository. Somebody installs them with
`owner/repository`, and can name a commit, a branch or a tag, and a folder inside the repository.

## The manifest

`nerva-ui.json` lists everything. A file that it does not name is not read.

| key | what it holds |
|---|---|
| `manifest_version` | `1` |
| `id` | 2 to 40 small letters, digits and hyphens. A new version keeps it |
| `name`, `version`, `description` | what the owner sees; the version looks like `1.2.3` |
| `scripts` | the `.js` files, in the order they run (classic scripts, at most 16) |
| `styles`, `assets` | `.css` files; pictures (`.png`, `.jpg`, `.webp`, `.gif`, `.svg`) |
| `areas` | `["panel"]`: the UI plugins page is the one place where a plugin is shown |
| `reads` | which facts it needs, of the list below |
| `actions` | `["navigate"]` when it wants to open pages of Nerva |

A plugin holds at most 64 files and 2 MiB, and one file at most 512 KiB. There is no HTML file: Nerva
writes the page and loads your scripts into it. Scripts and styles have to be UTF-8 text. Do not pack them
into one long line: the owner is told that such a file is hard to review.

## What a script can use

Nerva's script runs first and gives you `nerva`:

- `nerva.root`: the element to draw in. `nerva.element(tag, properties, ...children)` makes elements;
  `text` sets the text and `onclick` a listener. Setting HTML from text (`innerHTML`) is refused.
- `nerva.read(name)`: a promise of one fact. It is rejected when the owner took it away, so handle that.
- `nerva.follow('theme' | 'language', fn)`: calls `fn` now and after each change.
- `nerva.navigate(page)`: asks the owner to open a page of Nerva by its id, as in `/v2/console/<id>`. The
  promise gives `true` or `false`: what they chose.

| `reads` | the value |
|---|---|
| `theme` | `{scheme, colors}`. The colours are also CSS variables: `--nerva-background`, `--nerva-panel`, `--nerva-text`, `--nerva-muted`, `--nerva-line`, `--nerva-accent` |
| `language` | `"en"` or `"ro"` |
| `hub.status` | `{ready, agents}`: whether the hub is ready, and how many agents it has |
| `chats.today` | `{count}`: how many chats were used in the last 24 hours |

There is no call for a chat, a memory, a file, a setting, a decision, a tool or a route of the hub, and
none to the network. More than 120 messages in ten seconds stop the plugin.

## What the frame does

The frame has an origin of its own that belongs to nobody. In it:

- cookies and storage do not exist, and the documents around it cannot be read;
- `fetch`, WebSocket, forms, pop-ups, downloads, dialogs, workers, `eval` and frames of your own are refused;
- scripts, styles and pictures come from the plugin's own reviewed files only;
- leaving the page, also by a link, stops the plugin;
- the frame gets no click and no key until the owner turns to it, by a click in the box or the button above it,
  and none after they turn to something else on the page. A plugin that takes the focus by itself then is stopped,
  so call `focus()` only in answer to a click or a key.

`frontend/e2e/ui-plugin-isolation.spec.ts` tries more than forty ways out of the frame in a real browser, with the
requests of the hub and two sockets outside it recorded. Add a way there when you find one.

Some limits are the browser's own. A plugin can draw anything in its box, so the bar above it, which Nerva
draws, says whose box it is. And a browser may look up or greet an address before it checks whether the
page may use it; what a plugin can read is therefore limited to facts that do no harm outside. WebRTC is
taken away by Nerva's first script; an older browser without Trusted Types does not refuse frames built from
text, in which it could come back. The trial runs in Chromium.

A script that never ends can make the whole window hang, so that Nerva cannot close it either. Close the window: a
plugin never opens by itself. After a click in its box a plugin can also put a text on the clipboard, as any page can.

## What the hub does

- `agents/core/ui_plugins/sources.py` reads the repository at one commit. A branch or tag is looked up once.
- The digest of the manifest and all files is what the review, the card, the store and the frame name. The
  install fetches nothing again, and a byte changed on the disk since then stops the plugin.
- The card `ui_plugins.install` is one that only a person can approve. The assistant has no tool for it.
- Turning a plugin or one permission off, and removing it, work at once and need no card. The emergency
  stop and safe mode close every open plugin.

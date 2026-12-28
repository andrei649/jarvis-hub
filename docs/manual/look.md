---
summary: Choose the colours, the letters, the language, the movement and the keys that suit you.
pages: /v2/console/appearance, /v2/console/pets
commands: nerva skin list, nerva skin use, nerva skin render, nerva skin reset, nerva pets show, nerva pets on, nerva pets off
settings: pets.enabled, pets.overlay_enabled, pets.scale, pets.roam
variables: NERVA_SKIN
tests: frontend/src/test/appearance-panel.test.tsx, frontend/src/test/appearance-reset.test.tsx, frontend/src/test/theme-contrast.test.ts, frontend/src/test/first-look.test.ts, tests/test_h134_owner_theme.py, tests/test_h212_owner_themes.py, frontend/src/test/shortcuts.test.tsx, frontend/src/test/shortcuts-ledger.test.ts, tests/test_appearance_preferences.py, tests/test_h617_appearance_reset.py, tests/test_h663_tips.py, frontend/src/test/tips.test.tsx, tests/test_lot4_hermes_equivalents.py, tests/test_h214_h238_h590_pets.py
---
# Look, language and keys

**Settings → Personalisation** changes how the pages look and which language they speak. A small figure can sit in the corner of every page if you like company.

## What it does

- **Nine themes.** Ledger, Presence, Briefing, Workbench, Threshold, Console and Atlas each have a dark and a light form. Obsidian and Graphite are dark only. Each card shows a small preview before you choose.
- **A theme of your own.** **Make a theme** starts from one of the seven themes with a light form and lets you change its colours, typefaces and corners, with a preview. Nerva refuses one that would be hard to read and says which colours to change. The colours of a signature, of the stop and of the states stay as they are, so a request for approval always looks like one. You can save a theme to a file and open it in another Nerva.
- **Themes made for VS Code.** Under **Themes from elsewhere**, search the VS Code Marketplace or open a theme file (`.json` or `.vsix`). Nerva shows what the theme looks like here, its licence and which colours it adjusted so that everything stays readable. **Install** keeps it, **Use it** puts it on the page, and **Remove** takes it away. If it was on the page, the page goes back to the one of the nine themes that you chose last. A theme of your own stays there to choose again. A signature, the stop and the states keep their colours here too.
- **Colour scheme**: **Dark**, **Light**, or **Same as system**, which changes together with your computer.
- **English and Romanian.** Press **EN** or **RO** at the top of any page, or choose under **Language**. The model is asked to answer in the language you write in, whatever the pages speak.
- **Layout.** On a large screen, **Wide** uses the whole width and **Centred** keeps the page in a column in the middle.
- **Density, motion and typeface.** **Compact** fits more on the screen, and **Comfortable** gives each line more room. **Calm** keeps movement to a minimum. The typeface can be the one of the theme or one of your system.
- **Tips.** Now and then a short note stands beside a part of Nerva that is easy to miss, such as the search or the backup. It comes after twenty quiet seconds, in one browser at most once every six hours, and not while an answer is being made, a question or a dialog is open, you have a draft, or you talk. It does not move your cursor. **Escape** or the cross closes it, and in that browser it does not come back. **Stop showing tips**, or **Tips** → **Off** on this page, ends them on all your browsers. An agent that wants to point at something then gets a refusal, so it cannot say that it showed you.
- **Back to the start.** **Reset the look** at the end of the page names what it changes and, after your yes, puts every choice of look back to what Nerva ships, on all your browsers. The language and the choice about tips stay, and so do your own theme and the installed ones. You can also press Ctrl+K and type `reset the look`. What an administrator set for everybody stays as it is, and the page says so.
- **Readable text.** The colours of the seven themes with a light form are tested for a contrast of at least 4.5 to 1 between text and ground.
- **Keys for the places you visit most.** You can change each key, and Nerva names the clash when two actions share one.
- **A companion.** A small pixel figure that shows whether Nerva is idle, thinking, at work or done. There are six, such as an owl and a fox, and you can make more from a few words.
- **Skins for the terminal.** Nine sets of colours and a prompt sign, for the plain chat that starts with `python agents/run.py`.

## Example

Press Ctrl+K (⌘K on a Mac), type `briefing` and choose **Look · Briefing**. The page changes at once. **Settings → Personalisation** says "Saved and synced to your hub.", so another browser that opens this Nerva looks the same, from the first moment of the page.

Then press Ctrl+/ for the list of keys. These are the ones you start with:

| Key | What it does |
| --- | --- |
| 1 to 9 | the nine areas, from Home to Settings |
| 0 | the conversation |
| / | the message box |
| Backtick (left of 1) | find a panel |
| A | Glance: the day on one quiet screen |
| M | Cinema mode: Nerva at work, on the full screen |
| Ctrl+K | find a page or run a command |
| Ctrl+Shift+M | hold it and [talk](voice.md) |
| Ctrl+` | go to the [terminal](files-and-code.md) and back |
| Ctrl+Shift+X | ask about the [screen](pictures.md) |

Click a key in the list and press the new one. The arrow beside it brings the old key back, and **Reset all** brings back all of them.

To see the companion, press Ctrl+K, type `companions`, open **Companions** and press **overlay off**. The button names the present state, so it then says **overlay on ✓**, and the figure appears at the bottom right.

## Limits

- You can keep one theme of your own, with more in files, and 32 installed ones. A theme holds colours, typefaces and corners only: no pictures, no fonts from a file and no CSS. It changes these pages, not Nerva Workspace, Galaxy or the terminal.
- What you type to find a theme goes to Microsoft, when you press **Find**. Nothing is sent when you open a file. The terms of the Marketplace and the licence of the theme apply.
- A theme made for VS Code is light or dark, not both, and stays so whatever **Colour scheme** says. Nerva takes its surfaces, words and lines, not its icons, typefaces or the colours of code. Older themes in `.tmTheme` files cannot be read.
- Only the owner of the hub installs and removes themes. Everybody who can open the pages can choose among them.
- Home shows the agents and the record beside the rest only from 2200 pixels up, and not in the **Centred** layout.
- There is no setting for the size of the text. In a browser, use the zoom of the browser. **Presence** has the largest letters on buttons and in menus.
- There is no separate theme for high contrast. The two dark-only themes are not held to the contrast test above.
- Which tips you closed is kept in the browser. Another browser, or this one after you cleared its data, shows them again.
- Keys are kept in the browser where you changed them; the look and the language follow you. The single-letter keys rest while you type.
- No key approves, rejects or signs anything. That is always a click on the card.
- The Romanian is not complete. Page names, the top of each page, and most of Home and the chat are translated. Most of the detail pages under the nine areas, the list of keys and the terminal are in English only.
- A skin changes nothing on the pages and nothing in `nerva chat`. It colours the opening banner and sets the sign you type after in the plain chat. `nerva skin render amber-terminal` shows one before you choose it with `nerva skin use amber-terminal`.
- The companion on top of the pages is off as shipped. One that you make is drawn from numbers made out of your words, not by a picture model, so do not expect it to look like what you described.

## More

- [Using the pages](../USER_GUIDE.md)
- [Every setting](../CONFIGURATION.md)
- [Read the screen and pictures](pictures.md)

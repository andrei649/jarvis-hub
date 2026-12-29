---
summary: Search your folder of Markdown notes, bring a passage into a chat, add a note, and see how the notes link, without any of them being changed.
pages: /v2/console/vault, /v2/chat, /v2/cockpit
commands: nerva config env-path
variables: NERVA_OS_VAULT_PATH, NERVA_OS_VAULT_INBOX, NERVA_OS_VAULT_INCLUDE, NERVA_OS_VAULT_EXCLUDE, NERVA_OS_REPOSITORY_DOCS, NERVA_OS_ALLOW_HARDLINKS
tests: tests/test_jarvis_os_router.py, tests/test_jarvis_os_chat_note.py, tests/test_jarvis_os_scoped_inbox.py, tests/test_jarvis_os_vault_privacy.py, tests/test_jarvis_os_vault_fs.py, tests/test_jarvis_os_vault_search.py, tests/test_jarvis_os_local_view.py, tests/test_second_brain_memory.py
---
# Your notes in Obsidian

If you keep notes as Markdown files, for example with Obsidian, Nerva can use that folder in its answers. It reads the notes and never changes one.

## What it does

- **Reads one folder** and the folders in it. New and changed notes are found within a few seconds, while Nerva runs.
- **Searches the notes** by the words in their names and text, under **Memory → Vault → Search vault**. **Inspect note** shows the note with its tags and links.
- **Brings a passage into a chat.** **Attach → Vault notes** lists up to four notes that fit your message. You tick the ones to send, or mark the exact passage. The names of the notes stay under your message, so you see what you sent along.
- **Adds a note.** **More → Save to Obsidian** under a reply saves the reply, after you have read and edited it. **Capture to inbox** on the Vault page takes a quick note. Each one is a new file in one folder of your vault.
- **Looks into your notes by itself** only for Frigga, Ultron and Howard, the agents that never use a cloud model, and only when you write to them in the app. All others get what you attach.
- **Draws a map of the notes** and their links at `/os/`, or with **Open Galaxy** on the Home page. Select a note to read it there, or press **Open in Obsidian**. A chat on that page takes matching notes along when you tick **Include matching notes with my next AI message**.
- **Draws a private map** of every note, also those that the agents may not see, when you choose **Obsidian · Connect local Galaxy** on that page. It shows names and links to you and to no agent.

## Example

Ask where your `.env` file is and write the folder into it. The second line names the folder for new notes, which has to exist:

```bash
nerva config env-path
```

```
NERVA_OS_VAULT_PATH="/path/to/My Vault"
NERVA_OS_VAULT_INBOX="Inbox"
```

Start Nerva again. **Memory → Vault** now shows the folder and how many notes it found. Then, in a chat:

1. Type "When do I sow the tomatoes?" and choose **Attach → Vault notes**. Nerva lists `Garden/Tomatoes.md` with the passage that fits. Names that start with `Nerva/` are guides of the program, not your notes.
2. Tick the note and press **Send**. The model gets your question together with that passage.
3. Under the answer choose **More → Save to Obsidian**, give the note a title and press **Save note**. It is now in `Inbox`.

## Limits

- As shipped no folder is connected, and no page of the app changes it. It is set in the `.env` file and read when Nerva starts.
- Nerva never edits, renames, moves or deletes a file of your vault. When a title is taken, a quick note gets a number, and a reply asks you for another title. Beside a saved reply it leaves a small hidden file, so that a save that is sent twice makes one note.
- A passage has at most 1,500 characters. It goes to the model that answers, so a cloud model sees what you attached.
- Search, chat and the map for the agents leave out notes marked `privacy:` with anything but `public`, files that end in `.local.md`, and folders you exclude.
- They also leave out a note when Nerva cannot read the header between the `---` lines with certainty. That is the case for a text that starts with `|`, and for a value with a colon and a space in it, such as `Dinner: the plan`, without quotes. **Which notes are included?** at `/os/` counts what was left out, says why, and names the notes that could not be read.
- The search also finds the guides of Nerva itself. `NERVA_OS_REPOSITORY_DOCS=0` leaves them out.
- The map for the agents has areas with fixed names, such as `00 Acasa`. Notes from folders with other names gather under **Vault**. The private map uses your own folders.
- Without `NERVA_OS_VAULT_INBOX` new notes go to `08 Inbox`, which Nerva makes on the first save.

## More

- [Memory](memory.md): facts that Nerva keeps itself
- [The Workshop](workshop.md)
- [What Nerva remembers](../memory-write-review.md): with write approval on, a new note waits for you too

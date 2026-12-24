# Choose what Nerva remembers

Open **Memory → Long-Term Memory** on the desktop as the owner. Turn on **write approval** and confirm. You can also use `/memory approval on` in an owner conversation or `nerva memory approval on` in a terminal. The switch starts off. If you already enabled it for background learning, it now covers every writer in the table below.

## Keep a preference across restarts

Open **Memory Write → Keep an editable fact** or **Memory → Saved facts**. Choose **User profile** for a preference or **Agent notes** for a working convention. **Save fact** writes directly to disk. The review queue below applies to other writers. To keep a link to a chat message, save from that message instead.

On a fresh profile, check **Settings → Cognition master switch** and **Living memory**. Review the other Cognition options before enabling the master switch. Also check the owner switch in **Long-Term Memory**. Safe mode suspends automatic memory. Return to the form and choose **Check again** if needed. No switch changes when you open the form.

Use a harmless example. Agents share the profile. A new local owner chat can include these facts within the store and prompt limits. Use `/new` after a change. Restarting alone can reopen the previous conversation.

**Cloud chat can omit saved facts.** In a separate desktop API trial, a simulated Gemini destination received the new question without the saved title. To share a specific passage, find the original message in chat history, select the excerpt and review the cloud permission before sending. With permission off, the hub refused the request before contacting the responder. With permission on, the responder received the chosen title without the rest of the original sentence. This shares the excerpt for that turn. It does not synchronize the profile. Check attachments and history separately. The responder ran locally with synthetic data.

| Action | Check in a fresh conversation |
| --- | --- |
| Save a sample notebook title from a chat and restart | Find its source in Saved facts. Check that the selected local model receives the title. |
| Correct the title, restart and use `/new` | Only the revised title belongs in the profile block. Editing detaches the original source link because the message no longer supports the edited text. |
| Forget the fact, restart and use `/new` | The profile block no longer supplies either title. The original conversation still exists. Other copies, including undo history, indexes and backups, can remain. |

The H605 trial used four separate hub processes and a local test responder. It inspected the actual messages reaching the model, including a guest turn that omitted the owner fact. A user token could neither save the fact nor request its source references. This checks prompt inclusion and those two operations only. Ordinary memory reads have their own permissions. Treat hub access as trusted. Output quality, live external providers and native mobile remain unverified.

## Search memory

**Memory Write → Remember for search** shows the configured embedding service and store. The embedding service can receive the text. The default store is a file in this profile, so what you save is still there after a restart. It works without an embedding model too: a text is then found by its words, and gets its vector when the model answers. Turning on write approval does not change how long a text is kept.

## Choose where search memory is kept

`nerva memory provider` shows the store in use now, the one the next start uses and where that choice comes from. Name a store to change it, then restart the hub:

| Command | What search memory uses |
| --- | --- |
| `nerva memory provider sqlite` | A file in this profile, the default. Each similarity search scans the whole index, which suits a modest personal index |
| `nerva memory provider memory` | A temporary store, cleared when the hub stops |
| `nerva memory provider qdrant` | Your own Qdrant service at `QDRANT_URL`. The indexed text is sent to it. On another computer it also needs `--allow HOST:PORT`, your yes to that address |
| `nerva memory provider off` | Nothing. No text is embedded, stored or found |
| `nerva memory provider environment` | What `VECTOR_BACKEND` says (default `sqlite`) |

To take what is stored along, use `nerva memory move sqlite` or `nerva memory move qdrant` instead, or **move to** on the **Remember for search** page. The running hub copies every text, asks both places up to 25 of the same questions, switches and erases the old copy. No restart is needed. If the copy is not whole or the answers differ, nothing changes.

The command checks the store before it saves the choice: that the embedding model is the one `EMBED_BACKEND` names, or that Qdrant answers and its collection holds vectors of the same size. When the check fails nothing is saved and the reason is shown. `--force` saves the choice anyway. The same choice is in the desktop memory settings (`memory.vector_backend`), without the check. `nerva memory provider` neither moves nor erases records. Both kept stores compare texts by meaning with a local LM Studio or Ollama embedding model (`EMBED_BACKEND`, `EMBED_MODEL` and `VECTOR_DIMENSION`, default 768).

**While Qdrant is off** new texts are kept in a file on this computer (`vector_memory/waiting_for_qdrant.db`) and found there. The memory page says how many wait. When Qdrant answers, it gets them. A text you delete while it is off is out of every search at once, and Qdrant deletes it when it answers. Each named profile has its own collection, `jarvis_memory_<profile>`. Before 2026-12-24 all profiles shared `jarvis_memory`: if the texts there are this profile's, set `QDRANT_COLLECTION=jarvis_memory` in its `.env`.

SQLite keeps indexed text, metadata and vectors as plaintext in this profile under `vector_memory/vectors.db`. Protect the profile and its backups. Vectors of two models cannot be compared. After you change the model or its address every text stays, is found by its words, and gets a new vector when a model on this computer answers. If the model is on another computer, the texts saved earlier are not sent to it on their own. If you replace model weights under the same name and endpoint, Nerva cannot detect the change. Use a distinct model name.

Check automatic turn indexing (`MEMORY_EMBED_TURNS` and product posture) separately from including recalled text in prompts (`memory.recall_enabled`). Saving one reviewed fact for search does not turn either on.

While write approval is on, turns are not indexed. Their text is neither sent to the embedding service nor stored for recall, and `nerva memory status` says how many were held back. They stay in the chat history, and switching approval off does not index them afterwards.

A turn from outside is left out of the index with approval off too, since nobody approved it. That covers channel conversations (your own Telegram chat included), guests, turns with an image, and replies written after reading a web page, a file or a flagged search result. It also covers every later reply in a conversation that is not [clean](#clean-conversations), because such a reply can repeat what was read earlier. Your own messages there are still indexed, except one sent with an attached file and any in an imported conversation or one that holds an image. `nerva memory status` counts what was left out. They stay in the chat history. The answers of slash commands are never indexed, in any conversation. Turns indexed by an earlier version stay in the index. Those from outside are marked as untrusted.

With automatic turn indexing on, each turn is indexed in the background after it is saved. When you stop the hub, the turns still waiting get at most 5 seconds to reach the search store. If the embedding service is slow or stuck, the rest are dropped and the hub log says how many, for example `shutdown: 2 of 3 queued turn embedding(s) did not land within 5.0s`. A turn that finishes while the hub is stopping is not indexed, and the log says `turn embedding refused`. These turns stay in the chat history. Only search recall misses them. One record that was already being written can still land.

In **Memory → Consolidate**, a blank preview of a kept store (SQLite or Qdrant) shows the records written or corrected last without asking the embedding model. Each row says where the record came from and when it was saved and corrected. Similarity search uses the configured embedding service. Use neutral search terms because the query also appears in the request URL and may appear in logs. The preview is bounded, so it is not a full inventory. Review a record before editing or deleting it. The store checks the displayed revision and applies the change to that indexed record, which keeps its source. A stale result calls for a fresh preview. A change counts only after the store was read back: when Qdrant refuses one, the panel says so and the record stays as it was. Qdrant cannot compare and write in one step, so another program that writes to the same collection at that moment can still win. These edits do not rewrite the original chat, document or other memory stores. Users can view the preview. Only an administrator can apply changes, and safe mode blocks them. This workflow is available on desktop only. A session delete also removes that session's SQLite vectors even while SQLite is not the active backend. Copies in backups or other stores may remain.

## Try it with disposable facts

1. Open **Memory Write**. Enter a sample fact and its source. Submit it. Follow the link on the pending receipt to **Long-Term Memory**.
2. Check the source, text, metadata, embedding provider and destination. Reject the first request. The hub does not embed a pending or rejected fact through this request.
3. Submit a different fact. Approve it. Reload **Long-Term Memory** and check **Recent direct memory decisions**. A successful vector receipt means the hub read the fact back by ID. The default vector store lives in memory and clears when the hub stops. A receipt records what happened at the time.
4. Ask a model with the memory tool to update a preference. Review the old and new facts in order. A removal shows the full old fact. One decision covers the entire batch. Reject unexpected changes. After approval, open a fresh conversation to check the result. An existing chat can keep its earlier prompt.
5. For a curated model change, use the matching undo reference while the affected stores still match. Vector writes have no corresponding ring undo. [Removing tracked records](memory-removal.md) is a separate operation.

## What the switch covers

| Request | What happens with approval on |
| --- | --- |
| Model memory tool | Owner turns can propose additions, replacements and removals. Reads still work. In your own turn that read something from outside (a web page, a message, a flagged search result), and in every turn of a conversation that is not [clean](#clean-conversations), the change waits for you with the switch off too, marked as untrusted. Turns of guests and channels still cannot use the tool. Approval rechecks the affected facts, source receipts and limits before the audited write. |
| Memory Write and HTTP remember | The private proposal holds the fact and its metadata. Approval checks the destination again. An embedding service or external vector store may receive the fact at that point. A changed destination requires a fresh request. |
| MCP remember | The caller must pass the existing checks at submission. The owner authorizes the later write. Nerva checks that the adapter is still enabled and that current policy permits it. The proposal keeps no caller credential for replay. |
| Background review, `/refine` and the nightly reflection | Facts, lessons, corrections, names and relations wait as one proposal per run, or several when a run finds more than 60 changes. What an untrusted conversation taught waits with the switch off too. |
| Names and relations in a chat turn | They collect in one open proposal instead of one per turn. It gets its approval card when it holds 60 changes or is 12 hours old. You can decide it earlier. A new find gives the proposal a new ID, so an ID always names the changes you read. A decision on the older ID changes nothing and names the new one. What a message from outside mentions waits with the switch off too, and so does every message in a conversation that is not [clean](#clean-conversations). |
| Facts the hub adds at start | A private install writes a fixed list of facts about you, your family, your employer and places into the knowledge graph (`agents/core/memory/seed_graph.py`). With approval on at start they are not written. The hub asks about them once, in one proposal, and not again at later starts whether you approve or reject it, as long as that decision is kept. It leaves out a fact that already waits in another proposal or that you rejected in one. It also leaves out what you deleted on the memory map, and an entity you edited there is put back as you left it without asking again. A proposal nobody decided closes after 14 days, and the next start asks again. The default graph is emptied when the hub stops, and facts you approved are then not added again. With approval off they are written at every start while the graph has no entry for you. `NERVA_PUBLIC_PROFILE=1` leaves them out completely. |
| Captured text (clipboard, pages, files, meeting transcripts) | What it says about people and places waits for you, whatever the switch says. Nobody can tell that captured text is your own word. |
| Knowledge graph edits and `/api/kg/*` | Saving or deleting a name, a relation or a dated fact, and adding text, all wait. Approval runs the same policy checks again and refuses the change as **stale** if the entry, or a fact it would replace, changed meanwhile. A fact you approve counts as confirmed by you. In text you approve, a statement that contradicts a fact you confirmed is not filed. It waits in [What Nerva holds true](memory-facts.md), and the receipt says only part was applied. |
| Consolidate | The whole plan waits as one proposal showing each old and new text. A dry run changes nothing and does not wait. |
| Folder and Drive indexing | The proposal names the folder, its files and the number of passages. Approval reads the folder again and stores it only if nothing in it changed. A long run shows **indexing** until it ends. Drive files you rejected are not asked about again at the next start until they change. |
| New message exports | The hub looks for new WhatsApp and Messenger exports every minute. The proposal says how many files and messages it found. Approval imports them only if they are still the same. If the files change first, a new proposal replaces the old one. A set you rejected is left alone, also with the switch off, until the files change. |
| Notes saved into the vault | A quick capture, a chat reply saved to Obsidian and a saved 3D project wait with their full text, up to 512 KiB for one note. Everything the vault accepts fits, except text made mostly of control characters. A larger one is refused and nothing is saved. If another vault or inbox was configured meanwhile, the note is not written. |
| Situation awareness | A kind of observation the hub has not kept before waits once. After you approve it, later sightings of the same kind and place only raise its count. A repeat is not asked about while the first one waits or after you rejected it. Withdrawing the consent makes a waiting one stale. |
| Facts from another assistant (`nerva import apply`) | Each imported line waits by itself with the file it came from, whatever the switch says. See [Facts you imported](#facts-you-imported). |
| Automatic turn indexing for recall | Suspended while the switch is on. Turns from outside are left out with it off too (see above). |

While a rejection is kept (the last 200 decisions are), the writers that run on their own do not ask about the same change again: the background review, the nightly reflection, names in chat, captured text, situations, message exports, Drive files and the facts added at start. The change has to read the same. A lesson counts as the same on another day, a reworded one does not. `/refine`, the memory tool and anything you start yourself ask again. A rejection is not a ban: with approval off, a clean conversation can teach the same thing directly.

With the switch **off**, everything marked above as waiting regardless still waits. Everything else writes at once. That includes the memory tool, names and indexing in clean conversations, folder and Drive indexing, message exports you place in the import folder (they contain what other people wrote), and MCP remember from a client that holds your access. Turn the switch on to be asked about them.

A few stores are outside this switch. Edits you make yourself in the saved-fact editor, your verdicts in [What Nerva holds true](memory-facts.md), a memory reset, a forget, bringing back a chat you deleted (with its recall records) and the undo buttons are already your decision and happen at once. Conversation history records what was said. A turn log keeps the hash and size of each turn, never its text. A performance log per agent (`learning/`) keeps the start of a question and its reply. It leaves them out in turns and conversations that are not clean, where only the error text of a failed call is kept. Text captured by a surface you switched on (clipboard, pages, files) stays in the captures list, which no prompt reads. Vault sync copies the notes already in your vault into a search index. `nerva import transfer-hermes` imports old conversations as history after you confirm the exact file. Skill changes have a separate approval. Native mobile is unchanged.

At most 50 proposals wait at once. Of those, at most 40 can come from untrusted conversations, messages or captures, and at most 10 from the memory tool in turns or conversations that are not clean. The remaining places are for your own requests. Past a limit, a new change is refused or not kept, and the list says how many. Nothing is written instead.

## Facts you imported

`nerva import apply` reads the memory files (`MEMORY.md`) of Hermes, OpenClaw, Claude Code or Codex and puts each line in a queue file in the profile's data folder (`imports/imports.db`). Nothing is in memory yet. The hub lists the lines in **Long-Term Memory** and with `/memory pending`, also when it was already running during the import. In a terminal use `nerva memory pending`. Each one shows its full text, the assistant and the file. On Telegram you see only its ID.

- **Approve** saves the line to **Agent notes**, and new conversations have it (use `/new`). **Reject** saves nothing. Both are final: after a restart or a second import you are not asked about that line again. To keep a line you rejected after all, write it yourself under **Keep an editable fact**.
- At most 20 imported lines are listed at once. The next ones come as you decide those, and the list says how many are left. `/memory approve all` leaves imported lines out, because the next ones are lines you have not read. `/memory reject all` rejects every line in the list at that moment, also ones that came in since you last read it.
- Agent notes hold 20 entries and 2,200 characters. When they are full, or curated memory is off, an approved line is not saved: the answer says why, and the line waits again under a new ID. Make room or turn memory on, then approve it again.
- A line of more than 300 characters is saved as several entries, all or none. An import reads at most 200 facts from a file, each up to 2,000 characters. It says how many lines it left out.
- The same line found in two files of one import is one question that names both files. The same line imported later from another assistant is a new question, also when you rejected it before.
- A line nobody decides for 14 days is listed again under a new ID. A line that reads like an instruction to the model is refused at the import and never listed.
- If you list the lines with `/memory pending` in a chat, that chat keeps their text, also of those you reject, and a search of past conversations finds it there. Decide them in **Long-Term Memory** or in a terminal to avoid that.

## Clean conversations

A conversation is clean when Nerva watched it from the first message and nothing untrusted entered it. Untrusted input includes channel messages, guests, web pages, attached files and flagged search results. The model reads the whole conversation each time it answers, so one page or one guest message counts for every turn after it. These are not clean: a Telegram chat, a chat a guest joined, one that started before Nerva could watch it, one in which Nerva searched such an old chat, and the copy that `/undo` makes or that continues a saved conversation under a new ID. A restart changes nothing. To save directly again with the switch off, start a new conversation.

A command's answer can bring such text in as well. There are three cases:

| The command answers with | What changes for the conversation |
| --- | --- |
| Someone else's words: `/memory pending` with held writes, `/delegations` with a sub-agent's task or result, the findings of `/review --wait`, the changes in `/diff`, one board card (`/kanban show`, `context`, `runs`, `log`, `tail`, `watch` or `--json`), a chat title in `/sessions` that another person wrote or that was imported, the output of an extension, a skill command (such as `weather now`) or your own quick command | It counts as holding untrusted text, as after a web page. Besides the waiting described below, you can no longer save a fact with a link to a message there or share an excerpt from it. When Nerva recalls or searches it in another conversation, the actions of that turn wait for you, and that conversation is not clean from then on. |
| Something nobody checked for such words: every other command, for example `/jobs`, `/sessions`, `/insights`, `/goal`, `/kanban list` or `/project`, also when it only says that something is switched off or empty, and an answer about a project from your vault notes | It is no longer clean, so what Nerva would save on its own waits. Your own messages there stay yours: you can still link to them and share them, and other conversations that find them keep their actions. A conversation in which Nerva searched or recalled it is not clean either. |
| Only Nerva's own words about itself, its settings or the conversation you are in: `/help`, `/status`, `/recap`, `/title`, `/memory reject <id>` and similar | Nothing. The same goes for `/approve`, `/deny`, `/agents`, `/checkpoints` and `/rollback`, whose answers are not kept in the conversation when you type them yourself. |

An MCP client that acts for you reads only clean conversations, so both of the first two cases hide the conversation from it. None of this can be undone for that conversation, whatever you decide about a held write. To keep a chat clean, use a separate one for such commands, and decide held writes in **Long-Term Memory** or with `nerva memory pending` in a terminal.

In a conversation that is not clean, whatever Nerva would save on its own waits for you: the memory tool's changes, the background review's facts and corrections, the nightly lessons, and names and relations. Its replies are not indexed for recall. If the hub cannot tell, it treats the conversation as not clean.

## What a background review may do

A background review can do only what the turn it reviews could do. An agent's own `tools:` list in `agents.yaml` also limits reviews of that agent's turns. Without `memory` in the list, the review never writes facts by itself. It holds them for your approval, and its note beside a later reply says the turn was not offered the memory tool. Without `skill_propose`, the review proposes no skill. When several agents answered one turn, the review gets only what every one of them had. A list only narrows what the turn was offered, so it never restores a tool the channel, the signed-in person or a limited job tool set withheld. If reading an agent's list fails, Nerva skips the review of that turn. `/refine` is bound the same way, by every agent that answered in the part of the conversation it reads. An older reply that does not record which agents took part, or that names an agent you have since removed, counts as every configured agent's. The reply to `/refine` says which agent was not offered a tool when a skill change was dropped for it.

`learning.review_tools` (Console → Admin → Settings) is your own list for the review. It holds `memory` and `skill_propose` as shipped, and the review may use a tool only when your list and the reviewed turn both have it. Putting a tool in the list never gives it to a review whose turn was not offered it. Without `memory`, the review keeps no facts or corrections and does not ask you about any. Without `skill_propose`, it proposes no skill. With an empty list, no review runs and `/refine` says so. The setting refuses any other tool name, because the review has no use for one.

## Nightly reflection

At night Nerva reviews the conversation it last had open. It saves short dated lessons to **Agent notes** and adds names and relations to the knowledge graph. It does this without asking only when that conversation is [clean](#clean-conversations).

For any other conversation the lessons, names and relations wait in **Long-Term Memory**, whatever the switch says, as one proposal for every 60 changes. With write approval on, a clean conversation's wait too. The approval card shows counts only, and `/memory pending` lists the proposal too. Approve it to save them once. Reject it to save nothing. A pending proposal survives a restart. An approved name never replaces an entry the graph already has. If Nerva cannot keep the proposal, it saves nothing.

## Decisions, failures and privacy

The local proposal ledger retains private text and metadata, including recent decisions. Backups can contain it. The general approval card carries counts and an ID. Open **Long-Term Memory** for the full proposal before deciding. A rejected proposal leaves the original conversation and any independent copies intact.

In an owner conversation use `/memory pending`, `/memory approve <id>` or `/memory reject <id> [reason]`. The bulk approve command skips direct requests. Remote command previews omit direct fact text. In a terminal, `nerva memory pending` shows every waiting change in full, and `nerva memory approve <id>` or `nerva memory reject <id>` decides one. Turning approval off leaves pending requests waiting. Review or reject them before downgrading.

If the result says **stale**, inspect the current facts or destination and submit a fresh request. If it says **uncertain**, check the store first. The hub may have stopped between writing and recording a receipt, or the store may have failed to confirm a write. It will not replay an attempted direct write automatically. A rejected or unavailable write must never be treated as saved.

## Background review summaries

With the per-turn review on (`cognition.review_enabled`), a review that finishes after a reply leaves a one-line summary such as `Background review: User profile updated (+1)`. Within a minute it is at the top of every desktop page, with no further message from you: it names the conversation, links to **Long-Term Memory** and stays until you press **Dismiss**. In a direct chat it appears beside your next owner reply. A summary you dismissed is not said again in chat, and one a reply already showed is gone from the page. Summaries not shown yet are kept in the profile's data folder (`learning/review_notices.json`), so restarting the hub does not lose them. A saved line holds at most 4,000 characters. A longer one, such as a verbose summary of many long facts, is kept cut short and ends in `…`. Each summary is shown once, including after a restart. `display.memory_notifications` still decides the line: `off` drops the waiting summaries, and `verbose` adds short fact previews. A summary from a turn nobody signed in to stays counts only. The file can hold short previews of facts a review wrote or held, and backups can include it. Forgetting memory clears it. If the file cannot be saved, the log says so, and the summary lasts only until the hub stops. A review still running when the hub stops leaves no summary. Nothing is sent to your phone when a review finishes.

## Client compatibility

`GET /api/memory` includes `vector_destination` with the store, embedding service and an opaque revision, or null if unavailable. The desktop submits that revision as `destination_revision`. A mismatch returns HTTP 409 before staging or embedding. Existing callers can omit it. Immediate writes require successful readback for `ok: true` and `verified: true`. An ID with a failed readback is a reference for investigation. Check before retrying.

With write approval on, the `/api/kg/*` write routes, `POST /api/memory/consolidate/apply`, `POST /api/local-docs/index`, `POST /api/os/brain/capture`, `POST /api/os/brain/chat-note` and `POST /api/os/workshop/projects` also answer HTTP 202 with `pending: true`, `applied: false` and a `proposal_id`. If the change cannot be held they answer 503 and change nothing. The policy refusals (400, 403, 404) come first, as before.

`POST /api/memory/remember` retains the immediate response when the switch is off. With review enabled, HTTP 202 returns `pending: true`, `applied: false`, a `proposal_id` and a null record ID. MCP uses the same pending result. Clients must check the pending field before reporting success. Review requests accept up to 64 KiB of UTF-8 JSON including metadata (512 KiB for a note for the vault). A larger one answers HTTP 413. Metadata cannot substitute different text or a record ID. If staging is unavailable, the request fails without a direct write.

Administrators can list proposals at `GET /api/memory/proposals` and decide an individual request at `POST /api/memory/proposals/{id}/decide` with `{"approved":true}` or `{"approved":false}`. A decision on an ID that a longer list replaced answers HTTP 409 with `reason: "superseded"` and the new `proposal_id`. Inspect the returned status, operation outcomes and any record or undo reference. Approval alone does not establish that the write succeeded.

# Choose what Nerva remembers

Open **Memory → Long-Term Memory** on the desktop as the owner. Turn on **write approval** and confirm. You can also use `/memory approval on` in an owner conversation. The switch starts off. If you already enabled it for background learning, the preview extends that choice to direct model changes and remember requests.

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

**Memory Write → Remember for search** shows the configured embedding service and store. The service can receive the text. A cached embedding or local fallback can also satisfy the request with the temporary store; SQLite requires a matching model embedding. The default store clears when the hub stops. Turning on write approval does not change this lifetime. A separately configured Qdrant service manages its own persistence. Keep profiles on independent Qdrant services because the default collection name is shared.

## Local search after restart

For a modest personal index, choose `sqlite` in the desktop memory settings or run `nerva config set memory.vector_backend sqlite`. Restart the hub. Each similarity search scans the active index. Load a local LM Studio or Ollama embedding model with the configured `EMBED_BACKEND`, `EMBED_MODEL` and `VECTOR_DIMENSION` (default 768). `nerva memory status` reports the active vector backend, store and embedding destination. `nerva config get memory.vector_backend` reports the saved choice. Choose `memory` for a temporary store or `off` to disable vector writes and recall, then restart. `environment` uses `VECTOR_BACKEND` (default `memory`). Select Qdrant through that environment variable. Switching stores does not migrate records.

SQLite keeps indexed text, metadata and vectors as plaintext in this profile under `vector_memory/vectors.db`. Protect the profile and its backups. The current embedding destination and dimension select which records search can see. Changing the model or destination leaves older records on disk but outside current recall. Restore the matching setup or re-index source content. If you replace model weights under the same name and endpoint, Nerva cannot detect the change. Use a distinct model name.

Check automatic turn indexing (`MEMORY_EMBED_TURNS` and product posture) separately from including recalled text in prompts (`memory.recall_enabled`). Saving one reviewed fact for search does not turn either on.

With automatic turn indexing on, each turn is indexed in the background after it is saved. When you stop the hub, the turns still waiting get at most 5 seconds to reach the search store. If the embedding service is slow or stuck, the rest are dropped and the hub log says how many, for example `shutdown: 2 of 3 queued turn embedding(s) did not land within 5.0s`. A turn that finishes while the hub is stopping is not indexed, and the log says `turn embedding refused`. These turns stay in the chat history. Only search recall misses them. One record that was already being written can still land.

In **Memory → Consolidate**, a blank SQLite preview shows recent indexed records without asking the embedding model. Similarity search uses the configured embedding service. Use neutral search terms because the query also appears in the request URL and may appear in logs. The preview is bounded, so it is not a full inventory. Review a record before editing or deleting it. SQLite checks the displayed revision and applies the change to that indexed record. A stale result calls for a fresh preview. These edits do not rewrite the original chat, document or other memory stores. Users can view the preview. Only an administrator can apply changes, and safe mode blocks them. This workflow is available on desktop only. A session delete also removes that session's SQLite vectors even while SQLite is not the active backend. Copies in backups or other stores may remain.

## Try it with disposable facts

1. Open **Memory Write**. Enter a sample fact and its source. Submit it. Follow the link on the pending receipt to **Long-Term Memory**.
2. Check the source, text, metadata, embedding provider and destination. Reject the first request. The hub does not embed a pending or rejected fact through this request.
3. Submit a different fact. Approve it. Reload **Long-Term Memory** and check **Recent direct memory decisions**. A successful vector receipt means the hub read the fact back by ID. The default vector store lives in memory and clears when the hub stops. A receipt records what happened at the time.
4. Ask a model with the memory tool to update a preference. Review the old and new facts in order. A removal shows the full old fact. One decision covers the entire batch. Reject unexpected changes. After approval, open a fresh conversation to check the result. An existing chat can keep its earlier prompt.
5. For a curated model change, use the matching undo reference while the affected stores still match. Vector writes have no corresponding ring undo. [Removing tracked records](memory-removal.md) is a separate operation.

## What the switch covers

| Request | What happens with approval on |
| --- | --- |
| Model memory tool | Eligible owner turns can propose additions, replacements and removals. Reads still work. Existing restrictions on untrusted turns remain. Approval rechecks the affected facts, source receipts and limits before the audited write. |
| Memory Write and HTTP remember | The private proposal holds the fact and its metadata. Approval checks the destination again. An embedding service or external vector store may receive the fact at that point. A changed destination requires a fresh request. |
| MCP remember | The caller must pass the existing checks at submission. The owner authorizes the later write. Nerva checks that the adapter is still enabled and that current policy permits it. The proposal keeps no caller credential for replay. |
| Background review and `/refine` | Their existing approval rules continue. Untrusted background proposals can still require review with the switch off. |

Direct edits you explicitly make in the saved-fact editor retain their existing confirmation. This switch does not control every storage operation. In particular, conversation history, automatic turn indexing, document ingestion, skill changes and vault visualization have separate controls. Native mobile is unchanged.

## What a background review may do

A background review can do only what the turn it reviews could do. An agent's own `tools:` list in `agents.yaml` also limits reviews of that agent's turns. Without `memory` in the list, the review never writes facts by itself. It holds them for your approval, and its note beside a later reply says the turn was not offered the memory tool. Without `skill_propose`, the review proposes no skill. When several agents answered one turn, the review gets only what every one of them had. A list only narrows what the turn was offered, so it never restores a tool the channel, the signed-in person or a limited job tool set withheld. If reading an agent's list fails, Nerva skips the review of that turn. `/refine` is not tied to one agent, so agent lists do not apply to it.

## Nightly reflection

At night Nerva reviews the conversation it last had open. It saves short dated lessons to **Agent notes** and adds names and relations to the knowledge graph. It does this without asking only when that conversation is clean. Clean means Nerva watched it from the first message and nothing untrusted entered it. Untrusted input includes channel messages, guests, web pages, attached files and flagged search results. A Telegram chat, a chat a guest joined and one that started before Nerva could watch it are therefore not clean.

For any other conversation the lessons wait as one proposal in **Long-Term Memory**, whatever the switch says. The approval card shows counts only, and `/memory pending` lists the proposal too. Approve it to save the lessons once. Reject it to save nothing. A pending proposal survives a restart. Names and relations from that conversation are not added to the knowledge graph and are not offered for review. If Nerva cannot keep the proposal, it saves nothing.

## Decisions, failures and privacy

The local proposal ledger retains private text and metadata, including recent decisions. Backups can contain it. The general approval card carries counts and an ID. Open **Long-Term Memory** for the full proposal before deciding. A rejected proposal leaves the original conversation and any independent copies intact.

In an owner conversation use `/memory pending`, `/memory approve <id>` or `/memory reject <id> [reason]`. The bulk approve command skips direct requests. Remote command previews omit direct fact text. Turning approval off leaves pending requests waiting. Review or reject them before downgrading.

If the result says **stale**, inspect the current facts or destination and submit a fresh request. If it says **uncertain**, check the store first. The hub may have stopped between writing and recording a receipt, or the store may have failed to confirm a write. It will not replay an attempted direct write automatically. A rejected or unavailable write must never be treated as saved.

## Background review summaries

With the per-turn review on (`cognition.review_enabled`), a review that finishes after a reply leaves a one-line summary such as `Background review: User profile updated (+1)`. It appears beside your next owner reply in the HUD or in a direct chat. Summaries not shown yet are kept in the profile's data folder (`learning/review_notices.json`), so restarting the hub does not lose them. A saved line holds at most 4,000 characters. A longer one, such as a verbose summary of many long facts, is kept cut short and ends in `…`. Each summary is shown once, including after a restart. `display.memory_notifications` still decides the line: `off` drops the waiting summaries, and `verbose` adds short fact previews. A summary from a turn nobody signed in to stays counts only. The file can hold short previews of facts a review wrote or held, and backups can include it. Forgetting memory clears it. If the file cannot be saved, the log says so, and the summary lasts only until the hub stops. A review still running when the hub stops leaves no summary. Nothing is pushed when a review finishes: the summary still waits for your next message.

## Client compatibility

`GET /api/memory` includes `vector_destination` with the store, embedding service and an opaque revision, or null if unavailable. The desktop submits that revision as `destination_revision`. A mismatch returns HTTP 409 before staging or embedding. Existing callers can omit it. Immediate writes require successful readback for `ok: true` and `verified: true`. An ID with a failed readback is a reference for investigation. Check before retrying.

`POST /api/memory/remember` retains the immediate response when the switch is off. With review enabled, HTTP 202 returns `pending: true`, `applied: false`, a `proposal_id` and a null record ID. MCP uses the same pending result. Clients must check the pending field before reporting success. Review requests accept up to 64 KiB of serialized JSON including metadata. Metadata cannot substitute different text or a record ID. If staging is unavailable, the request fails without a direct write.

Administrators can list proposals at `GET /api/memory/proposals` and decide an individual request at `POST /api/memory/proposals/{id}/decide` with `{"approved":true}` or `{"approved":false}`. Inspect the returned status, operation outcomes and any record or undo reference. Approval alone does not establish that the write succeeded.

# Choose what Nerva remembers

Open **Memory → Long-Term Memory** on the desktop as the owner. Turn on **write approval** and confirm. You can also use `/memory approval on` in an owner conversation. The switch starts off. If you already enabled it for background learning, the preview extends that choice to direct model changes and remember requests.

**For a preference you want to keep across restarts**, use **Saved facts** in the Memory view. Check the selected store and the source before saving. These curated facts live on disk. When automatic memory is enabled, start a fresh owner conversation to use an updated preference. The Memory Write panel below targets a different store.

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

## Decisions, failures and privacy

The local proposal ledger retains private text and metadata, including recent decisions. Backups can contain it. The general approval card carries counts and an ID. Open **Long-Term Memory** for the full proposal before deciding. A rejected proposal leaves the original conversation and any independent copies intact.

In an owner conversation use `/memory pending`, `/memory approve <id>` or `/memory reject <id>`. The bulk approve command skips direct requests. Remote command previews omit direct fact text. Turning approval off leaves pending requests waiting. Review or reject them before downgrading.

If the result says **stale**, inspect the current facts or destination and submit a fresh request. If it says **uncertain**, check the store first. The hub may have stopped between writing and recording a receipt, or the store may have failed to confirm a write. It will not replay an attempted direct write automatically. A rejected or unavailable write must never be treated as saved.

## Client compatibility

`POST /api/memory/remember` retains the immediate response when the switch is off. With review enabled, HTTP 202 returns `pending: true`, `applied: false`, a `proposal_id` and a null record ID. MCP uses the same pending result. Clients must check the pending field before reporting success. Review requests accept up to 64 KiB of serialized JSON including metadata. Metadata cannot substitute different text or a record ID. If staging is unavailable, the request fails without a direct write.

Administrators can list proposals at `GET /api/memory/proposals` and decide an individual request at `POST /api/memory/proposals/{id}/decide` with `{"approved":true}` or `{"approved":false}`. Inspect the returned status, operation outcomes and any record or undo reference. Approval alone does not establish that the write succeeded.

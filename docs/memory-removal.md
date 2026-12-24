# Review a memory before removing it

This desktop preview covers decay tracking and matching living memory records in one profile. Removal is permanent. First try it in a disposable profile.

1. As an administrator, open **Memory Hygiene** and select the × beside a candidate. Alternatively, enter its ID in **Knowledge Graph** and choose **review removal**.
2. Read the selected ID, labels, dependencies and matching memory tiers. Nerva follows recorded links to children and further descendants, including cycles. A parent marked **kept** survives. Cancel here to leave the stores unchanged.
3. Type `REMOVE` and request removal. This creates a pending task. Closing the panel after this point leaves the task pending.
4. Follow **Open Decision Inbox**. Check both ID lists on that card. Reject it to keep the records, or accept the unchanged request. Approval authorizes the worker to try once the hub can run it.
5. Check the task result and reload the memory view. Only a successful result lists the removed records. The task retains IDs. A separate audit receipt also records IDs and counts when available. If `audited` is false, keep the task receipt.

## What stays

Original conversations, saved facts, separate indexes, graph entries, summaries, external stores, backups and the read-only vault remain. Information in those sources can appear again. Nerva follows explicit tracking links and matches living records by ID. Similar wording alone has no effect. To correct or retract one fact Nerva learned about a person or thing, see [facts and trust](memory-facts.md). If no tier store exists, the review says it covers tracking alone. If a persisted tier store cannot be loaded, removal stops.

## Forget one thing it learned

The **Memory** map shows what Nerva learned beside the graph: its own notes, your profile, the stored facts and the skills it learned. **Oldest to newest** lists them in order. Select one to see its exact ID, then use its menu to edit it, forget it or, for a learned skill, archive it. This needs the admin token. `nerva journey list`, `edit` and `delete` work on the same IDs. A forgotten note or profile fact can be brought back with Undo in Long-Term Memory, and an archived skill from the skill archive. A forgotten stored fact cannot.

## If a request cannot finish

The hub checks the records again when queuing and applying. A changed dependent, a new access to a reviewed record, a restart or another completed removal can invalidate the review. Reject any obsolete pending card and start again. An edited card cannot apply. A policy refusal leaves records in place.

Use one writer per profile. The hub checks the files against its loaded stores and holds both in-process locks. External editors can still race the writes. If the files disagree with the loaded state, stop other writers and reload the profile. Investigate any continuing mismatch before trying again.

Each file is replaced separately. The hub writes living tiers first and attempts to restore them if saving tracking fails. After a crash or write failure, reopen the profile and inspect both lists. A tier may already be gone while its tracking ID remains. Review the surviving records before making another decision. There is no automatic undo.

## Existing clients

`POST /api/memory/decay/forget` requires administrator access. The old ID-only request returns HTTP 400. Update callers to send `{"id":"example","preview":true}`, show the returned `items`, then send `{"id":"example","confirm":true,"review":"<returned review>"}` only after confirmation. HTTP 202 returns the pending task ID. A separate human decision is required. Handle missing records (404), changed reviews (409), denial (403) and unavailable stores or queue (503).

Native mobile is unchanged. The wider [memory trial](DAILY_USE_P0.md#bring-work-across-without-losing-originals) still needs evidence across separate sources and fresh recall.

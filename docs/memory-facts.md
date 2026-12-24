# Facts and trust

Nerva keeps short facts about people and things ("Dana lives in Cluj") with the time they were true and the time it learned them. **Memory → What Nerva holds true** shows the ones true now.

## How facts are merged

- A fact heard again stays one fact and counts how often it was heard. Repetition does not raise its trust.
- A new home or employer closes the old one at that moment. The old fact stays in the timeline.
- A fact stated with a date in the past (`valid_from`) is filed where it belongs. It does not replace the present, with one exception: if the present was only said by somebody else, or read in a file or pasted text, it gives way to what you state and waits for you. The same fact stated with an earlier date stays one fact and starts earlier. Only your own word moves the start of a fact you stated.
- You can state a fact that begins later: until that day the old one stays true. Nobody else can. A date in the future is refused from another user and read as now from a file.
- A chat sentence in the past tense ("Dana's boss was Radu") is not filed. Neither is a question, a condition or a guess ("did Dana live in Iasi", "if Dana lives in Iasi", "I don't think Dana lives in Iasi"). "Dana moved to Iasi" replaces a known home only when the rest of the sentence is made of words such as "last week", "yesterday" or "by the way". Anything else ("in May 1999", "when she was six", "with Radu") can put the move in the past, so it waits for you. Nerva looks at that one sentence, up to a full stop and a capital letter or a blank line, not at those around it.
- Some relations hold several values at once: daughters, friends, likes. These never close each other. For other relations, only you can say that they hold several (`multi`).
- "Dana Pop" and "dana pop" are one entity. "Dana" and "Dana Pop" are two until you merge them.

## Merge two names

Under **Two names, one person or thing**, write both names and choose **Review merge**. The review lists the facts that stop being true, and those set aside for you. A merge follows the same rules as a conversation: a fact you did not state or confirm cannot replace one you did, and a fact you retracted under one name does not return under the other. Later mentions of the first name go to the second. A merge cannot be split again.

## Trust

A fact you state through the facts API with owner access, approve or correct starts at 90%. One heard in your chat starts at 60%, one from a file, pasted text or another user at 40%. **Right** adds 10 points and **Wrong** takes 20. Search and long-term recall put higher trust first. Under 30% a fact is kept and shown, and no longer recalled.

A fact that did not come from your own words is recalled as untrusted text until you mark it right.

## Changes that wait for you

A conversation, a capture or another user cannot replace a fact you marked **Right** or one with 80% trust or more, and cannot bring back a fact you retracted. **Wrong** takes that protection of **Right** away. A capture, pasted text or another user also cannot replace what you said in your own chat, unless its trust is under 30%. The change appears under **Waiting for you**, your own messages first. If you decline it, it is not proposed again. If you approve it, it is true from when it was said. If something else was learned in the meantime, it is true from now and replaces that. A change about the past shows its date.

Up to 100 changes wait for each kind of source: your messages, other users, pasted text, captures. After that, new ones from that source are dropped until you answer some. The page says so. Changes set aside by a merge are always kept.

**Settings → Memory → Look for facts in my messages with the local model** is off by default. When it is on, the local model reads each message you send and proposes lasting facts. Each one waits for you. It skips conversations with other people, imported or untrusted content and images. It does not use a cloud model.

## Correct or retract a fact

1. Choose **Correct or retract** beside the fact. Read what comes back in its place and whether the memory graph changes.
2. To correct it, write what is true instead. Leave the box empty to retract it.
3. Confirm. If the fact changed after you opened the review, nothing happens and you review it again.

Retracting says the statement was never true, so it goes from every period it was held true. The different fact it had replaced comes back. You can retract that one too: a retracted fact does not return by itself. If something was true and has ended, state what is true now instead.

A retracted fact is no longer an answer to "what is true". The timeline keeps it, marked, so it can still show what was believed before. Chats, saved facts, notes, other stores and backups keep their text, and search can still find a chat that says it. For tracked memory records, see [Review a memory before removing it](memory-removal.md).

Only the owner can rate, correct, retract, merge or answer a held change. Another user who can edit the memory graph can still add or delete lines there. A line that says what you retracted is not drawn: it waits for you. When another user deletes an entity, it leaves the graph, and facts that only came from other users, files or pasted text end. What you said or confirmed stays in this list, and so do the changes that wait for you. When you delete an entity, all its facts end.

The graph draws the facts true now for a person and relation each time one of them changes. A line somebody deleted there can come back that way. A fact you dated ahead gets its line at the first change after its day comes.

## API

All owner routes need administrator access and pass the Action Kernel as `kg.write`.

| Route | What it does |
|---|---|
| `GET /api/kg/facts/{id}/affected` | What a retraction changes, and its `review` code |
| `POST /api/kg/facts/{id}/retract` | `{"review": "...", "replacement": "..."}`; `replacement` is optional |
| `POST /api/kg/facts/{id}/feedback` | `{"helpful": true}` |
| `GET /api/kg/facts/proposals` | Held changes |
| `POST /api/kg/facts/proposals/{id}/decide` | `{"approve": true}` |
| `POST /api/kg/entities/merge` | `{"name": "Dana", "into": "Dana Pop"}`. With `"preview": true` nothing changes and the answer lists `closed`, `held` and `restored` with a `review` code. Send that `review` to merge only what you saw |

`POST /api/kg/facts` from a user who is not the owner returns HTTP 202 with `proposal` when the statement is held, 429 when the list is full, and 400 for a `valid_from` more than a minute ahead. `closed` lists the facts the new one replaced. `DELETE /api/kg/entities/{name}` from such a user answers with `facts_kept`, the number of your facts that stay, and with 403 when there is nothing else to delete. `POST /api/kg/relations` does the same for a line that says what you retracted. A fact that changed since its review returns 409. A failed save returns 503 and changes nothing. `map_updated: false` means the change is saved and the memory graph still shows the old line.

# Start a long agent run from your own program

A program of yours can give Nerva a task, get an id at once and follow the work by that id. The run
goes on when your program disconnects, sleeps or crashes. It is an ordinary Nerva turn with your
memory, your tools and your approval rules; only who holds the connection is different.

Every request needs the owner token, in the header `X-Admin-Token`. Without tokens set up, only
programs on Nerva's own computer are let in. A guest token opens none of these addresses, nor does
an API key of the [OpenAI-compatible API](OPENAI_COMPATIBLE_API.md).

## The whole way

```bash
HUB=http://127.0.0.1:8080
curl -X POST $HUB/v1/runs -H "X-Admin-Token: $TOKEN" -H "Content-Type: application/json" \
  -H "Idempotency-Key: report-monday" \
  -d '{"input": "Read the notes of last week and write a summary into report.md"}'
```

The answer comes at once, with status 202:

```json
{"object": "nerva.run", "run_id": "9f0c...", "state": "queued", "session_id": "session_...", "events": "/v1/runs/9f0c.../events"}
```

| Request | What it does |
|---|---|
| `POST /v1/runs` | Starts a run. `input` is the message, up to 4096 characters. `session_id` continues a saved conversation; without it the run gets a new one, and the conversation open on your screen stays where it is. `agent`, `reasoning`, `model` and `provider` are those of a chat message. |
| `GET /v1/runs` | The newest runs, `limit` up to 100. |
| `GET /v1/runs/{id}` | Where the run stands: `state`, `result`, `error`, `usage`, `questions` and `approvals` with their cards. |
| `GET /v1/runs/{id}/events` | The events as they come, as server-sent events. |
| `POST /v1/runs/{id}/stop` | Stops it at the next safe point. A step that already runs may still finish. |
| `POST /v1/runs/{id}/steer` | `{"message": "..."}` gives guidance for the next step. It approves nothing. |
| `POST /v1/runs/{id}/answer` | `{"question_id": "...", "answer": "..."}` answers a question of the run; `"cancel": true` in place of the answer declines. |
| `POST /v1/runs/{id}/approval` | `{"task_id": 12, "action": "accept"}` decides an approval that this run asked for: `accept`, `edit`, `reject` or `defer`. |

## A retry never starts it twice

Send an `Idempotency-Key` with `POST /v1/runs`. The same request with the same key gives the run of
the first one, with `"replayed": true`, also after a restart of Nerva. The same key with another
request is refused (409). A start that was refused uses no key. A key is remembered for a day at least,
and as long as the run is.

## Follow it, lose the connection, go on

Each event has a number, its SSE `id`. When the connection breaks, ask again with the last number you
handled in `Last-Event-ID` (or `?after=`), and you get the next one. Up to 16 readers can follow one run.
None of them holds it up, and none of them stops it by leaving.

```bash
curl -N $HUB/v1/runs/$RUN/events -H "X-Admin-Token: $TOKEN" -H "Last-Event-ID: 42"
```

The events are those of `/chat/stream` (`start`, `token`, `tool` with a tool's name and state,
`status`, `clarify` for a question, `outcome_progress`, `end` with the whole reply), and two more:
`run` says that the state changed, and `steer` that guidance was taken. The stream ends when
nothing more can happen in the run. A line `: ping` every few seconds only keeps the connection open.

Nerva keeps the events in memory, up to 2 MB for each run and an hour after its end, or less when many
runs followed it: at most 24 runs keep theirs. When the
events after your number are no longer there one by one, the first event is a `replay` with everything
up to its own number: draw the reply again from it. After a restart, or when the events are gone,
you get one `run` event with the state, and the reply is in `GET /v1/runs/{id}`.

## The states

| State | Meaning |
|---|---|
| `queued` | It waits for its conversation, or for a place among the running ones. |
| `running` | It works. With `"turn_ended": true` the reply is there and an approved action is being carried out. |
| `waiting_input` | It asked you something; see `questions`. |
| `waiting_approval` | The reply is there and an action waits for your yes; see `approvals`. |
| `completed` | Nothing more is to come. |
| `failed` | It has no answer; `error` says why. |
| `stopped` | You stopped it, or the token that started it was revoked. |
| `interrupted` | Nerva stopped before the run had ended. It is not started again by itself: check what was done first. |
| `erased` | Its conversation was deleted or forgotten, and what the run said with it. |

An approval is the same card as under **Decisions**, with the same checks and the same record. Read
the card, or the address in `preview`, before you accept: it shows what will be done. When you accept, the action is
carried out as approved. The model does not go on writing by itself; it hears of the outcome with the
next message in that conversation (`session_id`).

## Limits

- Eight runs work at the same time; the next start is refused with 429. The limit for all
  conversations together (`sessions.max_concurrent_sessions`) holds as well.
- While the emergency stop is on, no run starts. One that works already goes on; stop it yourself.
- A run without any progress is ended like every other turn (`sessions.stale_turn_seconds`).
- A run is kept for 30 days, the newest 1000 at most. Its row holds the reply, never your question; the
  question is in the conversation.
- A run cannot start in a conversation that you paused with **Stop**. Resume it first.

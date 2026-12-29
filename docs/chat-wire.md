# Chat over one two-way connection

Clients of the hub can run a chat over a single WebSocket at `/chat/wire`. Requests
and events travel both ways as JSON-RPC 2.0 text frames. If the connection
drops, the client opens another one, names the last event it handled and
receives the next. The question is never sent again, and no event is lost while
the hub still has the reply: by default 30 minutes without a reader, and until
the hub restarts.

The wire is a second way in, not a second set of rules. Each method is carried
out by the hub's own HTTP route, with the same sign-in, rate limit, approvals
and owner checks. Desktop Chat and `nerva chat -i` keep using that HTTP stream and
recover a dropped connection [in their own way](chat-reconnect.md). A reply
started on one can be continued on the other.

### Open a connection

1. `POST /chat/wire/ticket` with your usual sign-in. The answer is
   `{"ticket": "...", "expires_in": 30, "protocol": "nerva.chat.v1"}`.
2. Open `/chat/wire` with the WebSocket subprotocols `nerva.chat.v1` and
   `nerva-ticket.<ticket>`.

A ticket opens one connection, once, within 30 seconds. It stands for the
sign-in it was requested with and nothing more. In a browser the connection has
to come from the hub's own page. The ticket is never accepted in the address,
where it could end up in a log. A refused connection gets HTTP 403 without
a reason. Ask for a new ticket each time. One sign-in can hold 16 connections
at once, and the hub 32.

The hub first sends `wire.ready` with the protocol name, the heartbeat times,
the number of seconds a reply is kept (`replay_seconds`) and the methods and
events it knows. The connection closes with code 1008 as soon as the sign-in
behind it is revoked or changed, 1009 after a frame over 1 MiB and 1001 when the
client stays silent.

### Heartbeat

Every 2 seconds the hub sends `wire.ping` with a number. Answer with
`wire.pong` and the same parameters. Any other frame counts as a sign of life
too. After 10 seconds without one the hub closes the connection. A client
should do the same when it hears nothing for that long. In both cases the
reply itself goes on.

### Methods

| Method | Parameters | What it does | HTTP route |
| --- | --- | --- | --- |
| `turn.start` | `turn`, `key`, `request`, optional `save_partial` | Asks a question. `request` is the body of the HTTP route. `save_partial` is `"auto"`, `true` or `false`, for `auto`, `1` or `0` in the [`X-Nerva-Save-Partial` header](chat-reconnect.md#read-an-interrupted-answer-after-reopening). | `POST /chat/stream` |
| `turn.attach` | `turn`, `key`, `after` | Continues the reply after event number `after`. | `POST /chat/stream/resume` |
| `turn.list` | `session_id` | Lists your kept replies in a conversation. | `GET /chat/stream/live` |
| `turn.take` | `turn`, `key`, `session_id`, `session_instance`, optional `take` | Takes over a reply with a new key, from its start. | `POST /chat/stream/attach` |
| `turn.discard` | `turn`, `key` | Ends a running reply, or lets a finished one go. | `POST /chat/stream/discard` |
| `turn.stop` | `turn`, optional `hold` | Stops a running reply and keeps what was written. With `hold: true` later messages in that conversation [wait unsent](chat-reconnect.md#after-stop-new-messages-wait). | `POST /chat/interrupt` |
| `turn.steer` | `turn`, `message`, optional `now` | Sends a correction to a running reply, which reads it at its next step. With `now: true` the model stops writing and the same reply goes on with it at once; `redirected` in the answer says whether it was stopped. | `POST /chat/steer` |
| `question.list` | optional `session_id` | Lists what Nerva is asking you. | `GET /chat/pending` |
| `question.answer` | `id`, and the fields of the HTTP route | Answers it. | `POST /chat/pending/{id}/answer` |
| `session.list` | optional `archived` | Lists conversations. | `GET /sessions` |
| `session.view` | `session_id` | Reads one. | `GET /sessions/{id}/view` |

The client chooses `turn` (32 lowercase hex digits) and `key` (64) at random for
every question. The key is what allows a later connection to continue
the reply, so keep it out of logs and storage.

A refusal by the route comes back as error `-32000` with `status`, `body` and,
when there is one, `retry_after` in `data`. The other codes are the standard
JSON-RPC ones. Up to 16 calls can be open on one connection.

`turn.start` answers with `replay_seconds`. When it is 0 the hub could not keep
this reply, for example because all its places are taken by running replies.
It then ends with the connection.

### Events of a reply

Each one arrives as `turn.event` with `turn`, `seq` and `event`. The numbers
start at 1 and have no gaps. After handling an event, send the
notification `turn.ack` with `turn` and the highest `seq` you have. You can
confirm several at once. Until then the hub treats the event as not received,
even if the network accepted it. An unconfirmed question keeps the model
waiting, and so does a full buffer of 2048 events.

| `event.type` | Meaning |
| --- | --- |
| `start` | The hub accepted the question. `session_id` names the conversation it goes to. |
| `token` | More text, in `text`. |
| `tool` | A tool started, finished or failed. |
| `turn_event` | A step of the reply, in `event`: a tool call, the model's thinking or an approval, by its number `seq`. Only for the owner, with `turn_events: true` in `request`. See [Read what a reply did](chat-reconnect.md#read-what-a-reply-did-in-order). |
| `status` | What the hub does while there is nothing of the answer yet, in `status`: `kind` (`compaction` or `page`), `phase`, `text` and, on the last line of a compaction, `outcome` (`compacted`, `fallback`, `no_op`, `aborted` or `refused`). Each one replaces the last; the first `token` ends it. |
| `outcome_progress` | Model and tool totals so far. Each one replaces the last. |
| `clarify` | Nerva asks you something. Answer with `question.answer`. |
| `end` | The final text with its receipt. The last event. |
| `session_replaced` | The conversation was deleted or replaced. Also last. |
| `replay` | After a drop: everything up to `seq` in one piece, in `events`. Draw the reply again from the start. |
| `clarify_closed` | Stands for a question that was answered or withdrawn while you were away. |

`turn.detached` says that this connection gets no more events of the turn. It
follows `end`. Without an `end` before it, another page took the reply over or
the hub let it go: `turn.attach` tells which.

### After a drop

1. Get a new ticket and connect.
2. Send `turn.attach` with the last `seq` you handled, or 0.
3. Go on with the next events.

The hub answers with the exact events that followed. Only when more than 2048
events or 2 MB went by while you were away does it send a `replay` first.
Never send `turn.start` again. If the answer to it was lost, `turn.attach` with
`after` 0 shows whether the question arrived. Error status 404 means that
the hub no longer has the reply, for example after a restart: read the saved
conversation with `session.view`.

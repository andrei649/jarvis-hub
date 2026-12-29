# Outbound webhooks

Nerva can tell another program that something happened: a conversation began, an answer ended, a tool
finished. You register an address and the events it hears, and each of those events is one signed JSON
POST to it. With no address registered, nothing leaves.

This is the opposite of an [inbound webhook](manual/connections.md), where another program calls Nerva. An
[owner hook](HOOKS.md) runs a program on this computer for the same kind of event.

## Register an address

**Connect → Webhooks → Outbound webhooks**, or in a terminal:

```bash
nerva webhook outbound add https://ci.example.com/nerva --events turn.completed,tool.completed --name ci
nerva webhook outbound list
```

The answer shows the signing secret once. Save it: Nerva keeps it encrypted and never shows it again.
`rotate` makes a new one and ends the old one at once.

The address begins with `https://`. Plain `http://` is accepted only for an address of this computer or of
your network, written as numbers (`http://192.168.1.20:9000/hook`) or `localhost`. A name that leads to a
private address is refused when Nerva looks it up. The hub's own address on this computer is refused, because
each delivery would start new events.

At most 16 addresses. `nerva webhook outbound` also has `test`, `off`, `on`, `log`, `rotate` and `remove`.

## The events

| Event | What it carries |
|-------|-----------------|
| `message.received` | `channel`, `session_id`, `turn_id`, `chars` (the length, not the text) |
| `turn.completed` | `channel`, `session_id`, `turn_id`, `status` (`ok`, `refused`, `error`), `duration_ms` |
| `session.started`, `session.ended` | `session_id` |
| `session.reset` | `session_id`, `previous_session_id` |
| `model.requested` | `request_id`, `turn_id`, `session_id`, `agent_id`, `provider`, `model` |
| `model.completed` | `request_id`, `turn_id`, `session_id`, `agent_id`, `provider`, `model`, `http_status`, `duration_ms` |
| `model.failed` | `request_id`, `turn_id`, `session_id`, `agent_id`, `provider`, `model`, `reason`, `http_status`, `duration_ms` |
| `subagent.started` | `subagent_id`, `agent_id`, `session_id`, `child_session_id` |
| `subagent.stopped` | `subagent_id`, `agent_id`, `session_id`, `child_session_id`, `status`, `duration_ms` |
| `task.claimed`, `task.completed`, `task.blocked` | `task_id`, `board`, `agent_id`, `run_id` |
| `approval.waiting` | `task_id`, `kind`, `agent_id`, `risk_tier` (a request waits for you; not what it asks for) |
| `job.completed` | `job_id`, `run_id`, `status`, `duration_ms` |
| `context.compacted` | `session_id`, `kind`, `method`, `messages_left_out` |
| `reaction.changed` | `channel`, `chat_kind`, `chat_ref`, `message_ref`, `sender_ref`, `added`, `removed` (emojis; the references change when the hub restarts) |
| `tool.completed` | `tool`, `status` |
| `command.started` | `command` |
| `command.completed` | `command`, `status` |
| `approval.smart.requested` | `request_id`, `surface`, **`command`**, **`description`** |
| `approval.smart.decided` | the same, and `choice`, `decided_by` |

The two `approval.smart` events carry an excerpt of a command that the smart approval looked at. They are
marked, and are sent only to an address you ticked them for. Known keys and passwords in it are masked; other
private words in a command are not. No other event carries what was said, an argument or a result. A
`session_id` of a channel can hold the number of the chat.

## The request

```
POST /nerva
Content-Type: application/json
X-Nerva-Event: tool.completed
X-Nerva-Delivery: whd_5f0c…
X-Signature-256: sha256=<HMAC-SHA256 of the raw body, with the signing secret>

{"id":"whd_5f0c…","event":"tool.completed","occurred_at":"2026-01-02T03:04:05.678Z","data":{"tool":"web_search","status":"ok"}}
```

Check the signature over the bytes as they arrived, before you read the JSON:

```python
import hashlib, hmac

def genuine(secret: str, body: bytes, header: str) -> bool:
    return hmac.compare_digest("sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), header)
```

The id and the time are inside the signed body. Keep the ids you have seen and skip one that comes again: a
delivery can arrive twice when the first answer got lost. Events can arrive out of order.

## Tries, and what stops them

- An answer from 200 to 299 is a success. Nerva waits 10 seconds for it and does not read its text.
- No answer, 408, 425, 429 and 500 or higher are tried again: after 5 seconds, 30 seconds, 2 minutes and 10
  minutes, or after the receiver's `Retry-After` when that is longer (at most 10 minutes). After five tries the
  delivery has failed.
- Any other answer is final. A redirect is never followed: add a webhook with the new address yourself.
- What waits is on disk, so a restart goes on with it. An address can have 250 waiting deliveries, all together
  1000; what comes beyond that is left out and counted. A delivery that waited for 7 days is given up.
- The emergency stop, a spent budget, the approval mode **Ask** or **Off**, and switching off the plugin
  **Outbound webhooks** hold everything back. No try is used, and what waited is sent when the hold ends. The
  page and `list` say what holds it.
- In safe mode nothing is sent.

Each request is in **Network monitor** under `outbound-webhooks`, and each try has its decision in the action record.
Registering, changing, rotating and deleting write an audit row. The list, the log and the audit show the
address without its path, because many services put a key there.

After a restore on another computer the stored address and secret cannot be read, since backups do not hold
the key they were encrypted with. The row says so: delete the webhook and add it again.

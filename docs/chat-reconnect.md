# Recover a short break in a desktop text reply

In desktop Chat, open **Options** and enable **Reconnect text replies**.
The choice resets on reload. It applies to ordinary typed text. Voice, images,
reviewed sources and attachments keep their existing delivery behavior.
An older hub can still answer but cannot reattach.

With this option on, a model or tool can keep working for up to ten seconds
after the hub detects a disconnect. A silent socket can take longer to detect.
Use **Stop** to interrupt deliberately. An action already in progress may
still finish. If recovery fails, inspect the conversation, approvals and
activity before deciding whether to send another message.

### Keep follow-ups unsent

In **Options**, enable **Hold follow-ups** before typing a second question.
It works with or without reconnect. When the button says **Hold**, the
message stays in this tab. The first message after Stop also waits. Open a
held message to check its text, agent and conversation. Once the active
reply ends, choose **Send this follow-up** or discard it. Sending one leaves
the others waiting and preserves a separate draft in the composer.

Only plain typed text can wait. If a message needs attachments, a command,
a direct reply or reviewed context, finish the held items first. Voice,
steering and other clients have separate controls. Messages already sent
before enabling this option may still run. Check activity after Stop.

Copy anything you need before reloading, closing the tab or changing
accounts. Those actions lose the held list. If the recipient or conversation
changed, or the first turn never established a session, review and copy the
text before discarding it. Sending checks the selected conversation ID.
Replacement under the same ID still needs protection. This option starts
off in each new tab.

### What survives

The page submits one prompt. On a broken stream it asks for events after
the last complete event it handled. The hub keeps the same producer and
turn ID. A new reader replaces a half-open reader. An unexpected sequence,
expired window or missing conversation ends recovery without executing the
prompt again. Ordinary clients still cancel generation on disconnect.

The hub keeps at most 16 such streams per process and at most 2 MiB or
2,048 numbered frames per stream, whichever limit is reached first. A slow
reader can lose the ability to replay an older prefix. A single oversized
frame or overflowing progress queue can interrupt delivery. This buffer
lives in memory. Normal chat history and activity records keep their usual
retention. Reloading the page, restarting the hub or switching workers loses
the connection. Use a single hub process for this option.

### HTTP contract

Send a fresh random 32-byte lowercase hex value in `X-Nerva-Reconnect`
alongside the normal `X-Nerva-Turn-Id` on `POST /chat/stream`. Keep both
out of URLs, logs and persistent storage. An accepting hub replies with
`X-Nerva-Reconnect: 1` and SSE IDs starting at 1. Comments are keepalives.

Use the same credentials, CSRF protection and two private headers on
`POST /chat/stream/resume`. Supply `Last-Event-ID` as a decimal cursor,
starting at zero if no frame arrived. Send no prompt. A 404 means the
stream is unavailable to this caller. A 409 can mean the cursor is outside
the retained window. On completion or abandonment, send the same credentials
and private headers to `POST /chat/stream/discard` to release the buffer
and cancel remaining work.

The [server regressions](../tests/test_chat_reconnect.py) exercise disconnect,
ordering, Stop, expiry, erasure, identity changes and a lost final frame after
a recorded effect. The [desktop trial](../frontend/e2e/routing-consent.spec.ts)
cuts the first response and counts deliveries at a loopback model. These cover
short interruptions for H140 and H177. A separate H060 and H395 trial holds
two questions, cuts the reply during Stop, checks the interruption receipt
and releases only the second question. Its model and history each see that
question once. Durable recovery, other clients, already submitted queues,
uncertain tool effects and native mobile remain open. The follow-up controls
can be reverted separately from reconnect. Neither needs a storage migration.

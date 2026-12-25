# Hand work to another agent, and take work from one (A2A)

A peer is another agent you know, for example the Nerva of a friend or of your other computer. It
sends Nerva a signed task, and you decide what becomes of it. Nothing a peer sends does anything
before that. A2A is off until you set `NERVA_A2A_ENABLED=1`.

## What becomes of a task

A task is a card in Approvals, like everything else that asks you, so it also reaches you on
Telegram. **Console → A2A approval inbox** shows the same tasks, with the whole text and the answer.

- **✓ lets an agent answer.** The agent is a guest of yours while it does: it sees nothing of your
  memory, and has only the tools you name in `llm.guest_tools`. Its answer goes to the peer. You can
  stop it while it writes. Several tasks of one conversation go on in one conversation here.
- **Answer it myself** puts the task into a new chat of yours, where you work on it with your own
  tools and approvals, except for shell commands (see below). It stands there as text from outside.
  The peer gets nothing until you press **send this answer**; what your agent wrote last is filled in,
  and you can change it.
- **✕ refuses.** A card that runs out of time is refused too.

If the hub stops while an agent answers, the task has failed. It is not answered by itself later:
press ✓ again if you want that. The peer can take a task back until it is answered: its card is
withdrawn, or the agent stops. Credentials are masked in every answer.

The peer asks, with a signed request, what became of its own tasks. Some peers want to be told
instead. Ask their owner for the address and set it with **tell it at…** beside the peer. The hub
then sends the outcome there once, signed with the secret you share, and tries again for about half
an hour when nobody answers. An address that comes with a task is never used.

## Hand a task to another Nerva

1. The owner of the other hub adds yours as a peer (**Console → Mesh peers**) and tells you the
   secret that is shown once, and the id they gave it.
2. On your hub add the other one as a peer, then open **A2A approval inbox → outbound peers**. Fill
   in its id, its address (`http://<address>:<port>`), the id your hub has there, and the secret.
   For an address in your own network tick **allow LAN literal**.
3. Ask in a chat: "Ask home what to pack for Lisbon". Your agent proposes the message, and it goes
   out when you approve it.

The other owner may take hours. The answer comes into the chat that asked, marked as text from
another agent, and stays in the panel under **Asked of others**. When you asked several peers at
once, the answers come together, each under the name of its peer; one that takes longer than a
minute more comes later by itself. If a hub cannot be reached, the task is sent again for a day; it
never arrives twice. An answer is waited for a week. **cancel** stops a task that has no answer yet,
at the other hub too. Credentials and e-mail addresses are masked before anything is sent.

You can also ask a peer yourself, with **ask…** beside it or in the terminal. That needs no
approval here. To hear the answer at once instead of within minutes, give the other owner the
address `http://<your address>:<port>/api/a2a/task/answer` for **tell it at…**.

A peer that is not a Nerva is called with a bearer token instead, and has to answer in the same
request: leave out the id of your hub there.

## When a task needs a site you are signed in to

An agent that answers a peer is a guest: it has no browser of yours, no files and no memory. Take such a
task into a chat of your own (**answer it myself**, or `nerva peers take <task>`) and let your agent there propose
a plan for a browser you attached (`nerva browser attach`, [Playwright operator](PLAYWRIGHT_OPERATOR.md)).
The card says that this chat has read text from outside, because it holds the peer's words: read the steps, since those
words may have shaped them. You approve the plan, take the browser over for a sign-in or a question it cannot answer,
and hand it back. The peer gets the answer you send, and nothing else: not the plan, and not what the page said.

A shell command (`terminal_run`) that an agent proposes in such a chat does not run, also when you approve it: the result
says `kernel_queued`. Ask for it in a chat that holds nothing from outside.

## In the terminal

```
nerva peers add laptop --name Laptop                  # its secret, shown once
nerva peers connect home --url http://100.64.0.2:8090 --known-as laptop    # the secret goes in on stdin
nerva peers ask home "What do I pack for Lisbon?" --wait 600
nerva peers ask home/athena "And in May?" --context ctx-1a2b3c4d5e6f7081
nerva peers sent
nerva peers cancel <number>
nerva peers inbox
nerva peers approve <task>       # or refuse, take, answer <task> "…", stop
```

`home/athena` names the agent of the other hub that should answer. For an address in your own
network add `--lan`.

## Who can reach it

A peer needs these routes: `GET /.well-known/agent-card` (the same card in the shape of A2A v1.0 is
at `/.well-known/agent-card.json`), `POST /api/a2a/task`, `/api/a2a/task/state` to ask what became of
its tasks and `/api/a2a/task/cancel` to take them back. `POST /api/a2a/task/answer` is where another
Nerva tells the answer to a task of yours. Two settings decide where they answer.

| Setting | What it does | Unset |
|---|---|---|
| `NERVA_A2A_PORT` | Opens a port that serves those routes and nothing else of the hub. The hub's own port then answers 404 to them. | They are on the hub's own port |
| `NERVA_A2A_HOST` | The IP address at which other computers may reach them, for example the address of your VPN, or `0.0.0.0` for every network of this machine. | This computer only |

An address counts only while at least one peer is allowed. With no peer, or with all of them
suspended, A2A answers only this computer. The reverse holds too: a peer does not open the
network until you name an address. **Console → Mesh peers** shows the address in effect and
the reason. The port moves when you add, allow, suspend or remove a peer; a change of the
settings needs a restart of the hub.

To let one peer in from another computer:

1. Set `NERVA_A2A_ENABLED=1`, `NERVA_A2A_PORT` to a free port and `NERVA_A2A_HOST` to this
   machine's VPN address. Restart the hub. Leave `NERVA_HOST` as it is: the peer does not need
   the rest of the hub.
2. In **Console → Mesh peers** add the peer and give its owner the shared secret, shown once.
3. The peer sends tasks to `http://<address>:<port>/api/a2a/task`. If it uses a name instead of
   the IP address, list that name in `NERVA_ALLOWED_HOSTS`.

The signature shows who sent a task and that nobody changed it. It does not hide the text. Use a
VPN, or a TLS proxy on this machine in front of the A2A port. With such a proxy, leave
`NERVA_A2A_HOST` unset: the proxy decides who comes in.

Without `NERVA_A2A_PORT`, the hub's own port answers these routes, and other computers only
when `NERVA_A2A_HOST` is set. `0.0.0.0` accepts every address of the hub; one address accepts
only requests that arrive at it. Behind a proxy, use `0.0.0.0`. In a container, publish the A2A
port as well.

A value that is not an IP address leaves A2A on this computer. A port that is not a number, or is
the hub's own, closes A2A. A port that another program holds, or an address that is not there yet,
is tried again every 15 seconds; the hub runs on without it.

## What a peer signs

| Header | Value |
|---|---|
| `X-A2A-Peer` | the peer's id |
| `X-A2A-Timestamp` | the time in whole seconds, within five minutes of the hub's clock |
| `X-A2A-Nonce` | 8 to 128 letters, digits, `.`, `_` or `-`, new for each request |
| `X-Signature-256` | `sha256=` and the HMAC-SHA256, in hex, of `<timestamp>.<nonce>.<body>` with the shared secret |

A2A's own port requires all four. On the hub's own port a peer may also sign the body of a task
alone and leave out the timestamp and the nonce.

A task is `{"task": {"text": "…", "agent": "…"}, "context_id": "…"}`. `agent` (an agent of this hub)
and `context_id` (what belongs to one conversation) may be left out. The answer names its `id`. To
ask about up to ten tasks, send `{"tasks": ["<id>", …]}` to `/api/a2a/task/state`, always with
timestamp and nonce. Each has a `state`: `waiting`, `working`, `done` with the `text`, `failed` or
`refused` with a `why`, `cancelled`, or `unknown`, also for a task of another peer. The same body to
`/api/a2a/task/cancel` takes tasks back; the answer says what became of each. A hub that tells the
outcome by itself sends `{"tasks": {"<id>": {"state": …}}}`, signed the same way, with your id as
`X-A2A-Peer`.

## What a hostile peer meets

- **Identity.** The shared secret decides who is speaking, never a name in the body. An unknown
  peer and a wrong signature get the same answer, 401 `rejected`.
- **Size.** A body over 64,000 bytes is refused (413) without being read to the end.
- **Replay.** A task is accepted once. The same request again gets 409 `replayed`, also after a
  restart. A peer that is not sure its task arrived adds an `Idempotency-Key`; its retry then gets
  the first answer again and no second task. One peer's requests never make the hub forget
  another's. A peer that signs the body alone may send 2,000 accepted tasks with one shared
  secret; then it gets 403 `timestamp_required` until it sends the timestamp and the nonce, or you
  remove and add the peer for a new secret.
- **Pace.** 60 requests a minute, 5 tasks in one conversation (up to 20 if you raise it) and 50
  undecided tasks in all; more gets 429. The A2A port holds 64 connections at a time, at most 16 from one
  address, and closes each after about 30 seconds.
- **Hub credentials.** The A2A port does not read an owner or user credential, so nobody can try
  one there.

Each accepted task is one line in the signed audit log, without its text. So is each one refused from
a peer whose signature was right: suspended, `timestamp_required`, `replayed` or too many.

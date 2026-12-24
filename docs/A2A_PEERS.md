# Let another agent hand work to Nerva (A2A)

A peer is another agent you know. It sends Nerva a signed task; the task waits in
**Console → A2A approval inbox** until you decide. Nothing a peer sends runs by itself, and
approving a task does not run it either. A2A is off until you set `NERVA_A2A_ENABLED=1`.

## Who can reach it

A peer needs two routes: `GET /.well-known/agent-card` and `POST /api/a2a/task`. Two settings
decide where they answer.

| Setting | What it does | Unset |
|---|---|---|
| `NERVA_A2A_PORT` | Opens a port that serves those two routes and nothing else of the hub. The hub's own port then answers 404 to them. | They are on the hub's own port |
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

Without `NERVA_A2A_PORT`, the hub's own port answers the two routes, and other computers only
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

A2A's own port requires all four. On the hub's own port a peer may also sign the body alone and
leave out the timestamp and the nonce.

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
- **Pace.** 60 tasks a minute, 5 in one conversation (up to 20 if you raise it) and 100 undecided
  tasks per peer; more gets 429. The A2A port holds 64 connections at a time, at most 16 from one
  address, and closes each after about 30 seconds.
- **Hub credentials.** The A2A port does not read an owner or user credential, so nobody can try
  one there.

Each accepted task is one line in the signed audit log, without its text. So is each one refused from
a peer whose signature was right: suspended, `timestamp_required`, `replayed` or too many.

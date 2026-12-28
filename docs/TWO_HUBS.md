# Two hubs that work together

You may run more than one Nerva: one at home that is always on, one on a laptop. Each has its own data, keys and
approvals, and stays a hub of its own. This page is about what they can share, and how one of them takes over when
the other is gone. Two profiles on one computer count as two hubs as well, so one
bot can serve several profiles, each with chats of its own.

It is off until you set `NERVA_ROOM_PEERS=1` on both and start them again.

## Invite the other hub

The hub that has something to share invites the other. You accept twice, once for each step that matters.

1. On the hub that shares: **Connect → Remote members**. Name the room and the member, give this hub's address as the
   other one reaches it, tick what it may do, and press **invite…**. In the terminal:
   `nerva rooms invite <room id> laptop --url https://home.example:8080 --allow stand-in`.
2. Accept the card in the decision inbox. It says in words what the other hub may do.
3. Press **bundle** and carry the text to the other hub once. There: **Remote Members → Bundle → join**, or
   `nerva rooms join` and paste it.
4. A second card appears on the first hub with the fingerprint of the other hub's key. Compare it with the one the other
   hub shows, and accept.

The address must be https, unless it is this same computer. On a home network without a certificate set
`NERVA_ROOM_PEERS_ALLOW_HTTP=1`; every request is still signed by both sides, but others on that network can read it.

**revoke** on the first hub ends it at once. What the other hub copied until then stays there.

## One room on two hubs

One hub *holds* a room: only there can anybody write in it. The other keeps a copy.

- **Keep a copy.** With "keep a copy of the room" allowed, press **keep a copy here** on the other hub
  (`nerva rooms follow <link id>`). It is brought up to date twice a minute. The line beside the link says up to which
  message, and what is wrong when it cannot be. The room's approval floor comes with it: the copy never asks for less.
- **Take it over.** When the hub that held the room is gone, open **Rooms → failover** on the other one, tick the box and
  press **promote replica** (`nerva rooms promote <room id> --confirm`). From then on you write there. This needs "take the room
  over when this hub is gone" in the invitation.
- **When the first hub comes back** it is told at the next round. It stops writing in the room and gets what was said
  meanwhile. Anything only it had is moved into a room of its own, named "… (only here)", so nothing said is lost.
  If the two logs no longer have one message in common, everything it had of the room goes there.
- **Give it back.** The same step on the first hub, after it has caught up.
- **A long absence.** A room keeps its newest messages, about 800. A copy that missed more goes on from the oldest one the
  holder still has.

Every takeover has a number, one higher than the last, shown as *epoch*. A hub that asks with an older number is refused,
so two hubs never both go on without noticing. If you did take the room over on both while they could not reach each
other, each says so. Promote it once more on the one that should go on; what was written on the other is kept
apart as above.

| What the page says | What it means |
|---|---|
| the other hub does not answer | it is off or cannot be reached; the copy goes on by itself when it is back |
| `copy_behind` | another hub took this room over and this copy lacks what was said there. Let it catch up first, or take it with what is here |
| `copy_only` | you allowed a copy and no more. Invite the hub again, or take it anyway if the first hub is gone for good |
| `stale_epoch` | the room changed hands since you looked. Look again |
| `epoch_regression`, `room_is_owner` | the page you pasted has an older number than this hub knows, or this hub holds the room and the number is no newer. It changes nothing |
| `both_hold_it` | the page names another holder with the same number. Promote the room once more on the hub that should go on |
| the other hub took this membership back | invite it again |
| the two logs have nothing in common any more | the copy here is no copy of that room. **delete the copy…** beside the line takes it away, with anything only this hub has of the room, and copies the room again when it is followed |

**Rooms → delete the room…** or **delete the copy…** (`nerva rooms delete <room id> --confirm`) deletes a room from this hub.
Where this hub holds the room, its messages are gone for good. Without `--confirm` the command says what would go.

## A chat that the other hub answers

The hub with the Telegram bot need not be the one that thinks. Say the laptop has the bot, and home has the good models:

1. At home, invite the laptop into a room with "write in the room and get answers" (`--allow message`).
2. On the laptop, once it has joined: **Remote Members → chats…** beside the link, and write the chat as `telegram:1000`
   (`nerva rooms chats <link id> telegram:1000`). `/whoami` in the chat shows its number.

From then on a message in that chat goes into the room at home, an agent there answers it, and the answer comes back into
the chat. Home needs no bot and never sees the bot's token. The laptop sees no key, model or memory of home.

- Whoever writes is a **guest** at home, you too: the message comes from another machine, and home cannot check who typed it.
  A guest has the tools you name in `llm.guest_tools`; what needs approval waits in home's inbox. Each chat has a
  conversation of its own there.
- A message is answered once, also when Telegram delivers it twice or the connection breaks in between.
- When home cannot be reached, the chat says that the message was not delivered. The laptop does not answer in its place.
- Commands such as `/status` are about the hub with the bot, and stay there.
- Each message counts against the calls per hour of the invitation.

To end it, empty the list under **chats…**.

## Hand a conversation over

With "hand conversations over to this hub" (`--allow sessions`) the invited hub can give one of its conversations away:
**Remote Members → pick a conversation → hand over** (`nerva rooms hand-over <link id> <conversation id>`). It goes on at the
other hub with everything that was said, up to the newest hundred messages, without the credentials in it.

It is in one place at a time. While it is there, the hub it left refuses a message in it and says where it is, also
a question about an image and a command that is a message to the model, such as `/plan`. Commands such as `/status` work, and
`/btw`, which adds nothing to it; `/retry` and `/branch` go on in a copy here. A message that waits unsent stays waiting. **take back**
(`nerva rooms take-back <conversation id>`) closes it there and brings it home as a new conversation with what was said
meanwhile; the old one goes to the archive.

If the other hub does not answer, **go on without it** opens the conversation here as it was. As soon as that hub answers again
it is told, and what was said there arrives as another conversation. If handing over breaks off half way, the conversation stays
closed here and says so; do the same step again, or take it back.

What the other hub may never do through any of this: read other rooms or chats, change a setting, or decide a card of yours.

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

One hub *holds* a room: only there can anybody write in it. The other keeps a copy. At no moment do both take messages,
also when they cannot reach each other.

- **Keep a copy.** With "keep a copy of the room" allowed, press **keep a copy here** on the other hub
  (`nerva rooms follow <link id>`). It is brought up to date twice a minute. The line beside the link says up to which
  message, and what is wrong when it cannot be. The room's approval floor comes with it: the copy never asks for less.
- **Take it over.** Open **Rooms → failover** on the other hub, tick the box and press **promote replica**
  (`nerva rooms promote <room id> --confirm`). This needs "take the room over when this hub is gone" in the invitation, which one
  hub at a time can have for a room.
  - When the hub that holds the room answers, it lets go of it first, and you go on with everything that was said.
  - When it does not answer, it may be off, or it may only be out of reach and still take messages. The hub in front of you cannot
    tell. If it is switched off, say so with **the other hub is switched off, take it** (`--holder-off`), and you go on at once. Say
    it only when it is true and stays true: if that hub runs after all, or is started again later and cannot reach this one, both
    could end up writing. There is no other way to that.
  - If you do not know, wait: see "a day of silence" below.
- **When the first hub comes back** it takes no message in the room before it has heard from the other one, half a minute at
  most. If the room was taken over, it becomes the copy and gets what was said meanwhile. Anything only it had is moved into a room
  of its own, named "… (only here)", so nothing said is lost. If the two logs no longer have one message in common, everything it
  had of the room goes there.
- **Give it back.** The same step on the first hub. It waits for the next round of the other, half a minute at most, which lets
  go first.
- **A day of silence.** A hub that holds a room which another may take over keeps to this: when it has not heard from that hub for a
  day, it takes no more messages in the room, and says so. From then on the other one may take it over without your word. Beside
  the link, **may take over after** changes the day to ten minutes, an hour or a week (`nerva rooms follow <link id> --wait-hours 1`).
  Short means that a room whose hub died is soon free; long means that a laptop may be away for as long without the room at home
  coming to a stop. A longer time that was agreed before runs out first.
- **Go on without the other hub.** When the room at home has stopped because the laptop is off, open **Rooms → failover** at home,
  promote it there and say that the other hub is switched off. Revoking the laptop, or ending the copy there, frees the room as
  soon as both have heard of it, unless the laptop has taken the room over by then.
- **Another hub in the laptop's place.** Revoke the laptop, then invite the new one. If the laptop is off and never hears of it, say so
  at home: `nerva rooms promote <room id> --confirm --holder-off`. Until then the laptop may still take the room over, so the new hub
  cannot, and the room at home stops after the agreed silence.
- **A long absence.** A room keeps its newest messages, about 800. A copy that missed more goes on from the oldest one the
  holder still has.

Every takeover has a number, one higher than the last, shown as *epoch*. A hub that asks with an older number is refused.
If both hold the room under one number, both stop as soon as they reach each other, and say so. That is so when you said on both that
the other is switched off, or promoted the room on the hub that held it already and the other one never heard of that.
Promote it once more on the one that should go on; what was written on the other is kept apart as above.

| What the page says | What it means |
|---|---|
| the other hub does not answer | it is off or cannot be reached; the copy goes on by itself when it is back |
| `copy_behind` | another hub took this room over and this copy lacks what was said there. Let it catch up first, or take it with what is here |
| `holder_may_write` | the hub that holds the room does not answer and may still take messages. Wait as long as it says, or say that it is switched off |
| `holder_unconfirmed` | this hub holds the room, but has not heard from the one that may take it over: since it was started, or for too long. It goes on by itself when that hub answers |
| `handed_over` | this hub let go of the room for the other one. If that did not take it, it goes on here at the next round |
| `stand_in_taken` | another hub may take this room over already. Revoke that one first. If you did and it is off for good, say so at home (above) |
| `out_of_order`, `room_went_back` | a message of the room is missing or came twice, or the room there is older than what you have read. Open it again |
| `copy_only` | you allowed a copy and no more. Invite the hub again, or take it anyway if the first hub is gone for good |
| `stale_epoch` | the room changed hands since you looked. Look again |
| `epoch_regression`, `room_is_owner` | the page you pasted has an older number than this hub knows, or this hub holds the room and the number is no newer. It changes nothing |
| `both_hold_it` | the page names another holder with the same number. Promote the room once more on the hub that should go on |
| the other hub took this membership back | invite it again |
| the two logs have nothing in common any more | the copy here is no copy of that room. **delete the copy…** beside the line takes it away, with anything only this hub has of the room, and copies the room again when it is followed |

**Rooms → delete the room…** or **delete the copy…** (`nerva rooms delete <room id> --confirm`) deletes a room from this hub.
Where this hub holds the room, its messages are gone for good. Without `--confirm` the command says what would go.

## Take part in a room of the other hub

You need no copy to talk in a room over there. Invite the hub with "write in the room and get answers" and "read what is said in
the room from then on" (`--allow message --allow read`); one works without the other.

On the hub that was invited, **Remote Members → room** beside the link opens it: what is said there, as it is said, and a line to
write in. `@` and a name asks that agent. In the terminal: `nerva rooms say <link id> "@friday when do we fly?"` and
`nerva rooms read <link id> --after 12 --wait 15`.

- **The order is that of the room.** Each message has its number there, each answer names the message it answers, and two
  messages of one member are answered one after the other. When a message is missing on the way, this hub says so and shows
  nothing out of its place. A message that is sent again, because the line broke, is one message.
- **What a member reads** is what people and agents say in this one room, from the moment you accepted its key. It reads nothing
  that was said before, no tool call, no step of a discussion, no description, and no other room or conversation. Its hub keeps none
  of it.
- **Whoever writes is a guest** at the hub with the room, as in a chat that is answered there (below). The agent goes on with a
  conversation of its own for that member. It knows the name and the description of the room, so write nothing there
  that the member may not hear. While somebody at another hub may read a room, the answers in it are given without your memory and
  profile, as in a group.
- **revoke** ends it at once, also an answer that is being written: nothing more leaves, and the room at home stays.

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

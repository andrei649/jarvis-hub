# Two hubs that work together

You may run more than one Nerva: one at home that is always on, one on a laptop. Each has its own data, keys and
approvals, and stays a hub of its own. This page is about what they can share, and how one of them takes over when
the other is gone. Two profiles on one computer count as two hubs as well.

It is off until you set `NERVA_ROOM_PEERS=1` on both and start them again.

## Invite the other hub

The hub that has something to share invites the other. You accept twice, once for each step that matters.

1. On the hub that shares: **Console → Remote Members**. Name the room and the member, give this hub's address as the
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
- **Give it back.** The same step on the first hub, after it has caught up.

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
| the other hub took this membership back | invite it again |

What the other hub may never do through this: read other rooms or chats, change a setting, or decide a card of yours.

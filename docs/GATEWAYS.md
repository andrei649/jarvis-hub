# Gateways: open another Nerva hub from this desktop

A gateway is another Nerva hub: a second one on this computer, one on a server with an `https`
address, or one you reach through SSH. You save it once in **Settings → Gateways** and then open
a window of the desktop (or of the browser HUD) on it.

Nothing connects by itself. Saving a gateway contacts nobody; a connection is made when you
test a gateway or open a window on it, and it ends when the window is no longer used. An update
you asked for is the one exception: it is followed until it ends, also after this hub restarts.

## Add, test, switch

1. **Add a gateway.** Choose where the hub is:

   | Kind | Address | What it needs |
   |---|---|---|
   | Remote | `https://nerva.example.net` (a path is fine) | A certificate this computer trusts. Plain `http` is refused: everyone on the way could read the access key. |
   | Through SSH | host, user, the hub's port there (8080) | An SSH key that signs in without a question, and a host key this computer trusts. |
   | On this computer | `http://127.0.0.1:8081` | Nothing else; only loopback addresses are accepted. |

   The **access key** is the other hub's `JARVIS_ADMIN_TOKEN`. Add **extra headers** only when
   something in front of that hub (an access proxy) asks for them.
2. **Test.** Two steps are shown separately: *Reach the hub*, then *Sign in*. Each failure says
   what to change and on which computer.
3. **Open** loads the window again on that hub, or **Make primary** opens new windows there.
   Both stay closed until a test has passed; making a gateway primary needs one from the last
   hour. Any change to the address, key or headers needs a new test and gives the primary role
   back to this hub. When a test of the primary gateway fails it stays primary, but new windows
   open this hub until it passes a test again.

While a window is on a gateway, a small bar on every page names it. **Use this hub** in that bar
leads back, also when the gateway no longer answers. **New windows open on** chooses between the
primary gateway and the last one used.

This hub is always in the list and cannot be removed.

## What the other hub must allow

- **Remote:** set `JARVIS_ADMIN_TOKEN` and `JARVIS_USER_TOKEN` there, put `https` in front of it
  and add its public name to `JARVIS_ALLOWED_HOSTS`
  ([PHONE_ACCESS.md](PHONE_ACCESS.md) describes these settings).
- **SSH:** the hub can keep listening on its own `127.0.0.1` only. Paste the machine's host key
  (`/etc/ssh/ssh_host_ed25519_key.pub`) into the gateway, or leave it empty when your
  `~/.ssh/known_hosts` already has it. The connection does not read your `~/.ssh/config`: the form
  offers the machines named there and copies their host, user, port and key file, and nothing
  else in that file counts. A machine reached through another one (`ProxyJump`) is not
  supported. Passwords are never asked for, and an unknown host key is refused, never accepted
  on first use. On Linux and macOS the local end is private to your user. On Windows it is a port on `127.0.0.1`, which
  other programs on the computer can also reach while the gateway is in use.

## Start a hub on another machine

For an SSH gateway you can also save the **folder of Nerva on that machine** (and a profile, when
that hub runs one). Then **Start** starts Nerva there when no hub answers on that port yet, and
tests the gateway. A hub that runs already is left as it is. While an update waits or runs there
and the hub does not answer, **Start** is refused for up to three minutes, because it may be restarting.

- Saving the folder is what allows it: without one, this hub never runs a command on that machine.
- What runs is fixed: the `serve.py` of that folder with the Python in its `.venv`, as the SSH
  user, on the hub port of the gateway. Nerva must be installed there first.
- The hub keeps running after you disconnect. It writes to
  `~/.local/state/nerva/hub-<port>.log` on that machine. Nothing starts it again after that
  machine restarts; use its own service for that.
- Linux and macOS only. Start a hub on a Windows machine there.

## Update another hub, or all of them

**Check for an update** lets the other hub look for new commits and shows what would change.
**Ask for the update** asks it for exactly the commit you saw. From there the other hub does what
it does for an update asked for on its own page: it checks that it trusts the commit, shows **its
own approval card**, makes a backup, restarts, checks itself, and goes back when the check fails.
**Open its approvals** leads to that card. This hub never approves it for you, and it needs the
same as any update there: a git installation and a trusted signing key or commit.

- The request is written down on this hub before it is sent, and sent once. When the connection
  breaks or this hub restarts in between, it asks the other hub whether the card is there and
  goes on from that.
- It is called done only when the other hub's own receipt says the update was verified.
- Other saved SSH gateways with the same machine, user and folder are profiles of the same
  installation. After a verified update they are restarted onto the new code, and each one has
  its own line: *runs the new code*, *not running*, or what went wrong. One whose approval mode
  asks first says so: accept the restart card on that hub. The backup covers the hub that was
  asked, not the data of the other profiles.
- When only you can go on (a refused key, a changed host key), this hub stops looking and says
  why. **Check again** goes on. It also stops looking two hours after you asked.
- **Update all** asks every saved hub that passed its test, once for each installation, and this
  hub. One that does not answer holds up nobody.
- This hub's log records which machine was asked, by address, with both commits and the outcome.
  With the Action Kernel on, starting and updating also need its `host.control` decision about
  that machine, under **Update all** too: one it refuses is not contacted, and the others are asked. So does
  the restart of another profile's hub after an update, at the moment it is due.

## How it works, and what stays where

- The page always comes from this hub. Its requests go to `/api/gateways/<id>/hub/...` on this
  hub, which adds the access key and passes them on. The browser never holds the key and never
  talks to the other hub.
- Keys and header values are encrypted on this hub (`<data>/gateways/gateway-access.enc`), are
  never returned by any route, and are tied to the address they were typed for.
- In a window on a gateway, **what you type and press goes to that hub**: it runs there, under
  that hub's guards, approvals and limits. This hub does not run remote work on its own, and its
  agents cannot use a gateway.
- An SSH connection that was quiet for a while must answer before a request is sent through it, so
  one that died while the computer slept is made again. It is never shared through a control
  socket (`ControlMaster`): that would leave a way in, already signed in, in a file on disk.
- Every gateway route needs the owner and a page of this hub.
- **This hub's emergency stop also stops gateways**: both the one on the desktop and `/pause`.
  While either is on, this hub contacts no gateway, starts no SSH connection and saves no new or
  changed gateway; what is open, including an answer that is still being written, ends within a
  second or two. If the stop cannot be read, it counts as on. You can still remove a gateway and
  go back to this hub. Work that already started on the other hub goes on there: in a window on a
  gateway, the stop button stops *that* hub.
- When the Action Kernel is on (`JARVIS_ACTION_KERNEL=1`; it is off by default), saving a gateway
  also needs its `admin.capability_issue` decision, and every request and SSH connection passes
  its egress check.
- The network monitor lists every request to a gateway and every SSH connection, with the name of
  the machine it goes to, also when the rules above stopped it. Requests inside an SSH connection
  are listed as `127.0.0.1`. Your blocked websites and the cloud metadata
  addresses are refused for gateways and for SSH hosts alike.
- Drafts, the selected chat and unsent messages are kept separately for each gateway.
- Removing a gateway or changing its address, key or headers ends its connections at once,
  including an answer that is still being written and an SSH connection that is still being made.
- An entry that cannot be trusted (a damaged or hand-edited file) is set aside and named on the
  page, not used and not deleted. A file that cannot be read at all is kept as
  `gateways.json.corrupt`.

## Not available on a gateway

- The other hub's own pages (`/os`, `/map`, the legacy HUD and `/workspace`): open them at that
  hub's own address.
- Live sockets: the task board refreshes on its timer instead, and the Hermes runtime's event
  stream shows as not connected.
- The mobile app and the command line do not use this list.

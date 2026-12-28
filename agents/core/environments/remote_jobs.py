"""remote_jobs.py: a program that goes on at a declared SSH machine while the hub is away (H588).

``terminal_run`` with ``background_minutes`` on an SSH target starts one. The start crosses the rail every
command crosses, and its record is kept by :class:`.processes.Processes` like that of a program on this
computer: the same list, reading, waiting and stopping. What is different is here:

* Nothing of it hangs on the connection. The machine gets a fixed script (:data:`START`) with the approved
  command as separate words. It starts the program and a small shell that watches over it: that shell ends
  the program with all it started at its time limit, once it printed more than it may, and when asked to.
  So the limits hold while the hub is off or the line is down.
* What it prints goes to a file of the account on that machine, ``~/.nerva-jobs/<random name>``. The hub reads
  on from the place where it stopped, also after a restart of the hub, and removes the folder at the end.
* A start is never repeated. When its answer is lost, the hub looks for the random name, which it chose and
  recorded before; where nothing began, it takes the name, so that a late start finds it taken.
* A machine that does not answer says nothing about its program. The record says that it is not known, and
  since when.

The far side needs a POSIX shell, ``setsid`` or ``perl``, and an account with a home folder. A program of
that account can undo all of this; give the target an account of its own. Answers are untrusted text: every
word of them is checked before it is used.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

from agents.core.env_config import env_flag

logger = logging.getLogger("jarvis.remote_jobs")

#: What a program may print when its request does not say, and the most a request may say.
OUTPUT_MB, MAX_OUTPUT_MB = 64, 1024
MB = 1024 * 1024
#: What one look brings at most.
LOOK_BYTES = MB
#: What one look or one stop may take, beside the time to connect.
ANSWER_SECONDS = 30
#: Seconds between two looks: while somebody reads or waits, and at most while nobody does.
NEAR, FAR = 1.5, 30.0
#: How long the hub goes on asking a machine that does not answer once the time limit of the program is over.
GIVE_UP_SECONDS = 24 * 3600

#: Shell functions of all three scripts. ``$d`` is the folder of the job, ``$id`` its name.
_SHARED = r"""
born() {
  if [ -r "/proc/$1/stat" ]; then
    { read -r line <"/proc/$1/stat"; } 2>/dev/null || return 1
    set -- ${line##*) }
    case $1 in Z|X) return 1 ;; esac
    echo "${20}"
  else
    ps -o lstart= -p "$1" 2>/dev/null | tr -d ' \n' | grep .
  fi
}
boot() { cat /proc/sys/kernel/random/boot_id 2>/dev/null || sysctl -n kern.boottime 2>/dev/null | tr -dc '0-9' | grep . || echo -; }
now() {
  if [ -r /proc/uptime ]; then read -r now rest </proc/uptime; now=${now%%.*}; else now=$(date +%s); fi
}
members() {
  if [ -r /proc/self/stat ]; then
    {
      for file in /proc/[0-9]*/stat; do
        { read -r line <"$file"; } 2>/dev/null || continue
        file=${file#/proc/}
        set -- ${line##*) }
        case $1 in Z|X) continue ;; esac
        [ "$4" = "$job" ] && echo "${file%/stat}"
      done
      grep -ls "NERVA_BACKGROUND_PROGRAM=$id" /proc/[0-9]*/environ 2>/dev/null | sed 's|^/proc/||; s|/environ$||'
    } | sort -u
  else
    ps -A -o pid= -o pgid= -o ppid= -o stat= | awk -v job="$job" '
      { group[$1] = $2; parent[$1] = $3; state[$1] = $4 }
      END {
        for (p in group) if (group[p] == job) mine[p] = 1
        do { more = 0; for (p in parent) if (!(p in mine) && (parent[p] in mine)) { mine[p] = 1; more = 1 } } while (more)
        for (p in mine) if (state[p] !~ /^Z/) print p
      }'
  fi
}
pause() { sleep 0.2 2>/dev/null || sleep 1; }
end_all() {
  if [ "$1" -gt 0 ]; then
    for p in $(members); do kill -TERM "$p" 2>/dev/null; done
    now; last=$((now + $1))
    while [ -n "$(members)" ]; do now; [ "$now" -ge "$last" ] && break; pause; done
  fi
  round=0
  while found=$(members); [ -n "$found" ] && [ "$round" -lt 15 ]; do
    for p in $found; do kill -KILL "$p" 2>/dev/null; done
    round=$((round + 1)); [ "$round" -gt 3 ] && pause
  done
  left=0; for p in $found; do left=$((left + 1)); done
}
bytes() { size=$({ wc -c <"$d/out"; } 2>/dev/null) || size=0; size=$((size)); }
put() { printf '%s\n' "$2" >"$d/$1.new" && mv -f "$d/$1.new" "$d/$1"; }
"""

#: What stays on the machine and holds the program to its limits. ``$1`` folder, ``$2`` seconds, ``$3`` bytes,
#: ``$4`` the account's umask, then the command.
_WATCH = _SHARED + r"""
d=$1 seconds=$2 most=$3 mask=$4; shift 4
id=${d##*/} job=-
mkdir "$d/began" 2>/dev/null || exit 0
now; first=$now; until=$((now + seconds))
: >"$d/out"
put watch "$$ $(born $$) $(boot)"
(
  if command -v setsid >/dev/null 2>&1; then
    (umask "$mask"; NERVA_BACKGROUND_PROGRAM=$id exec setsid -- "$@") </dev/null >>"$d/out" 2>&1 &
  else
    (umask "$mask"; NERVA_BACKGROUND_PROGRAM=$id exec perl -e 'use POSIX; POSIX::setsid(); exec { $ARGV[0] } @ARGV or do { print STDERR "$ARGV[0]: $!\n"; exit 127 }' "$@") </dev/null >>"$d/out" 2>&1 &
  fi
  put job "$! $(born $!)"
  wait $!
  put code $?
) &
why=-
while [ ! -e "$d/code" ]; do
  now; bytes
  if [ -s "$d/stop" ]; then why=$(cat "$d/stop")
  elif [ "$now" -ge "$until" ]; then why=time_limit
  elif [ "$size" -gt "$most" ]; then why=output_limit
  fi
  [ "$why" = - ] || break
  sleep 1
done
read -r job rest <"$d/job"
if [ "$why" = - ]; then end_all 0; else end_all 5; fi
tries=0
while [ ! -e "$d/code" ] && [ "$tries" -lt 10 ]; do pause; tries=$((tries + 1)); done
code=-; [ -e "$d/code" ] && read -r code <"$d/code"
bytes
if [ "$size" -gt "$most" ]; then
  [ "$why" = - ] && why=output_limit
  dd if=/dev/null of="$d/out" bs="$most" seek=1 2>/dev/null
fi
now
put end "$why $code $left $((now - first))"
"""

_HEAD = r"""
id=$1
say() { printf '\nnerva-job %s %s\n' "$id" "$*"; }
base=$HOME/.nerva-jobs d=$HOME/.nerva-jobs/$id
"""

#: ``$1`` name, ``$2`` seconds, ``$3`` bytes, ``$4`` folder, ``$5`` :data:`_WATCH`, then the command.
START = _HEAD + r"""
seconds=$2 most=$3 folder=$4 watch=$5; shift 5
[ -n "$HOME" ] && [ -d "$HOME" ] || { say refused no_home; exit 0; }
cd -- "$folder" 2>/dev/null || { say refused no_folder; exit 0; }
case $1 in -*) say refused not_found; exit 0 ;; esac
command -v "$1" >/dev/null 2>&1 || { say refused not_found; exit 0; }
command -v setsid >/dev/null 2>&1 || command -v perl >/dev/null 2>&1 || { say refused no_setsid; exit 0; }
mask=$(umask); umask 077
mkdir -p "$base" 2>/dev/null; chmod 700 "$base" 2>/dev/null
find "$base/." -name . -o -type d -prune -mtime +7 -exec rm -rf {} + 2>/dev/null
mkdir "$d" 2>/dev/null || { [ -d "$d" ] && say unsure || say refused no_room; exit 0; }
if command -v setsid >/dev/null 2>&1; then
  setsid sh -c "$watch" nerva-job "$d" "$seconds" "$most" "$mask" "$@" </dev/null >/dev/null 2>&1 &
else
  perl -e 'use POSIX; POSIX::setsid(); exec { $ARGV[0] } @ARGV' sh -c "$watch" nerva-job "$d" "$seconds" "$most" "$mask" "$@" </dev/null >/dev/null 2>&1 &
fi
tries=0
while [ ! -e "$d/job" ] && [ "$tries" -lt 25 ]; do sleep 0.2 2>/dev/null || { sleep 1; tries=$((tries + 4)); }; tries=$((tries + 1)); done
if [ -e "$d/job" ]; then say started; else say unsure; fi
"""

#: ``$1`` name, ``$2`` the place to read on from, ``$3`` how much at most, ``$4`` why it is to end or ``-``,
#: ``$5`` ``claim`` when it is not known whether it began.
LOOK = _SHARED + _HEAD + r"""
after=$2 limit=$3 why=$4 claim=$5
umask 077
if [ ! -d "$d/began" ]; then
  if [ "$claim" = claim ]; then
    [ -d "$d" ] && { pause; pause; pause; }
    mkdir -p "$base" 2>/dev/null; mkdir "$d" 2>/dev/null
    mkdir "$d/began" 2>/dev/null && put end 'never - 0 0'
  elif [ ! -d "$d" ]; then
    say absent - - 0 0 0 0; exit 0
  fi
fi
# It may be starting at this moment, and must not begin after it was said to be gone.
[ -e "$d/watch" ] || [ -s "$d/end" ] || { pause; pause; pause; }
state=running
look() {
  alive=no
  if [ ! -e "$d/watch" ]; then
    [ "$why" = - ] && alive=yes
  else
    read -r pid start booted <"$d/watch"
    [ "$booted" = "$(boot)" ] && [ "$(born "$pid")" = "$start" ] && alive=yes
  fi
  if [ -s "$d/end" ]; then state=ended; elif [ "$alive" = no ]; then state=gone; else state=running; fi
}
look
if [ "$why" != - ] && [ "$state" = running ]; then
  put stop "$why"
  now; last=$((now + 15))
  while [ "$state" = running ]; do now; [ "$now" -ge "$last" ] && break; pause; look; done
fi
if [ "$state" = gone ]; then
  # Nobody holds the program to its limits any more. Its number may be another program's by now.
  job=- start=
  [ -s "$d/job" ] && read -r job start <"$d/job"
  [ "$booted" = "$(boot)" ] && [ -n "$start" ] && [ "$(born "$job")" = "$start" ] || job=-
  end_all 5
  put end "gone - $left 0"
  state=ended
fi
said='- - 0 0'
[ "$state" = ended ] && read -r said <"$d/end"
bytes
count=$((size - after)); [ "$count" -lt 0 ] && count=0; [ "$count" -gt "$limit" ] && count=$limit
say "$state" "$said" "$size" "$count"
[ "$count" -gt 0 ] && tail -c "+$((after + 1))" "$d/out" | head -c "$count"
exit 0
"""

CLEAR = _HEAD + r"""
[ -s "$d/end" ] && rm -rf "$d"
rmdir "$base" 2>/dev/null
say cleared
"""

#: Why a start was refused by the machine: nothing ran.
REFUSED = {
    "no_home": ("remote_unsupported", "The account on {target} has no home folder, which a program in the background needs."),
    "no_folder": ("cwd_missing", "The folder is not on {target}, or its account may not open it."),
    "not_found": ("executable_not_found", "{target} has no such program."),
    "no_setsid": ("remote_unsupported", "{target} has neither setsid nor perl, which a program in the background needs."),
    "no_room": ("remote_unsupported", "The account on {target} could not make a folder for the program in its home folder."),
}
#: Said by the ssh client of this computer before a command could be sent.
_NOT_CONNECTED = re.compile(rb"(?m)^(ssh: connect to host |ssh: Could not resolve hostname |Host key verification failed"
                            rb"|[^\n]{0,200}: Permission denied \()")
#: What the machine may say of the end of a program (``never``: it did not begin, ``gone``: its watcher was ended).
ENDS = ("-", "never", "gone", "time_limit", "output_limit", "owner", "agent", "run", "estop")

_WHY_NOT = {
    "ssh_error": "the machine does not answer",
    "host_key_refused": "it shows another host key than the pinned one, so it may be another machine",
    "key_refused": "it does not take the key of this hub",
    "timeout": "the machine did not answer in time",
    "ssh_target_not_declared": "this hub no longer declares the machine",
    "other_machine": "its name is declared for another address or account now",
    "switched_off": "commands on other machines are switched off on this hub",
    "known_hosts_missing": "the file with the pinned host keys is missing",
    "identity_file_missing": "the key file of the machine is missing",
    "ssh_client_not_found": "this computer has no ssh client",
    "answer_invalid": "its answer could not be read",
}


class Unreachable(RuntimeError):
    """The machine did not answer; nothing is known of its program. ``never``: nothing was sent to it."""

    def __init__(self, reason: str, detail: str = "", *, never: bool = False) -> None:
        super().__init__(reason)
        self.reason, self.never = reason, never
        self.said = detail or _WHY_NOT.get(reason, reason.replace("_", " "))


def why_unreachable(answer: Mapping[str, Any]) -> Unreachable | None:
    """What kept an answer of ``SshTransport.exchange`` from coming, or None when the machine answered."""
    if not answer.get("reason"):
        return None
    out = answer.get("stdout") or b""
    before = None if out else _NOT_CONNECTED.search(answer.get("stderr") or b"")
    never = not out and ("exit_code" not in answer and answer["reason"] not in ("timeout", "output_too_large")
                         or before is not None)
    said = before[1] if before else b""
    return Unreachable("host_key_refused" if said.startswith(b"Host key") else "key_refused" if b"Permission denied" in said
                       else answer["reason"], str(answer.get("detail") or ""), never=never)


class StartRefused(RuntimeError):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def new_state(host: Any, output_mb: int | None) -> dict[str, Any]:
    """What is kept of a program elsewhere beside its record. ``read`` is the place in its output up to which the
    hub has kept it, ``log`` the sizes of what it kept then, ``asked`` why it is to end."""
    from agents.core.remote_checkpoint import _host_mark

    return {"host": _host_mark(host), "most": (output_mb or OUTPUT_MB) * MB, "read": 0, "log": [0, 0, 0], "began": False,
            "asked": "", "since": None, "code": "", "problem": "", "left": 0}


class Job:
    """One program on another machine, and the questions about it."""

    def __init__(self, name: str, target: str, host_mark: str) -> None:
        if re.fullmatch(r"[0-9a-f]{32}", name) is None:
            raise ValueError("the name of a job is 32 hexadecimal digits")
        self.name, self.target, self._host = name, target, host_mark

    def _transport(self) -> Any:
        """The way to the machine as the owner declares it now. Another machine under its name is not asked."""
        from agents.core.remote_checkpoint import _host_mark

        from .execution import SSH_HOST_FLAG
        from .ssh_transport import SshTransport
        from .target_config import TARGETS_FLAG

        if not env_flag(TARGETS_FLAG) or not env_flag(SSH_HOST_FLAG):
            raise Unreachable("switched_off")
        try:
            transport = SshTransport.from_env()
        except (OSError, TypeError, ValueError):
            raise Unreachable("ssh_target_not_declared") from None
        host = transport.host_for(self.target)
        if host is None:
            raise Unreachable("ssh_target_not_declared")
        if _host_mark(host) != self._host:
            raise Unreachable("other_machine")
        return transport

    async def _ask(self, transport: Any, script: str, *words: object, most: int = 0) -> tuple[list[str], bytes]:
        answer = await transport.exchange(self.target, ["sh", "-c", script, "nerva-job", self.name, *map(str, words)],
                                          timeout=transport.connect_timeout + ANSWER_SECONDS, max_stdout=most + 65_536)
        out = answer.get("stdout") or b""
        if (gone := why_unreachable(answer)) is not None:
            raise gone
        found = re.search(rb"(?m)^nerva-job " + self.name.encode() + rb" ([ -~]{1,200})\n", out)
        if found is None:
            raise Unreachable("answer_invalid")
        return found[1].decode("ascii").split(), out[found.end():]

    async def start(self, transport: Any, argv: list[str], folder: str, *, seconds: int, most: int) -> bool:
        """Start it with the *transport* that crossed the gates. False when it is not known whether it began.
        Raises :class:`StartRefused`, or :class:`Unreachable` with ``never``, when nothing ran."""
        try:
            words, _ = await self._ask(transport, START, seconds, most, folder, _WATCH, *argv)
        except Unreachable as gone:
            if gone.never:
                raise
            return False
        if words[0] == "refused" and words[-1] in REFUSED:
            reason, said = REFUSED[words[-1]]
            raise StartRefused(reason, f"{said.format(target=self.target)} Nothing ran.")
        return words == ["started"]

    async def look(self, after: int, *, why: str = "", claim: bool = False) -> dict[str, Any]:
        """How it is with it, and what it printed from *after* on. With *why* it is ended first."""
        transport = await asyncio.to_thread(self._transport)
        words, body = await self._ask(transport, LOOK, after, LOOK_BYTES, why or "-", "claim" if claim else "-", most=LOOK_BYTES)
        if (len(words) != 7 or words[0] not in ("running", "ended", "absent") or words[1] not in ENDS
                or not all(re.fullmatch(r"\d{1,15}", word) for word in words[3:])
                or re.fullmatch(r"-|\d{1,3}", words[2]) is None):
            raise Unreachable("answer_invalid")
        left, lasted, size, count = map(int, words[3:])
        if count > LOOK_BYTES or len(body) < count:
            raise Unreachable("answer_invalid")
        return {"state": words[0], "why": "" if words[1] == "-" else words[1], "code": None if words[2] == "-" else int(words[2]),
                "left": left, "lasted": lasted, "size": size, "output": body[:count]}

    async def clear(self) -> None:
        await self._ask(await asyncio.to_thread(self._transport), CLEAR)


class Away:
    """A program elsewhere that this hub follows. It stands where a :class:`.processes._Live` does."""

    def __init__(self, ident: str, job: Job, log: Any, state: dict[str, Any]) -> None:
        self.id, self.job, self.log, self.state = ident, job, log, state
        self.proc = None
        self.asked, self.near = state["asked"], 0.0
        self.wake, self.ended, self.looked = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.task: asyncio.Task | None = None
        self.listeners: list = []

    def come_near(self, seconds: float) -> None:
        """Somebody reads or waits: look at once, and often for a while."""
        self.near = max(self.near, time.monotonic() + seconds)
        self.wake.set()


def keep_from(log: Any, state: Mapping) -> None:
    """Take back what an earlier hub wrote to *log* after it last noted its place, so that nothing is there twice."""
    dropped, before, now = state["log"]
    if log._size(log.before) != before:              # the piece of then was closed since
        log.dropped, now = dropped + before, 0
    else:
        log.dropped = dropped
    if log._size(log.now) > now:
        with open(log.now, "r+b") as handle:
            handle.truncate(now)


async def follow(held: Any, live: Away, row: dict[str, Any]) -> None:
    """Until it ended and all it printed is here. When the hub stops, this stops and the program goes on. A fault of
    this computer (a full disk, a store that is locked) ends neither: it goes on from the place it last kept."""
    pause = NEAR
    while True:
        try:
            live.log._pending = b""
            await asyncio.to_thread(keep_from, live.log, live.state)
            return await _follow(held, live, row)
        except Exception:
            logger.warning("background program %s could not be followed for a moment", live.id, exc_info=True)
        live.wake.clear()
        await _rest(held, live, pause)
        pause = min(FAR, pause * 2)


async def _follow(held: Any, live: Away, row: dict[str, Any]) -> None:
    """What it prints, a stop, the stop switch, its limit."""
    state, at, pause = live.state, live.state["read"], NEAR
    while True:
        why = "" if live.asked else await asyncio.to_thread(held._why, row)
        live.asked = live.asked or why
        if live.asked != state["asked"]:              # a hub that starts again goes on asking for it
            state["asked"] = live.asked
            await asyncio.to_thread(note, held, live)
        live.wake.clear()
        try:
            found = await live.job.look(at, why=live.asked, claim=not state["began"])
        except Unreachable as gone:
            if state["since"] is None or state["problem"] != gone.said:
                state.update(since=state["since"] or held._clock(), code=gone.reason, problem=gone.said)
                await asyncio.to_thread(note, held, live)
            if held._clock() > max(row["ends_at"], state["since"]) + GIVE_UP_SECONDS:
                await _settle(held, live, row, "lost", "not_heard", None, held._clock())
                return
            pause = min(FAR * 2, max(NEAR, pause * 2))
        else:
            changed = state["since"] is not None or not state["began"]
            state.update(since=None, code="", problem="", left=found["left"], began=True)
            found["output"] = found["output"][:max(0, state["most"] - at)]       # the machine looks once a second
            if found["output"]:
                at += len(found["output"])
                await asyncio.to_thread(live.log.write, found["output"])
                state["read"] = at - len(live.log._pending)
                state["log"] = [live.log.dropped, live.log._size(live.log.before), live.log._size(live.log.now)]
                changed = True
            if changed:
                await asyncio.to_thread(note, held, live)
            if found["state"] != "running" and (at >= found["size"] or not found["output"]):
                await _over(held, live, row, found)
                return
            pause = 0 if len(found["output"]) == LOOK_BYTES else min(FAR, max(NEAR, pause * 1.5))
        live.looked.set()
        live.looked = asyncio.Event()
        if live.near > time.monotonic():
            pause = min(pause, NEAR)
        pause = min(pause, max(1.0, row["ends_at"] - held._clock())) if not live.asked else pause
        await _rest(held, live, pause)


async def _rest(held: Any, live: Away, seconds: float) -> None:
    """Wait for the next look. The stop switch and a reader do not wait for it."""
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0 and not live.wake.is_set():
        try:
            async with asyncio.timeout(min(1.0, left)):
                await live.wake.wait()
        except TimeoutError:
            if not live.asked and held._estop is not None and await asyncio.to_thread(_stopped, held):
                return


def _stopped(held: Any) -> bool:
    try:
        return bool(held._estop())
    except Exception:
        return True                                  # a stop switch that cannot be read is on


def note(held: Any, live: Away) -> None:
    held._set(live.id, remote=json.dumps(live.state), dropped=live.log.dropped)


async def _settle(held: Any, live: Away, row: dict[str, Any], *how: Any) -> None:
    await asyncio.to_thread(held._settle_away, live, row, *how)
    held._over_elsewhere(live, row)


async def _over(held: Any, live: Away, row: dict[str, Any], found: Mapping[str, Any]) -> None:
    now = held._clock()
    why = "gone" if found["state"] == "absent" else found["why"]
    status = {"": "exited", "never": "lost", "gone": "lost"}.get(why, "stopped")
    ended = now if status == "lost" or not found["lasted"] else min(now, row["started_at"] + found["lasted"])
    await _settle(held, live, row, status, {"never": "never_began", "gone": "watch_gone"}.get(why, why), found["code"], ended)
    try:
        await live.job.clear()
    except Exception as exc:                          # it ended and that is recorded, whatever becomes of its folder
        logger.info("the folder of background program %s is left on its machine (%s); a later start there removes it", live.id, exc)


__all__ = ["Away", "GIVE_UP_SECONDS", "Job", "MAX_OUTPUT_MB", "OUTPUT_MB", "StartRefused", "Unreachable", "follow",
           "keep_from", "new_state", "why_unreachable"]

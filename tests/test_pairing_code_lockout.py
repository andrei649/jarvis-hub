"""H497 — five wrong pairing codes close code checks for an hour.

The pairing code is the one credential a stranger can present without the owner
being asked: ``POST /api/channels/pairing/request`` is open by design, and the
sender id in its body is whatever the caller writes. Until this change the only
things between that door and the code were two RATES — five attempts per sender id
per ten minutes (the id is attacker-chosen, so it never binds) and ten code guesses
store-wide per ten minutes, kept in memory. A rate refills. Ten guesses every ten
minutes is 1,440 a day, a four-digit code is gone inside a week, and a restart
handed the guesser a fresh window.

What is pinned here is a LOCKOUT, the shape the audit row asks for:

  · the fifth wrong code closes code checks for one hour, however slowly the five
    arrived;
  · the lockout is consulted BEFORE the code is compared — while it holds, the
    right code is refused exactly like a wrong one and the KDF never runs, so a
    code that is already out there ("in flight") cannot be guessed past it;
  · attempts that are in flight at the same moment share the five: one more check
    is not started while the last of them are still being compared;
  · the count and the deadline are in the store file, so a restart resets neither;
  · the owner is never locked out of their own door: approving by hand and pairing
    links keep working, and setting a new code ends the lockout.

Hermetic: a ``tmp_path`` store, the module's clock replaced by one the test moves,
the real route handlers called directly. No network and no sleeping.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.channels import pairing as pairing_mod  # noqa: E402
from agents.core.channels.pairing import ALLOWED, PENDING, SenderPairing  # noqa: E402

CODE = "blue-heron-4417"        # synthetic: the code the owner handed out
NEW_CODE = "grey-otter-9031"    # synthetic: what the owner rotates to
WRONG = "not-the-code"
HOUR = 3600
#: What a wrong code has always been answered with. A locked-out attempt must be
#: answered with exactly this too: a different reply would tell a guesser when
#: guessing is worth resuming.
HELD = {"status": PENDING, "allowed": False}


class _Clock:
    """Stands in for the ``time`` module inside ``pairing.py``, which only ever
    calls ``time.time()``. Replacing the name there leaves the real clock alone for
    everything else (pytest-timeout, asyncio, the install-identity lock)."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _pairing_on(monkeypatch):
    """The gate itself is on, and no allowlist lets anybody through on the side."""
    monkeypatch.delenv("JARVIS_CHANNEL_PAIRING", raising=False)
    monkeypatch.delenv("TELEGRAM_ALLOWED_USER_IDS", raising=False)


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(pairing_mod, "time", fake)
    return fake


@pytest.fixture
def cheap_kdf(monkeypatch):
    """One PBKDF2 round instead of 240,000.

    The round count is the KDF's whole point and nothing to the lockout, and these
    tests compare well over a hundred codes. The store hashes and verifies through
    this one function, so records and compares stay consistent with each other;
    ``test_the_open_request_route_...`` runs the real thing end to end.
    """
    real = pairing_mod._stretch
    monkeypatch.setattr(pairing_mod, "_stretch",
                        lambda salt, value, rounds: real(salt, value, 1))


@pytest.fixture
def store_path(tmp_path):
    return tmp_path / "sender_pairing.json"


@pytest.fixture
def store(store_path, clock, cheap_kdf):
    opened = SenderPairing(store_path)
    opened.set_code(CODE)
    return opened


@pytest.fixture
def compares(store, monkeypatch):
    """Every code the store actually compares from here on, in order."""
    seen: list[str] = []
    inner = pairing_mod._stretch

    def counting(salt, value, rounds):
        seen.append(value)
        return inner(salt, value, rounds)

    monkeypatch.setattr(pairing_mod, "_stretch", counting)
    return seen


def _guess(store, count: int, *, tag: str = "guess", code: str = WRONG) -> list[dict]:
    """*count* presented codes, each from a sender id of its own — the way a guesser
    sidesteps the per-sender limit, and the reason the lockout is store-wide."""
    return [store.request("telegram", f"{tag}-{i}", code=code) for i in range(count)]


def _locked_for(store) -> int:
    return store.summary()["code_locked_for_s"]


# ── the contract: five wrong codes, one hour, checked first ──────────────────

def test_the_contract_is_five_wrong_codes_and_one_hour():
    """The two numbers the audit row names. Loosening either is a decision, not a tweak."""
    assert pairing_mod._MAX_CODE_FAILURES == 5
    assert pairing_mod._CODE_LOCKOUT_SECONDS == 3600


def test_the_fifth_wrong_code_closes_code_checks_and_the_right_code_is_then_refused(store):
    assert _guess(store, 4) == [HELD] * 4
    assert _locked_for(store) == 0                      # four is not five
    assert _guess(store, 1, tag="fifth") == [HELD]
    assert _locked_for(store) == HOUR

    late = store.request("telegram", "has-the-code", code=CODE)

    assert late == HELD, "the right code paired while code checks were locked"
    assert store.is_allowed("telegram", "has-the-code") is False
    # ...and what that sender is told is the truth: the owner can still let them in.
    held = store.gate_inbound("telegram", "has-the-code", code=CODE)
    assert held["allowed"] is False
    assert held["message"] == "Thanks — your message is awaiting approval by the owner."


def test_the_lockout_is_consulted_before_the_code_is_compared(store, compares):
    """"Before code checks", literally: while locked, nothing presented reaches the
    compare. A lockout applied after the compare would still have answered the
    right code with a pairing."""
    _guess(store, 5)
    assert compares == [WRONG] * 5                      # premise: those five were compared
    compares.clear()

    assert store.request("telegram", "has-the-code", code=CODE) == HELD
    assert _guess(store, 3, tag="still-guessing") == [HELD] * 3

    assert compares == [], "a code was compared while code checks were locked"


def test_a_sender_already_waiting_when_the_lockout_starts_is_held_through_it(store, clock):
    """In flight in the plainest sense: this sender knocked before the lockout, is
    sitting in the owner's pending list, and comes back with the right code while code
    checks are locked. Being on the list already is no way round the lockout."""
    assert store.request("telegram", "waiting") == HELD         # knocked, no code yet
    _guess(store, 5)

    assert store.request("telegram", "waiting", code=CODE) == HELD
    assert store.status("telegram", "waiting") == PENDING

    clock.advance(HOUR)
    assert store.request("telegram", "waiting", code=CODE)["paired_by"] == "code"


def test_the_lockout_lasts_one_hour_and_then_the_code_works_again(store, clock):
    _guess(store, 5)

    clock.advance(HOUR - 1)
    assert store.request("telegram", "a-second-early", code=CODE) == HELD
    assert _locked_for(store) == 1

    clock.advance(1)                                    # one hour after the fifth wrong code
    assert _locked_for(store) == 0
    on_time = store.request("telegram", "on-time", code=CODE)
    assert on_time["allowed"] is True and on_time["paired_by"] == "code"
    assert store.status("telegram", "on-time") == ALLOWED


def test_wrong_codes_days_apart_still_add_up_to_a_lockout(store, clock):
    """What separates a lockout from the rate limits that were already here: waiting
    does not refill it. A guesser who spaces the attempts out is counted all the same."""
    for day in range(4):
        _guess(store, 1, tag=f"day-{day}")
        clock.advance(24 * HOUR)
    assert _locked_for(store) == 0

    _guess(store, 1, tag="day-4")

    assert _locked_for(store) == HOUR
    assert store.request("telegram", "has-the-code", code=CODE) == HELD


def test_inventing_a_channel_name_per_guess_does_not_sidestep_the_lockout(store):
    """The channel in the body of the open route is as much the caller's choice as the
    sender id. A lockout kept per channel would hand out five fresh guesses for every
    name a guesser makes up, so there is one count for the whole store."""
    for index in range(5):
        assert store.request(f"made-up-channel-{index}", "guesser", code=WRONG) == HELD

    assert _locked_for(store) == HOUR
    assert store.request("telegram", "has-the-code", code=CODE) == HELD


def test_knocking_without_a_code_is_not_a_wrong_code(store):
    """Most strangers present no code at all. They are held for the owner exactly as
    before, and they must never add up to a lockout for the people who hold the code."""
    _guess(store, 4)                                    # one short of the lockout
    for index in range(20):
        assert store.request("telegram", f"plain-{index}") == HELD
        assert store.request("telegram", f"blank-{index}", code="") == HELD

    assert _locked_for(store) == 0
    assert store.request("telegram", "phone", code=CODE)["paired_by"] == "code"


def test_four_wrong_codes_do_not_lock_and_a_correct_code_clears_the_count(store, clock):
    """Someone who mistypes and then gets it right has proven they hold the code; their
    slips must not sit in the count waiting to lock the next person out."""
    _guess(store, 4)
    assert store.request("telegram", "phone", code=CODE)["paired_by"] == "code"

    clock.advance(601)                                  # a fresh guess-budget window
    _guess(store, 4, tag="typo")

    assert _locked_for(store) == 0, "slips from before a successful pairing still counted"
    assert store.request("telegram", "tablet", code=CODE)["paired_by"] == "code"


def test_guessing_through_the_lockout_neither_extends_it_nor_counts_afterwards(store, clock):
    _guess(store, 5)
    clock.advance(HOUR // 2)
    _guess(store, 5, tag="mid-lockout")                 # never compared, so never counted
    assert _locked_for(store) == HOUR // 2              # the deadline did not move

    clock.advance(HOUR // 2)
    assert _locked_for(store) == 0
    _guess(store, 4, tag="afterwards")                  # four fresh ones: a clean count
    assert _locked_for(store) == 0
    assert store.request("telegram", "phone", code=CODE)["paired_by"] == "code"


# ── attempts in flight at the same moment ────────────────────────────────────

@pytest.mark.parametrize("already_wrong", [0, 3])
def test_checks_in_flight_share_the_five_and_one_more_is_not_started(
    store, monkeypatch, already_wrong,
):
    """The lockout has to bind on attempts that overlap, not only on ones that queue.

    Checked one after another, the sixth attempt meets a lockout the fifth has
    already set. Checked at the same time — and a compare costs tens of
    milliseconds of KDF, the first thing anyone would move off the event loop —
    six attempts would each look, find no lockout yet, and all be compared. So a
    check takes one of the five places BEFORE it compares, and an attempt that
    finds them all taken is not compared at all.

    The wrong guesses are parked inside the compare here, so they are in flight
    together and none has failed yet. The attempt that arrives next carries the
    RIGHT code.
    """
    _guess(store, already_wrong, tag="earlier")
    in_flight = 5 - already_wrong
    entered = threading.Semaphore(0)        # one release per compare that has started
    gate = threading.Semaphore(0)           # one release lets one parked compare finish
    finished = threading.Semaphore(0)       # one release per attempt that has returned
    inner = pairing_mod._stretch
    compared: list[str] = []

    def parked(salt, value, rounds):
        compared.append(value)
        if value.startswith("racing-"):
            entered.release()
            assert gate.acquire(timeout=10), "the test never let this compare finish"
        return inner(salt, value, rounds)

    monkeypatch.setattr(pairing_mod, "_stretch", parked)
    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def attempt(index: int) -> None:
        try:
            results[f"racer-{index}"] = store.request(
                "telegram", f"racer-{index}", code=f"racing-{index}")
        except BaseException as exc:        # surfaced below; a dead thread proves nothing
            errors.append(exc)
        finally:
            finished.release()

    workers = []
    for index in range(in_flight):          # started one by one: only the compares overlap
        worker = threading.Thread(target=attempt, args=(index,), daemon=True)
        worker.start()
        workers.append(worker)
        assert entered.acquire(timeout=10), f"attempt {index} never reached the compare"

    # Every remaining place is taken by a check that has not failed yet: no lockout is
    # set, and still the right code must not be looked at.
    assert _locked_for(store) == 0
    assert store.request("telegram", "has-the-code", code=CODE) == HELD
    assert CODE not in compared, "one more check was started while the last places were in flight"

    for _ in workers:                       # let them fail one at a time
        gate.release()
        assert finished.acquire(timeout=10)
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive()

    assert errors == []
    assert results == {f"racer-{i}": HELD for i in range(in_flight)}
    assert _locked_for(store) == HOUR       # all of them were wrong: that makes five
    assert store.request("telegram", "has-the-code-again", code=CODE) == HELD
    assert CODE not in compared


# ── a restart resets nothing ─────────────────────────────────────────────────

def test_a_restart_resets_neither_the_count_nor_the_lockout(store, store_path, clock):
    _guess(store, 3)

    reopened = SenderPairing(store_path)                # the hub restarted, three on record
    _guess(reopened, 1, tag="fourth")
    assert _locked_for(reopened) == 0
    _guess(reopened, 1, tag="fifth")
    assert _locked_for(reopened) == HOUR

    again = SenderPairing(store_path)                   # and restarted once more, locked
    assert _locked_for(again) == HOUR
    assert again.request("telegram", "has-the-code", code=CODE) == HELD
    clock.advance(HOUR)
    assert again.request("telegram", "has-the-code-later", code=CODE)["paired_by"] == "code"


def test_a_wrong_code_is_counted_on_disk_before_the_check_returns(store, store_path):
    """The count is written where it is decided, not left to whatever the caller happens
    to save next: a caller that did not save would hand the next restart a clean count."""
    assert store._check_code(WRONG) is False

    on_disk = json.loads(store_path.read_text(encoding="utf-8"))
    assert on_disk["code_lockout"] == {"failures": 1, "until": 0.0}


def test_the_store_file_keeps_a_count_and_a_deadline_and_never_a_guess(store, store_path, clock):
    """A wrong guess is very often most of the right code — one slipped key. Counting
    it must not mean writing it down."""
    _guess(store, 2)
    on_disk = json.loads(store_path.read_text(encoding="utf-8"))
    assert on_disk["code_lockout"] == {"failures": 2, "until": 0.0}

    _guess(store, 3, tag="more")
    raw = store_path.read_text(encoding="utf-8")
    assert json.loads(raw)["code_lockout"] == {"failures": 0, "until": clock.now + HOUR}
    assert WRONG not in raw and CODE not in raw
    # the code's own record is untouched by any of it (tests/test_pairing_secrets_at_rest.py)
    assert set(json.loads(raw)["code"]) == {"salt", "hash", "kdf", "rounds"}


# ── the owner is never locked out of their own door ──────────────────────────

def test_the_owner_can_still_let_people_in_while_code_checks_are_locked(store, clock):
    _guess(store, 5)

    # a stranger who presents no code is held exactly as before: not dropped, not throttled
    assert store.request("telegram", "plain-stranger") == HELD
    # the owner approves by hand
    store.approve("telegram", "has-the-code")
    assert store.is_allowed("telegram", "has-the-code") is True
    # and a pairing link — 192 random bits, not a code anyone can guess — still redeems
    link = store.mint_deeplink(now=clock.now)
    assert store.redeem_deeplink(link["token"], "telegram", "42", now=clock.now + 1)["ok"] is True
    assert _locked_for(store) == HOUR                   # none of that touched the lockout


def test_setting_a_new_code_ends_the_lockout_and_starts_a_clean_count(store):
    """The owner's way out, and it needs the admin route: a new code is a new secret,
    and wrong guesses at the old one say nothing about it."""
    _guess(store, 5)

    store.set_code(NEW_CODE)

    assert _locked_for(store) == 0
    assert store.request("telegram", "old-code", code=CODE) == HELD        # no longer the code
    assert store.request("telegram", "phone", code=NEW_CODE)["paired_by"] == "code"


def test_clearing_the_code_clears_the_lockout_with_it(store, store_path):
    _guess(store, 5)
    store.set_code(None)
    assert _locked_for(store) == 0
    assert json.loads(store_path.read_text(encoding="utf-8"))["code_lockout"] == {
        "failures": 0, "until": 0.0}
    # and with no code set there is nothing to guess, so nothing is counted
    assert _guess(store, 6, tag="no-code-set") == [HELD] * 6
    assert _locked_for(store) == 0


# ── the deadline is wall-clock time, and the file can be wrong ───────────────

def test_a_deadline_further_away_than_an_hour_is_cut_back_to_an_hour(store, clock):
    """A clock that was wrong when the fifth wrong code arrived and has been corrected
    since (or a hand-edited file) would otherwise strand the door for as long as the
    clock had been off. Never shorter than what is left, never longer than an hour."""
    _guess(store, 5)
    clock.advance(-10 * 24 * HOUR)                      # the clock is stepped back ten days

    assert _locked_for(store) == HOUR                   # an hour from now, not ten days
    assert store.request("telegram", "early", code=CODE) == HELD
    clock.advance(HOUR)
    assert store.request("telegram", "on-time", code=CODE)["paired_by"] == "code"


@pytest.mark.parametrize("stored", [
    "soon", 7, None, [], {"failures": "many", "until": "later"},
    {"failures": True, "until": float("nan")}, {"failures": -3, "until": -1.0},
    {"failures": 2.5, "until": float("inf")},
    {"failures": 0, "until": 10 ** 400},                # JSON holds integers no float can
])
def test_unreadable_lockout_state_never_crashes_startup(store_path, clock, cheap_kdf, stored):
    """``JsonStore`` promises a bad file never stops the hub from starting. Lockout state
    that cannot be read is read as none: the door is as it was before the state existed."""
    SenderPairing(store_path).set_code(CODE)
    doc = json.loads(store_path.read_text(encoding="utf-8"))
    doc["code_lockout"] = stored
    store_path.write_text(json.dumps(doc), encoding="utf-8")

    opened = SenderPairing(store_path)                  # must not raise

    assert _locked_for(opened) == 0
    assert opened.request("telegram", "phone", code=CODE)["paired_by"] == "code"


def test_a_stored_count_past_the_limit_cannot_refuse_code_checks_forever(
    store_path, clock, cheap_kdf,
):
    """A count at or past five with no deadline would refuse every check and leave
    nothing that could fail a fifth time to start the hour. It is read as "one short"."""
    SenderPairing(store_path).set_code(CODE)
    doc = json.loads(store_path.read_text(encoding="utf-8"))
    doc["code_lockout"] = {"failures": 99, "until": 0}
    store_path.write_text(json.dumps(doc), encoding="utf-8")

    opened = SenderPairing(store_path)

    assert _locked_for(opened) == 0
    _guess(opened, 1)                                   # the very next wrong code locks
    assert _locked_for(opened) == HOUR
    clock.advance(HOUR)
    assert opened.request("telegram", "phone", code=CODE)["paired_by"] == "code"


# ── what the owner and the stranger each see ─────────────────────────────────

def test_engaging_the_lockout_is_logged_once_and_names_no_code_and_no_sender(store, caplog):
    with caplog.at_level(logging.DEBUG):
        _guess(store, 5, tag="sender-id-7731")
        store.request("telegram", "has-the-code", code=CODE)

    warnings = [rec for rec in caplog.records
                if rec.name == pairing_mod.__name__ and rec.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "locked" in warnings[0].getMessage()
    assert CODE not in caplog.text and WRONG not in caplog.text
    assert "sender-id-7731" not in caplog.text          # sender ids are attacker-chosen


def test_a_sender_record_with_a_made_up_status_cannot_shadow_the_lockout_reading(
    store, store_path,
):
    """The summary counts senders by whatever status their record carries. A record in
    a damaged or hand-edited file must not be able to replace what the owner reads."""
    _guess(store, 5)
    doc = json.loads(store_path.read_text(encoding="utf-8"))
    doc["senders"]["telegram:odd"] = {
        "channel": "telegram", "sender_id": "odd", "status": "code_locked_for_s"}
    store_path.write_text(json.dumps(doc), encoding="utf-8")

    assert _locked_for(SenderPairing(store_path)) == HOUR


def test_the_open_request_route_is_bound_by_the_lockout_and_the_owner_can_see_it(
    store_path, monkeypatch,
):
    """End to end on the door a stranger really reaches, with the real KDF and the real
    clock: five wrong codes in the body, then the right one."""
    from agents.core.routers import pairing as routes

    real_store = SenderPairing(store_path)
    real_store.set_code(CODE)
    monkeypatch.setattr(routes, "_get_sender_pairing", lambda: real_store)

    def knock(sender_id: str, code: str) -> dict:
        body = routes.PairingRequestBody(channel="telegram", sender_id=sender_id, code=code)
        response = asyncio.run(routes.pairing_request(body))
        assert response.status_code == 200
        return json.loads(response.body)

    for index in range(5):
        assert knock(f"guess-{index}", WRONG) == {"status": "pending", "allowed": False}
    assert knock("has-the-code", CODE) == {"status": "pending", "allowed": False}
    assert real_store.is_allowed("telegram", "has-the-code") is False

    summary = json.loads(asyncio.run(routes.pairing_list()).body)["summary"]    # admin-guarded
    assert HOUR - 60 < summary["code_locked_for_s"] <= HOUR


def test_nerva_pairing_list_says_when_code_checks_are_locked(store, clock, monkeypatch):
    """Nothing in a locked-out reply says "locked" — on purpose — so the owner needs
    somewhere to read it. ``nerva pairing list`` prints it above the senders."""
    from agents.cli.nerva import EXIT_OK
    from tests.test_nerva_cli_pairing import _RouteHub, _run

    hub = _RouteHub(store, monkeypatch)
    code, out, _err = _run(["pairing", "list"], hub)
    assert code == EXIT_OK and "pairing code locked" not in out    # nothing to say while open

    _guess(store, 5)
    clock.advance(90)
    code, out, _err = _run(["pairing", "list"], hub)

    assert code == EXIT_OK
    assert "pairing code locked for 59 more min" in out
    assert "approve" in out and "set a new code" in out            # the two ways forward
    code, out, _err = _run(["pairing", "list", "--json"], hub)
    assert code == EXIT_OK and json.loads(out)["summary"]["code_locked_for_s"] == HOUR - 90

"""The providers of search memory: what each one is, where it keeps things, and the rules for one
outside this computer (H289, H431, H432, H600).

``PROVIDERS`` is what an owner can choose from, in the registry all kinds of providers share. The
names are the hub's own and nothing found in a folder or a skill can add or replace one. The manager,
the check before a choice and a move all take the store from there. A provider's life has the same steps for all of them:
*chosen* (``nerva memory provider`` or the memory page), *opened* at a start or by a move, *asked*
(add, search, correct, delete), *exported* (every store lists what it holds with ``every``), and *left*: what it
held is copied to the next one and erased there.

A provider that is a service of its own (``service``) never stands alone. :class:`Beside` keeps a
file on this computer next to it. While the service does not answer, or while the owner has not
agreed to its address, a new text is kept in that file and found there; nothing is lost and nothing
is sent. When the service answers again it gets what waited. A deletion it could not do is written
down (:class:`Places`) and done before anything else, and until then nobody is told it is gone.

The owner can take the yes back at any time, and the running hub obeys at its next request: no text
and no question goes there. What is there already can still be deleted, exported and brought back.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..env_config import env_str
from ..media_providers import ProviderBase, ProviderRegistry
from ..paths import data_path, profile_name
from ..persistence import JsonStore
from .store import InMemoryVectorStore, VectorRecord, VectorStore

logger = logging.getLogger("jarvis.memory.providers")


@dataclass(frozen=True)
class Provider(ProviderBase):
    """A row an owner can choose: its facts, how it is opened and what keeps it from working."""

    provider_id: str
    #: Where the texts are, in the owner's words.
    place: str
    #: They are still there after a restart.
    keeps: bool
    #: A program of its own that texts are sent to, not a part of this hub.
    service: bool = False
    #: Texts are kept, and found by their words, before an embedding model has read them.
    words: bool = False
    #: The variables that say how to reach it.
    needs: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.provider_id

    @property
    def kind(self) -> str:
        return "memory"

    def get_setup_schema(self) -> dict:
        return {"name": self.name, "badge": "service" if self.service else "local", "tag": self.place,
                "env_vars": [{"key": key} for key in self.needs]}

    def address(self) -> str:
        """Where the service is; ``""`` for a store of the hub's own."""
        return ""

    def open(self, manager: Any) -> VectorStore:
        """The store of the hub's :class:`MemoryManager`, which owns the paths and the embedding model."""
        raise NotImplementedError

    def why_not(self, chosen_in_the_environment: bool) -> str | None:
        """Why it would not store or find anything now, in the owner's words, or None."""
        return None

    def is_available(self) -> bool:
        """Set up as far as this computer can tell; nothing is asked of a service."""
        return refusal(self.name) is None


class SqliteProvider(Provider):
    def open(self, manager: Any) -> VectorStore:
        return manager._init_sqlite()

    def why_not(self, chosen_in_the_environment: bool) -> str | None:
        from ..ingestion.embedder import Embedder
        from .provider_check import embeds_as_configured

        if embeds_as_configured(Embedder.from_env()):
            return None
        return ("The embedding model is not set up as EMBED_BACKEND says, so the local store would not open. "
                "Check EMBED_BACKEND, EMBED_MODEL and the model's address.")

    def is_available(self) -> bool:
        return self.why_not(False) is None


class HubMemoryProvider(Provider):
    def open(self, manager: Any) -> VectorStore:
        from ..ingestion.embedder import vector_size

        return InMemoryVectorStore(dimension=vector_size())


class QdrantProvider(Provider):
    def address(self) -> str:
        return env_str("QDRANT_URL", "http://localhost:6333")

    def open(self, manager: Any) -> VectorStore:
        return manager._init_qdrant()

    def why_not(self, chosen_in_the_environment: bool) -> str | None:
        """One request asks how the collection is made; no text is read or sent."""
        from ..ingestion.embedder import vector_size
        from .qdrant_store import QdrantVectorStore

        refused = refusal(self.name, chosen_in_the_environment)
        if refused:
            return refused
        qdrant = QdrantVectorStore(self.address(), collection(), vector_size())
        try:
            return qdrant.trouble()
        finally:
            qdrant.close()


PROVIDERS: ProviderRegistry[Provider] = ProviderRegistry((
    SqliteProvider("sqlite", "a file in this profile, on this computer", keeps=True, words=True),
    HubMemoryProvider("memory", "this hub's memory, empty after a restart", keeps=False),
    QdrantProvider("qdrant", "a Qdrant service", keeps=True, service=True, needs=("QDRANT_URL",)),
))


def provider(name: Any) -> Provider | None:
    """The store an owner calls *name*, or None: "off", or no store Nerva has."""
    return PROVIDERS.get("memory", name)

#: How long a service that did not answer is left alone, in seconds.
RETRY_S = 30.0
#: The deletion of all that a service holds of this profile.
EVERYTHING: dict = {"all": True}
#: The setting that holds the address the owner agreed to, for a service on another computer.
CONSENT = ("memory", "provider_consent")


def host_of(url: str) -> str:
    """``name:port`` of an address, without the user and password it may hold."""
    at = urlsplit(url)
    return f"{(at.hostname or 'unknown').lower()}:{at.port or (443 if at.scheme == 'https' else 80)}"


def leaves_this_computer(url: str) -> bool:
    from ..llm.model_setup import is_loopback_url

    return not is_loopback_url(url)


def address(name: str) -> str:
    """Where the service *name* is, as this profile is set up; ``""`` for a store of the hub's own."""
    found = provider(name)
    return found.address() if found else ""


#: The one collection every profile used to share.
SHARED = "jarvis_memory"


def collection() -> str:
    """Each profile writes to a collection of its own: two profiles on one service never read each
    other. The default one keeps the name it always had, and ``QDRANT_COLLECTION`` names another."""
    profile = profile_name()
    return env_str("QDRANT_COLLECTION", "") or (SHARED if profile in (None, "", "default") else f"{SHARED}_{profile}")


def refusal(name: str, chosen_in_the_environment: bool = False) -> str | None:
    """Why nothing may be sent to *name* yet, or None. A service on another computer needs the
    owner's yes to that very address: the one they wrote beside ``VECTOR_BACKEND`` in the hub's own
    environment, or the one they confirmed when they chose it."""
    url = address(name)
    if not url or not leaves_this_computer(url) or chosen_in_the_environment:
        return None
    from ..settings_db import get_value

    host = host_of(url)
    if str(get_value(*CONSENT, "") or "").strip().lower() == host:
        return None
    return (f"Qdrant at {host} is on another computer and you have not agreed to send search memory there. Until you do, "
            f"it is kept in a file on this computer. To agree: nerva memory provider qdrant --allow {host}")


def withdraw() -> tuple[str, bool]:
    """Take the yes back: the address it was for (``""`` when there was none), and whether the hub's own
    environment, which only the owner can edit, still agrees to a service on another computer."""
    from ..settings_db import get_value, put_category
    from .provider_check import next_start

    was = str(get_value(*CONSENT, "") or "").strip()
    put_category(CONSENT[0], {CONSENT[1]: ""})
    store, source = next_start()
    return was, source == "VECTOR_BACKEND" and (found := provider(store)) is not None and found.service \
        and leaves_this_computer(address(store))


def put_back(before: str, host: str) -> None:
    """What was to follow the yes to *host* failed: the yes of *before* counts again, unless the owner
    took this one back meanwhile."""
    from ..settings_db import get_value, put_category

    if str(get_value(*CONSENT, "") or "") == host:
        put_category(CONSENT[0], {CONSENT[1]: before})


def agreement(name: str, chosen_in_the_environment: bool) -> str:
    """Which yes lets texts go to the service *name* on another computer: ``environment`` (taking back
    the saved one changes nothing then), ``setting``, or ``""`` for none."""
    if chosen_in_the_environment:
        return "environment"
    return "setting" if refusal(name) is None else ""


class DeletedLater(RuntimeError):
    """The service could not delete it now. It is out of every search, and deleted when it answers."""


class Places(JsonStore):
    """The services that hold texts of this profile, and the deletions they still owe.

    A place is written down before the first text is sent there, so a provider the owner left, or
    one that was off when they deleted something, is never forgotten about. One that was only configured
    and never answered is written down too, ``seen: false``: nobody knows whether it holds anything."""

    emptied_by_forget = False       # ``after_forget``: a service that may still hold texts stays named

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(data_path("cognition", "search_memory_places.json") if path is None else path)

    def _serialize(self):
        return {"places": self._places}

    def _deserialize(self, raw) -> None:
        rows = raw.get("places") if isinstance(raw, dict) else None
        self._places = {
            key: {**row, "owes": [o for o in row.get("owes") or [] if isinstance(o, dict)]}
            for key, row in (rows.items() if isinstance(rows, dict) else ())
            if isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ("provider", "url", "collection"))}

    @staticmethod
    def key(url: str, name: str) -> str:
        return f"{host_of(url)}/{name}"

    def note(self, provider: str, url: str, name: str, *, seen: bool = True) -> None:
        key = self.key(url, name)
        with self._lock:
            row = self._places.get(key)
            if row is None:
                self._places[key] = {"provider": provider, "url": url, "collection": name, "since": time.time(),
                                     "owes": [], "seen": seen}
            elif seen and row.get("seen") is False:
                row["seen"] = True
            else:
                return
            self._save()

    def give_up(self, key: str) -> None:
        """The owner says this service is gone for good: nothing waits for it any more."""
        with self._lock:
            if self._places.pop(key, None) is not None:
                self._save()

    def owe(self, key: str, *deletions: dict) -> None:
        """Write down deletions: ``{"all": true}``, ``{"id": …}`` or ``{"where": [key, value]}``."""
        with self._lock:
            row = self._places.get(key)
            if row is None or EVERYTHING in row["owes"]:
                return
            new = [what for what in deletions if what not in row["owes"]]
            if new:
                row["owes"] = [EVERYTHING] if EVERYTHING in new else [*row["owes"], *new]
                self._save()

    def paid(self, key: str, what: dict) -> None:
        with self._lock:
            row = self._places.get(key)
            if row is not None and what in row["owes"]:
                row["owes"].remove(what)
                if what == EVERYTHING:             # nothing of this profile is there any more
                    del self._places[key]
                self._save()

    def after_forget(self) -> None:
        """The files were swept: write down again the places, and what they still owe."""
        with self._lock:
            if self._places:
                self._save()

    def owed(self, key: str) -> list[dict]:
        with self._lock:
            return list((self._places.get(key) or {}).get("owes", ()))

    def rows(self) -> dict[str, dict]:
        with self._lock:
            return {key: {**row, "owes": list(row["owes"])} for key, row in self._places.items()}


def holding(row: dict | None) -> str:
    """How sure it is that the place *row* has texts of this profile, in the owner's words."""
    return "may still hold" if (row or {}).get("seen") is False else "still holds"


def pay(store: VectorStore, owes: list[dict], done: Callable[[dict], None]) -> None:
    """Do the deletions *store* still owes, each checked there; raises at the first it cannot do."""
    for what in owes:
        if what == EVERYTHING:
            store.clear()
        elif "id" in what:
            store.remove_verified(what["id"])
        else:
            store.remove_where(*what["where"])
        done(what)


class Beside(VectorStore):
    """A service with a file on this computer beside it (see the module)."""

    def __init__(self, service: VectorStore, local: Any, places: Places, *,
                 refused: Callable[[], str | None] = lambda: None):
        self.service, self.local, self.places = service, local, places
        self.dimension = service.dimension
        self.url, self.collection = service.url, service.collection       # what a reviewer is told
        self._refused = refused                   # asked before each use: the owner can take the yes back
        self.key = Places.key(self.url, self.collection)
        self._down: str | None = None
        self._ask_again = 0.0                     # a service that is off is not asked at every turn
        self._waits = True                        # whether the file may hold something
        self._older: str | None = None            # the shared collection of earlier versions, when it has texts
        self._looked = False
        self.waited: list[dict] = []              # what waited here when a move began (see take_back)

    # ── what the owner is told ──
    @property
    def refused(self) -> str | None:
        """Why nothing may be sent to the service now, or None."""
        return self._refused()

    @property
    def problem(self) -> str | None:
        """Why the service is not used now, for the memory page."""
        refused = self.refused
        if refused and self.key not in self.places.rows():
            return refused
        kept = len(self.local)
        waits = f" {kept} of your texts wait here for it." if kept else ""
        owes = len(self.places.owed(self.key))
        waits += f" It still owes {owes} deletion{'s' if owes != 1 else ''}, done first when it answers." if owes else ""
        if refused:
            return (f"{refused}. What was sent there before is still there and is not searched. To bring it back and "
                    f"erase it there: nerva memory move sqlite.{waits}")
        if self._down:
            return f"{self._down} Until it answers, search memory is kept in a file on this computer.{waits}"
        return getattr(self.service, "problem", None) or self._older

    # ── the service, or the file while it cannot be used ──
    def _ready(self, *, now: bool = False) -> bool:
        """Whether texts and questions may go to the service now, and it answers."""
        if self.refused:
            if self.places.owed(self.key):         # a deletion needs no yes
                self._answers(now=now)
            return False
        return self._answers(now=now)

    def _answers(self, *, now: bool = False) -> bool:
        """Whether the service answers. One that did not is left alone for half a minute, unless it
        is asked for *now*."""
        if not now and time.monotonic() < self._ask_again:
            return False
        self._down = self.service.trouble()
        self._ask_again = time.monotonic() + RETRY_S if self._down else 0.0
        if not self._down:
            self._catch_up()
        return not self._down

    def _holds(self) -> bool:
        """Whether the service may hold texts of this profile. A version before :class:`Places` wrote
        nothing down, so one that was not seen since the start is looked at; while it does not answer
        it counts as holding some. One the owner never agreed to is not asked."""
        if self.key not in self.places.rows() and not self._looked and not self._ready(now=True) and not self.refused:
            self.places.note("qdrant", self.url, self.collection, seen=False)
        return self.key in self.places.rows()

    def _catch_up(self) -> None:
        """Let the service delete what it still owes, then give it what waited here. What it refuses
        stays owed, or stays here."""
        if not self._looked:
            self._looked, self._older = True, self._left_in_the_shared_one()
            count = getattr(self.service, "texts_in", None)
            if callable(count) and count(self.collection):
                self.places.note("qdrant", self.url, self.collection)
        try:
            pay(self.service, self.places.owed(self.key), lambda what: self.places.paid(self.key, what))
            for row in list(self.local.every()) if self._waits and not self.refused else ():
                if row["vector"]:
                    self._send(row["id"], row["vector"], row["metadata"])
                    self.local.remove(row["id"])
            self._waits = len(self.local) > 0
        except Exception as exc:
            logger.warning("search memory: the service refused a change (%s)", type(exc).__name__)

    def _left_in_the_shared_one(self) -> str | None:
        """Profiles once shared one collection. Nobody can tell whose its texts are, so say where they are."""
        count = getattr(self.service, "texts_in", None)
        if self.collection == SHARED or not callable(count) or count(self.collection) or not (texts := count(SHARED)):
            return None
        return (f"This profile now has its own collection, {self.collection}. Qdrant also holds {texts} texts in "
                f"{SHARED}, which all profiles used before. If they are this profile's, set QDRANT_COLLECTION={SHARED} "
                "and restart.")

    def _send(self, record_id: str, vector: list[float], metadata: dict | None) -> None:
        self.places.note("qdrant", self.url, self.collection)
        self.service.add_verified(record_id, vector, metadata)

    def _deleted(self, row: dict) -> bool:
        """The owner deleted it, and the service has it only because it could not do that yet."""
        kept = row.get("metadata") or {}
        return any(what == EVERYTHING or what.get("id") == row["id"]
                   or ("where" in what and kept.get(what["where"][0]) == what["where"][1])
                   for what in self.places.owed(self.key))

    def add(self, record_id: str, vector: list[float] | None, metadata: dict = None):
        # Nothing new goes to a service that still owes a deletion: that could take it away too.
        if vector is not None and self._ready() and not self.places.owed(self.key):
            try:
                self._send(record_id, vector, metadata)
                return
            except Exception as exc:
                logger.warning("search memory: the service did not keep a text (%s)", type(exc).__name__)
        self.local.add(record_id, vector, metadata)
        self._waits = True

    def _both(self, ask: Callable[[Any], list[dict]], k: int, order: str = "") -> list[dict]:
        there = [row for row in ask(self.service) if not self._deleted(row)] if self._ready() else []
        here = ask(self.local) if self._waits else []
        mine = {row["id"] for row in here}
        rows = here + [row for row in there if row["id"] not in mine]
        return (sorted(rows, key=lambda row: row.get(order) or 0, reverse=True) if order and here else rows)[:max(0, k)]

    def search(self, query: list[float], k: int = 5) -> list[dict[str, Any]]:
        return self._both(lambda store: store.search(query, k), k, "score")

    def search_by_sender(self, sender: str, k: int = 10) -> list[dict]:
        return self._both(lambda store: store.search_by_sender(sender, k), k, "timestamp")

    def search_by_text_subset(self, query: list[float], sender: str = None, k: int = 5) -> list[dict[str, Any]]:
        return self._both(lambda store: store.search_by_text_subset(query, sender, k), k, "score")

    def search_words(self, query: str, k: int = 5, *, waiting_only: bool = False) -> list[dict[str, Any]]:
        """Only what waits here: the service finds a text by its vector."""
        return self.local.search_words(query, k, waiting_only=waiting_only) if self._waits else []

    def recent(self, k: int) -> list[dict]:
        return self._both(lambda store: store.recent(k), k)

    def get(self, record_id: str) -> VectorRecord | None:
        row = self.local.get(record_id)
        if row is None and self._ready():
            row = self.service.get(record_id)
        return row

    def is_current(self, record_id: str, revision: str) -> bool:
        return self.local.is_current(record_id, revision) or (
            self.local.get(record_id) is None and self._holds() and self.service.is_current(record_id, revision))

    def change_if_current(self, record_id: str, revision: str, *, text: str | None = None,
                          vector: list[float] | None = None) -> bool:
        if self.local.get(record_id) is not None:
            return self.local.change_if_current(record_id, revision, text=text, vector=vector)
        if text is None:
            if not self._holds() or not self.service.is_current(record_id, revision):
                return False
            self.remove_verified(record_id)
            return True
        if refused := self.refused:
            raise RuntimeError(refused)
        return self.service.change_if_current(record_id, revision, text=text, vector=vector)

    # ── deletions reach both, now or as soon as the service answers, with the owner's yes or without ──
    def _delete(self, what: dict, do: Callable[[Any], Any]) -> Any:
        done = do(self.local)
        if not self._holds():
            return done
        try:
            if not self._answers(now=True):
                raise RuntimeError(self._down or "it does not answer")
            there = do(self.service)
        except Exception as exc:
            self.places.owe(self.key, what)
            host = host_of(self.url)
            raise DeletedLater(
                f"Qdrant at {host} {holding(self.places.rows().get(self.key))} it and deletes it when it answers again "
                f"({exc}). If that service is gone for good: nerva memory provider sqlite, restart Nerva, then "
                f"nerva memory provider --gone {host}") from exc
        return (done or 0) + (there or 0)

    def remove(self, record_id: str):
        self.remove_verified(record_id)

    def remove_verified(self, record_id: str) -> None:
        self._delete({"id": record_id}, lambda store: store.remove_verified(record_id))

    def remove_where(self, key: str, value: Any) -> int:
        return self._delete({"where": [key, value]}, lambda store: store.remove_where(key, value))

    def clear(self) -> None:
        self._delete(EVERYTHING, lambda store: store.clear())
        self.places.owe(self.key, EVERYTHING)         # the service is empty: it is no longer one of the places
        self.places.paid(self.key, EVERYTHING)

    def take_back(self, ids: list[str], had: set[str]) -> None:
        """A move here failed: the texts it sent are deleted again, but not one the service *had*, and
        what had waited here for the service waits here again. What it does not delete now is owed."""
        for record_id in ids:
            self.local.remove(record_id)
        for row in self.waited:
            self.local.add(row["id"], row["vector"] or None, row["metadata"])
        waited = {row["id"]: None for row in self.waited if row["vector"]}
        sent = [*waited, *(record_id for record_id in ids if record_id not in had and record_id not in waited)]
        for at, record_id in enumerate(sent):
            try:
                self.service.remove_verified(record_id)
            except Exception as exc:
                logger.warning("search memory: a move that failed is not taken back yet (%s)", type(exc).__name__)
                self.places.owe(self.key, *({"id": left} for left in sent[at:]))
                return

    def records_where(self, key: str, value: Any) -> list[dict] | None:
        there = [] if not self._holds() else self.service.records_where(key, value) if self._answers() else None
        return None if there is None else self.local.records_where(key, value) + there

    def every(self) -> Iterator[dict]:
        """Each text once, the one kept here before an older one at the service, and none the owner deleted."""
        here = set()
        for row in self.local.every():
            here.add(row["id"])
            yield row
        if self._holds():
            if not self._answers(now=True):
                raise RuntimeError(self._down or "Qdrant does not answer")
            yield from (row for row in self.service.every() if row["id"] not in here and not self._deleted(row))

    def __len__(self) -> int:
        return len(self.local) + (len(self.service) if self._ready() else 0)


def open_place(place: dict) -> VectorStore:
    """A service this profile used, opened to read or delete what it still holds there."""
    from .qdrant_store import QdrantVectorStore

    return QdrantVectorStore(place["url"], place["collection"])


def left_behind(current: VectorStore | None, places: Places) -> list[tuple[str, dict]]:
    """The places other than the store in use that may still hold texts of this profile."""
    mine = getattr(current, "key", None)
    return [(key, row) for key, row in places.rows().items() if key != mine]


def marked_left(current: VectorStore | None, places: Places, marks: list[str]) -> tuple[list[dict], list[str]]:
    """H425 — the copies of these turns in the services left behind, and the places among them that
    do not answer now."""
    copies, unread = [], []
    for key, row in left_behind(current, places) if marks else ():
        service = open_place(row)
        try:
            found = []
            for mark in marks:
                rows = service.records_where("turn_ref", mark)
                if rows is None:
                    unread.append(key)
                    break
                found += rows
            else:
                copies += [{"store": f"{row['provider']} at {key}", "id": copy["id"], "metadata": copy["metadata"]}
                           for copy in found]
        finally:
            service.close()
    return copies, unread


def settle_left(current: VectorStore | None, places: Places, what: dict | None = None) -> list[str]:
    """Do what the places left behind still owe, and *what* as well when a deletion just happened.
    Returns, in the owner's words, the ones that could not do it now."""
    failed = []
    for key, row in left_behind(current, places):
        if what is not None:
            places.owe(key, what)
        owes = places.owed(key)
        if not owes:
            continue
        service = open_place(row)
        try:
            pay(service, owes, lambda done, key=key: places.paid(key, done))
        except Exception as exc:
            logger.warning("search memory left at %s could not be deleted yet (%s)", key, type(exc).__name__)
            host = host_of(row["url"])
            failed.append(f"Qdrant at {host} {holding(row)} search memory you left there; it is deleted as soon as it "
                          f"answers. If that service is gone for good: nerva memory provider --gone {host}")
        finally:
            service.close()
    return failed


class NotGone(ValueError):
    """Why a service was not given up, in the owner's words. ``reason`` is for a program."""

    def __init__(self, reason: str, said: str) -> None:
        super().__init__(said)
        self.reason = reason


def give_up(current: VectorStore | None, places: Places, named: str) -> list[dict]:
    """The owner says the service at *named* (``name:port``, or the place's own key) is gone for good:
    forget it and what it still owes, so that a deletion does not wait for it. One that is in use, or that
    lets this profile read it, is not given up; the latter does what it owes now. One that refuses the read
    (it asks for a key now, say) can be given up: nothing else would end the wait. Returns what was given up."""
    named = named.strip().lower()
    rows = {key: row for key, row in places.rows().items() if named in (key.lower(), host_of(row["url"]))}
    if not rows:
        raise NotGone("not_found", f"This profile left no search memory at {named}. Nothing was changed.")
    used = getattr(current, "url", None)             # also a service without its file beside it, which has no key
    if used and any(Places.key(used, current.collection) == key for key in rows):
        raise NotGone("in_use", f"Search memory uses {named} now. Choose another store first: nerva memory provider "
                                "sqlite, then restart Nerva. Nothing was changed.")
    for key, row in rows.items():
        service = open_place(row)
        try:
            if not service.answers():
                continue
            said = "What you had deleted is deleted there now."
            try:
                pay(service, row["owes"], lambda done, key=key: places.paid(key, done))
            except Exception as exc:
                logger.warning("search memory left at %s could not be deleted yet (%s)", key, type(exc).__name__)
                said = "It refused a deletion, which is tried again."
        finally:
            service.close()
        raise NotGone("answers", f"Qdrant at {host_of(row['url'])} answers, so it was not given up. {said}")
    for key in rows:
        places.give_up(key)
    return [{"address": key, "deletions_owed": len(row["owes"])} for key, row in rows.items()]


def listed(used: str | None, places: Places, *, chosen_in_the_environment: bool = False) -> list[dict]:
    """The providers as the owner chooses among them."""
    held = places.rows()
    rows = []
    for p in PROVIDERS.list():
        url = address(p.name)
        rows.append({"name": p.name, "place": p.place, "kept_after_restart": p.keeps, "service": p.service,
                     "needs": list(p.needs), "in_use": p.name == used,
                     **({"address": host_of(url), "other_computer": leaves_this_computer(url),
                         "agreed": agreement(p.name, p.name == used and chosen_in_the_environment)
                         if leaves_this_computer(url) else "",
                         "holds": [{"address": key, "deletions_owed": len(row["owes"])} for key, row in held.items()
                                   if row["provider"] == p.name]} if url else {})})
    return rows


def same_answers(old: VectorStore, new: VectorStore, rows: list[dict], *, most: int = 25) -> dict:
    """Ask both stores the same questions, at most *most* of the texts they hold, evenly chosen.
    ``asked``, and ``same``: how often the three best answers score the same in both (two texts
    that score alike may come in another order)."""
    known = [row for row in rows if row["vector"]]
    asked = known[::max(1, len(known) // most)][:most]

    def scores(store, row):
        return [float(hit["score"]) for hit in store.search(row["vector"], 3)]

    def agree(a, b):
        return len(a) == len(b) and all(abs(x - y) < 0.005 for x, y in zip(a, b, strict=True))

    return {"asked": len(asked), "same": sum(agree(scores(old, row), scores(new, row)) for row in asked)}


__all__ = ["CONSENT", "PROVIDERS", "Beside", "DeletedLater", "NotGone", "Places", "Provider", "address", "agreement", "collection",
           "give_up", "holding", "host_of", "left_behind", "leaves_this_computer", "listed", "marked_left", "open_place", "pay", "provider",
           "put_back", "refusal", "same_answers", "settle_left", "withdraw"]

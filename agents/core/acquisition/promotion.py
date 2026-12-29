"""Permanent-approval promotion broker with a restart-reconcilable journal."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from agents.core.paths import data_path
from agents.core.secrets import SecretStore, SecretStoreError

from .generator import OWNER_SUBMITTED_ROUTE, authored_goal
from .models import RequestStatus
from .package_store import PackageStoreError
from .quarantine import QuarantineError, QuarantinePackageRejected
from .receipt import VerificationReceipt, receipt_is_current, receipt_matches_package

logger = logging.getLogger("jarvis.acquisition.promotion")


def _version_bound(package, version: str) -> bool:
    """Generated packages install as 0.1.0; an owner-submitted extension only as the
    version its package hash binds (its goal hash is ``authored_goal(name, version)``)."""
    if not isinstance(version, str):
        return False
    if package.model_route == OWNER_SUBMITTED_ROUTE:
        expected = hashlib.sha256(authored_goal(package.name, version).encode("utf-8")).hexdigest()
        return package.goal_hash == expected
    return version == "0.1.0"


ACQUIRED_CAPABILITY_PREFIX = "tool:acquired."


def is_acquired_tool(tool_rpc, name: str) -> bool:
    """Whether *name* is registered as an acquired package's generic tool, and only that."""
    reader = getattr(tool_rpc, "registered_capabilities", None)
    if not callable(reader):
        return False
    try:
        capability = reader().get(name)
    except Exception:  # noqa: BLE001 - cannot tell: never unregister
        return False
    return isinstance(capability, str) and capability.startswith(ACQUIRED_CAPABILITY_PREFIX)


def name_held_by_another_tool(tool_rpc, name: str) -> bool:
    """H294: whether *name* is registered to something other than an acquired package: a
    built-in, an extension's or an MCP server's tool. A package never takes such a name,
    and taking a package away never takes that tool with it. The tool-search bridge names
    belong to the model loop: the registry refuses them without ever holding them. A broker
    without a registry can propose (nothing holds a name there) but not install."""
    from agents.core.tool_search import BRIDGE_TOOL_NAMES

    if name in BRIDGE_TOOL_NAMES:
        return True
    return tool_rpc is not None and tool_rpc.allows(name) and not is_acquired_tool(tool_rpc, name)


class PromotionError(RuntimeError):
    pass


class PromotionStoreUnavailable(PromotionError):
    """The proposal, quarantine or journal store could not be read before any install
    work was written (the journal: inside ``journal.begin``, before its first write):
    the promotion's own machinery failed; no gate declined (review round 3, item 1;
    round 4, item 2)."""


class PromotionInstallFailed(PromotionError):
    """A promotion that broke once its install work began — from ``journal.begin``, the
    install's first durable write, onward — whatever raised: a journal that cannot
    commit, a package store that fails mid-install, a secret store, the marketplace or
    the tool registry (review round 3, item 1; round 4, item 2)."""


class SigningKeyUnusable(PromotionError):
    """The installed package cannot be checked with this hub's key. The text says why and names
    folders of this computer: for the owner's routes only (H361)."""


#: The two kernel kinds a skill's bytes cross: ``skill.install`` (a capability installed or
#: taken away) and ``skill.generation`` (a skill written, or promoted to executable).
SKILL_KERNEL_KINDS = ("skill.install", "skill.generation")


def make_skill_kernel_gate(action_kernel, *, kind: str, title: str):
    """Bind a skill kernel gate: ``gate(payload) -> "grant" | "queue" | "deny"``.

    One factory serves the production wiring and the action-auth matrix, so the gate
    the matrix proves is the gate that ships. The kernel hook is skipped entirely
    unless ``JARVIS_ACTION_KERNEL`` is set (the same call-time ``kernel_enabled()``
    discipline every other broker follows); a skipped gate answers ``"queue"``, which
    leaves the caller's own owner floor in force.
    """
    if kind not in SKILL_KERNEL_KINDS:
        raise ValueError(f"not a skill kernel kind: {kind!r}")

    def _gate(payload):
        from agents.core.kernel import Action, kernel_enabled

        if action_kernel is None or not kernel_enabled():
            return "queue"
        decision = action_kernel(
            Action(
                kind=kind,
                agent="jarvis",
                title=title,
                payload=dict(payload),
                origin="generated",
            )
        )
        return decision.verdict.value

    return _gate


def make_skill_install_kernel_gate(action_kernel, *, title: str = "Install acquired capability"):
    """Bind the ``skill.install`` kernel gate used by :meth:`PromotionBroker.propose`.

    Even a kernel GRANT cannot bypass the permanent owner-approval floor in
    ``propose``. A skill batch's delete (H330, :mod:`agents.core.skills.batch`) crosses
    the same gate, titled as what it is.
    """
    return make_skill_kernel_gate(action_kernel, kind="skill.install", title=title)


def make_skill_generation_kernel_gate(action_kernel, *, title: str = "Write a skill"):
    """Bind the ``skill.generation`` kernel gate (H330). Every write of a skill's bytes
    crosses it before they move: a skill batch's create, patch, file write, related_skills
    migration and bundle rewrite (:mod:`agents.core.skills.batch`), an approved SKILL.md
    proposal (:mod:`agents.core.skills.proposals`), a generated skill and the owner's
    promotion of one to executable (:class:`agents.core.skills.loader.SkillLoader`). The
    ``skill.generation`` contract, the CDX-8 quarantine and the owner's approval stay in
    force around it; the kernel adds the kill switch, the autonomy policy and the audit
    (:func:`hub_skill_kernel_gate` binds no loop breaker or budget ledger, as route callers
    of :func:`agents.core.kernel.binding.make_action_kernel` do not)."""
    return make_skill_kernel_gate(action_kernel, kind="skill.generation", title=title)


def hub_skill_kernel_gate(kind: str, *, title: str):
    """The skill gate bound to the live hub's kernel, resolved at call time (a hub that
    rewires its kernel is read afresh). With the kernel off it answers ``"queue"``
    without reaching for the hub."""
    if kind not in SKILL_KERNEL_KINDS:
        raise ValueError(f"not a skill kernel kind: {kind!r}")

    def _gate(payload):
        from agents.core.kernel import kernel_enabled

        if not kernel_enabled():
            return "queue"
        from agents.core.app_state import get_orch
        from agents.core.kernel.binding import make_action_kernel

        return make_skill_kernel_gate(make_action_kernel(get_orch()), kind=kind, title=title)(payload)

    return _gate


def cross_skill_gate(gate, payload) -> str:
    """Ask ``gate`` about ``payload``: ``""`` to proceed (a GRANT, or a QUEUE: the owner's
    decision the caller already carries), ``"kernel_denied"`` for a DENY, ``"kernel_error"``
    for a gate that fails or answers anything else (fail closed)."""
    try:
        verdict = str(gate(payload)).lower()
    except Exception:
        logger.warning("skill kernel gate failed closed", exc_info=True)
        return "kernel_error"
    if verdict == "deny":
        return "kernel_denied"
    return "" if verdict in ("grant", "queue") else "kernel_error"


@dataclass(frozen=True, slots=True)
class PromotionProposal:
    proposal_id: str
    artifact_id: str
    request_id: str
    name: str
    package_hash: str
    receipt_hash: str
    contract_hash: str
    action_kind: str
    risk_tier: int
    approval_mode: str
    status: str
    created_at: float
    decided_at: float | None = None
    decided_by: str | None = None
    # H566: the version the package installs as. Generated packages always install as
    # 0.1.0; an owner-submitted extension installs as its manifest's version, which its
    # package hash binds (generator.authored_goal).
    version: str = "0.1.0"


@dataclass(frozen=True, slots=True)
class JournalEntry:
    proposal_id: str
    artifact_id: str
    name: str
    package_hash: str
    stage: str
    updated_at: float
    reason: str = ""


class _EncryptedRows:
    schema = 1

    def __init__(self, root: str | Path, filename: str, *, clock=time.time, max_bytes=4 * 1024 * 1024):
        self.root = Path(root)
        if self.root.is_symlink():
            raise PromotionError("promotion store root cannot be a symlink")
        self.root.mkdir(parents=True, exist_ok=True)
        self.root = self.root.resolve()
        self.path = self.root / filename
        self._cipher = SecretStore(self.root / f"{filename}.cipher.json")
        self.clock = clock
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = threading.RLock()
        self._rows: list | None = None

    def _read_payload(self) -> list[dict]:
        if not self.path.exists():
            return []
        if self.path.is_symlink():
            raise PromotionError("promotion store cannot be a symlink")
        try:
            payload = json.loads(self._cipher.decrypt_bytes(self.path.read_bytes()).decode("utf-8"))
            if payload.get("schema") != self.schema or not isinstance(payload.get("rows"), list):
                raise ValueError("invalid promotion store schema")
            return payload["rows"]
        except (OSError, UnicodeError, json.JSONDecodeError, SecretStoreError, ValueError) as exc:
            raise PromotionError("cannot decrypt or validate promotion store") from exc

    def _commit(self, rows: list) -> None:
        raw = json.dumps(
            {"schema": self.schema, "rows": [asdict(row) for row in rows]},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(raw) > self.max_bytes:
            raise PromotionError("promotion store capacity reached")
        token = self._cipher.encrypt_bytes(raw)
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".promotion-", delete=False) as handle:
                temporary = handle.name
                handle.write(token)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except OSError as exc:
            raise PromotionError("cannot atomically commit promotion store") from exc
        finally:
            if temporary:
                with suppress(OSError):
                    Path(temporary).unlink(missing_ok=True)
        self._rows = rows


class PromotionStore(_EncryptedRows):
    def __init__(
        self,
        root: str | Path | None = None,
        *,
        clock=time.time,
        max_proposals=512,
        event_sink=None,
    ):
        super().__init__(
            root or data_path("acquisition", "proposals"),
            "proposals.enc",
            clock=clock,
        )
        self.max_proposals = max(1, min(10_000, int(max_proposals)))
        self._event_sink = event_sink

    def _load(self) -> list[PromotionProposal]:
        if self._rows is None:
            try:
                self._rows = [PromotionProposal(**row) for row in self._read_payload()]
            except (TypeError, ValueError, KeyError) as exc:
                raise PromotionError("invalid promotion proposal record") from exc
            if len(self._rows) > self.max_proposals:
                raise PromotionError("promotion proposal capacity reached")
        return self._rows

    def create(self, *, package, receipt: VerificationReceipt, version: str = "0.1.0") -> PromotionProposal:
        with self._lock:
            rows = self._load()
            existing = next(
                (
                    row
                    for row in rows
                    if row.artifact_id == package.artifact_id
                    and row.status in {"pending", "approved"}
                ),
                None,
            )
            if existing is not None:
                return existing
            if len(rows) >= self.max_proposals:
                raise PromotionError("promotion proposal capacity reached")
            proposal = PromotionProposal(
                proposal_id=uuid.uuid4().hex,
                artifact_id=package.artifact_id,
                request_id=package.request_id,
                name=package.name,
                package_hash=package.package_hash,
                receipt_hash=receipt.receipt_hash,
                contract_hash=package.contract_hash,
                action_kind="skill.install",
                risk_tier=3,
                approval_mode="permanent",
                status="pending",
                created_at=float(self.clock()),
                version=version,
            )
            self._commit([*rows, proposal])
            self._emit(
                "approval.proposed",
                proposal,
                actor="promotion-broker",
                status="pending",
            )
            return proposal

    def get(self, proposal_id: str) -> PromotionProposal | None:
        with self._lock:
            return next((row for row in self._load() if row.proposal_id == proposal_id), None)

    def list(self) -> list[PromotionProposal]:
        """Every proposal, newest first."""
        with self._lock:
            return sorted(self._load(), key=lambda row: row.created_at, reverse=True)

    def discard(self, proposal_id: str) -> bool:
        """Drop a proposal nobody can approve any more (its card was superseded, rejected or
        expired). Only a pending or rejected row; an approved or installed one is history."""
        with self._lock:
            rows = self._load()
            kept = [row for row in rows
                    if not (row.proposal_id == proposal_id and row.status in {"pending", "rejected"})]
            if len(kept) == len(rows):
                return False
            self._commit(kept)
            return True

    def decide(self, proposal_id: str, *, approved: bool, actor: str) -> PromotionProposal:
        with self._lock:
            rows = self._load()
            current = next((row for row in rows if row.proposal_id == proposal_id), None)
            if current is None:
                raise KeyError(proposal_id)
            if current.status != "pending":
                return current
            updated = replace(
                current,
                status="approved" if approved else "rejected",
                decided_at=float(self.clock()),
                decided_by=actor,
            )
            self._commit([updated if row is current else row for row in rows])
            self._emit(
                "approval.approved" if approved else "approval.rejected",
                updated,
                actor=actor,
                status=updated.status,
            )
            return updated

    def _emit(self, event_type: str, proposal: PromotionProposal, *, actor: str, status: str) -> None:
        if self._event_sink is not None:
            self._event_sink(
                event_type,
                actor=actor,
                request_id=proposal.request_id,
                artifact_id=proposal.artifact_id,
                task_id=proposal.proposal_id,
                status=status,
                details={
                    "package_hash": proposal.package_hash,
                    "receipt_hash": proposal.receipt_hash,
                    "risk_tier": proposal.risk_tier,
                    "approval_mode": proposal.approval_mode,
                },
            )

    def mark_installed(self, proposal_id: str) -> PromotionProposal:
        return self._mark(proposal_id, "installed")

    def mark_failed(self, proposal_id: str) -> PromotionProposal:
        return self._mark(proposal_id, "failed")

    def _mark(self, proposal_id: str, status: str) -> PromotionProposal:
        with self._lock:
            rows = self._load()
            current = next((row for row in rows if row.proposal_id == proposal_id), None)
            if current is None:
                raise KeyError(proposal_id)
            updated = replace(current, status=status)
            self._commit([updated if row is current else row for row in rows])
            return updated


class PromotionJournal(_EncryptedRows):
    _ORDER = ("prepared", "verified", "installed", "registered", "committed", "rolled_back")

    def __init__(self, root: str | Path | None = None, *, clock=time.time):
        super().__init__(
            root or data_path("acquisition", "journal"),
            "journal.enc",
            clock=clock,
        )

    def _load(self) -> list[JournalEntry]:
        if self._rows is None:
            try:
                self._rows = [JournalEntry(**row) for row in self._read_payload()]
            except (TypeError, ValueError, KeyError) as exc:
                raise PromotionError("invalid promotion journal record") from exc
        return self._rows

    def begin(self, proposal: PromotionProposal) -> JournalEntry:
        with self._lock:
            try:
                rows = self._load()
            except (PromotionError, OSError) as exc:
                # Nothing is written yet: a journal that cannot be read is a store
                # failure before any install work (round 4, item 2).
                raise PromotionStoreUnavailable("cannot read the promotion journal") from exc
            existing = next((row for row in rows if row.proposal_id == proposal.proposal_id), None)
            if existing is not None:
                return existing
            entry = JournalEntry(
                proposal_id=proposal.proposal_id,
                artifact_id=proposal.artifact_id,
                name=proposal.name,
                package_hash=proposal.package_hash,
                stage="prepared",
                updated_at=float(self.clock()),
            )
            self._commit([*rows, entry])
            return entry

    def advance(self, proposal_id: str, stage: str, *, reason: str = "") -> JournalEntry:
        if stage not in self._ORDER:
            raise PromotionError("invalid promotion journal stage")
        with self._lock:
            rows = self._load()
            current = next((row for row in rows if row.proposal_id == proposal_id), None)
            if current is None:
                raise KeyError(proposal_id)
            if current.stage in {"committed", "rolled_back"}:
                return current
            if stage not in {"rolled_back"} and self._ORDER.index(stage) < self._ORDER.index(current.stage):
                raise PromotionError("promotion journal cannot move backwards")
            updated = replace(
                current,
                stage=stage,
                reason=str(reason or "")[:256],
                updated_at=float(self.clock()),
            )
            self._commit([updated if row is current else row for row in rows])
            return updated

    def get(self, proposal_id: str) -> JournalEntry | None:
        with self._lock:
            return next((row for row in self._load() if row.proposal_id == proposal_id), None)

    def open_entries(self) -> list[JournalEntry]:
        with self._lock:
            return [row for row in self._load() if row.stage not in {"committed", "rolled_back"}]


def _scored_files(package) -> list:
    """The files of a generated package, as the package scan reads them (H332)."""
    from agents.core.skills import package_scan

    return package_scan.files_of({"main.py": str(package.code).encode("utf-8", "replace"),
                                  "test_generated.py": str(package.test_code).encode("utf-8", "replace")})


async def score_ahead(broker, package) -> None:
    """Score a generated package off the event loop and keep the report, so the check inside
    :meth:`PromotionBroker.propose`, which is not a coroutine, only looks it up (H332)."""
    from agents.core.skills import package_scan

    await asyncio.to_thread(package_scan.attested_scan, _scored_files(package),
                            store=getattr(getattr(broker, "marketplace", None), "scans", None))


class PromotionBroker:
    def __init__(
        self,
        *,
        enabled,
        quarantine,
        requests,
        proposals: PromotionStore,
        packages,
        journal: PromotionJournal,
        tool_rpc,
        runtime,
        marketplace,
        profile,
        kernel_gate=None,
        failpoint=None,
        event_sink=None,
    ) -> None:
        self.enabled = enabled
        self.quarantine = quarantine
        self.requests = requests
        self.proposals = proposals
        self.packages = packages
        self.journal = journal
        self.tool_rpc = tool_rpc
        self.runtime = runtime
        self.marketplace = marketplace
        self.profile = profile
        self.kernel_gate = kernel_gate or (lambda _payload: "queue")
        self.failpoint = failpoint
        self._event_sink = event_sink
        self._told_waiting: set[str] = set()

    def propose(self, artifact_id: str, *, contract, version: str = "0.1.0") -> PromotionProposal:
        self._require_enabled()
        try:
            record = self.quarantine.get_record(artifact_id)
        except QuarantineError as exc:
            raise PromotionError("quarantine integrity is tampered") from exc
        if record is None or record.status != "verified" or record.receipt is None:
            raise PromotionError("verified quarantine receipt required")
        try:
            receipt = VerificationReceipt(**record.receipt)
        except (TypeError, ValueError) as exc:
            raise PromotionError("verification receipt is invalid") from exc
        if not receipt_is_current(receipt, record.package, contract, self.profile):
            raise PromotionError("verification receipt or package integrity is tampered")
        if not _version_bound(record.package, version):
            raise PromotionError("install version is not bound to the package")
        self._require_free_name(record.package.name)
        payload = {
            "kind": "skill.install",
            "name": record.package.name,
            "risk_tier": 3,
            "reversible": False,
            "approval_mode": "permanent",
            "package_hash": record.package.package_hash,
            "receipt_hash": receipt.receipt_hash,
        }
        # H332 — the generated package is scored like any other, and the kernel sees the report.
        from agents.core.skills import package_scan

        scan = package_scan.attested_scan(_scored_files(record.package), store=getattr(self.marketplace, "scans", None))
        payload["scan"] = scan.summary()
        try:
            decision = str(self.kernel_gate(payload)).lower()
        except Exception as exc:
            raise PromotionError("skill.install kernel gate failed") from exc
        if scan.verdict == package_scan.DANGEROUS:
            raise PromotionError("the package scan refused this package")
        if decision == "deny":
            raise PromotionError("skill.install denied by action kernel")
        # Even an accidental kernel GRANT cannot bypass this permanent approval floor.
        proposal = self.proposals.create(package=record.package, receipt=receipt, version=version)
        request = self.requests.get(record.package.request_id)
        if request is not None and request.status == RequestStatus.QUARANTINED:
            self.requests.transition(
                request.request_id,
                RequestStatus.APPROVAL_PENDING,
                actor="promotion-broker",
            )
        return proposal

    def decide(
        self,
        proposal_id: str,
        *,
        approved: bool,
        actor: str,
        permanent: bool,
    ) -> PromotionProposal:
        if str(actor or "").strip().lower() != "owner":
            raise PromotionError("owner decision required")
        if approved and permanent is not True:
            raise PromotionError("permanent owner approval required")
        decided = self.proposals.decide(proposal_id, approved=approved, actor="owner")
        if decided.status == "rejected":
            self._release(decided, actor="owner")
        return decided

    def abandon(self, proposal_id: str) -> PromotionProposal | None:
        """Close an undecided or approved proposal that can no longer be installed, so its gap
        can be driven again (H353). An installed, rejected or failed one is history and stays."""
        proposal = self.proposals.get(proposal_id)
        if proposal is None or proposal.status not in {"pending", "approved"}:
            return proposal
        closed = self.proposals.mark_failed(proposal_id)
        self._release(closed, actor="promotion-broker")
        return closed

    def _release(self, proposal: PromotionProposal, *, actor: str) -> None:
        """The gap of a closed proposal is open again, and its package can never be installed."""
        request = self.requests.get(proposal.request_id)
        if request is not None and request.status == RequestStatus.APPROVAL_PENDING:
            self.requests.transition(request.request_id, RequestStatus.BLOCKED, actor=actor)
        try:
            quarantine = self.quarantine.get_record(proposal.artifact_id)
            if quarantine is not None and quarantine.status == "verified":
                self.quarantine.transition(proposal.artifact_id, "rejected")
        except QuarantineError:
            logger.warning("the package of a closed proposal could not be marked rejected", exc_info=True)

    async def promote(self, proposal_id: str) -> dict:
        self._require_enabled()
        try:
            proposal = self.proposals.get(proposal_id)
        except PromotionError as exc:
            raise PromotionStoreUnavailable(str(exc)) from exc
        if proposal is None or proposal.status != "approved":
            raise PromotionError("approved permanent proposal required")
        try:
            record = self.quarantine.get_record(proposal.artifact_id)
        except QuarantinePackageRejected as exc:
            # The package's own hash/size check declined it: a pre-install check, like
            # the receipt tamper check below (round 4, item 2).
            raise PromotionError("quarantined package failed its integrity check") from exc
        except QuarantineError as exc:
            # Includes a record (any record) failing its check while the store loads:
            # the store cannot be read (round 5, item 2).
            raise PromotionStoreUnavailable("quarantine cannot be read") from exc
        if record is None or record.status != "verified" or record.receipt is None:
            raise PromotionError("verified quarantine artifact required")
        try:
            receipt = VerificationReceipt(**record.receipt)
        except (TypeError, ValueError) as exc:
            raise PromotionError("verification receipt is invalid") from exc
        if (
            proposal.package_hash != record.package.package_hash
            or proposal.receipt_hash != receipt.receipt_hash
            or not receipt_matches_package(receipt, record.package)
            or receipt.runtime_image != self.profile.image
            or receipt.runtime_config_hash != self.profile.config_hash
            or not _version_bound(record.package, proposal.version)
        ):
            raise PromotionError("approval receipt recheck detected tamper")
        self._require_free_name(record.package.name)
        # H332 — scored again here, so a card from before the scan existed is covered, and the
        # decision is kept with the signature the install makes. The kernel saw the proposal.
        from agents.core.skills import package_scan

        try:
            admission = await asyncio.to_thread(
                package_scan.admit, _scored_files(record.package), name=record.package.name, source="acquired",
                trust=package_scan.OWNER_REVIEWED, crossed=True,
                store=getattr(self.marketplace, "scans", None))
        except package_scan.PackageRefused as exc:
            raise PromotionError("the package scan refused this package") from exc
        # The loop ran other work meanwhile: the switch and this very approval must still stand.
        try:
            self._require_enabled()
            try:
                current = self.proposals.get(proposal_id)
            except PromotionError as exc:
                raise PromotionStoreUnavailable(str(exc)) from exc
            if current != proposal:
                raise PromotionError("approved permanent proposal required")
            self._require_free_name(record.package.name)
        except PromotionError:
            admission.close()
            raise

        # Every check above declines before anything is written. From here on the
        # install has begun, so ANY error is the install breaking, never a refusal —
        # not only a PromotionError: an error escaping this handler would be retried by
        # the worker into a check that now declines (round 4, item 2). The one
        # exception is a journal ``begin`` could not read: nothing written yet.
        try:
            entry = self.journal.begin(proposal)
            if entry.stage == "prepared":
                self.journal.advance(proposal_id, "verified")
                self._fail("verified")
            try:
                installed = self.packages.install(
                    package=record.package,
                    receipt=receipt,
                    version=proposal.version,
                )
            except PackageStoreError as exc:
                raise PromotionError(str(exc)) from exc
            admission.placed("installed", signature=json.dumps(asdict(installed.signature), sort_keys=True))
            self.journal.advance(proposal_id, "installed")
            self.marketplace.index_acquired_package(installed.catalog_metadata())
            self._fail("installed")
            if (record.package.model_route == OWNER_SUBMITTED_ROUTE
                    and is_acquired_tool(self.tool_rpc, installed.name)):
                # H566: an extension that replaces a generated package of the same name
                # takes that package's generic tool off the surface (its own tools need
                # consent). Only an acquired tool: a core tool of that name is never
                # touched, and submission refuses such a name before any card exists.
                await self.tool_rpc.unregister_tool(installed.name, cancel_inflight=True)
            self._register(installed.name)
            self.journal.advance(proposal_id, "registered")
            self._fail("registered")
            self._finalize(proposal, record.package.request_id)
        except PromotionStoreUnavailable:
            raise
        except Exception as exc:
            raise PromotionInstallFailed(str(exc)) from exc
        finally:
            admission.close()
        return {
            "status": "installed",
            "name": installed.name,
            "package_hash": installed.package_hash,
        }

    async def execute_task(self, task) -> dict:
        """The ``skill.install`` executor. Its reasons keep the refusal vocabulary honest
        (``agents.core.autonomy.worker``, review rounds 3 and 4): ``promotion_refused``
        only for a check that declined before any install work (the quarantine's package
        hash check included); ``install_failed`` for any error once the install began
        (``journal.begin`` onward); ``promotion_store_unavailable`` for a proposal,
        quarantine or journal store that could not be read before anything was written."""
        payload = getattr(task, "payload", None)
        proposal_id = payload.get("proposal_id") if isinstance(payload, dict) else None
        if not isinstance(proposal_id, str):
            return {"status": "failed", "reason": "proposal_id_required"}
        try:
            return await self.promote(proposal_id)
        except PromotionInstallFailed:
            return {"status": "failed", "reason": "install_failed"}
        except PromotionStoreUnavailable:
            return {"status": "failed", "reason": "promotion_store_unavailable"}
        except PromotionError:
            return {"status": "failed", "reason": "promotion_refused"}

    def register_executor(self, executor):
        executor.register("skill.install", self.execute_task)
        return executor

    def restore_registrations(self) -> int:
        restored = 0
        for record in self.packages.list_records():
            if record.status == "active" and self.packages.verify(record.name):
                if name_held_by_another_tool(self.tool_rpc, record.name):
                    logger.warning("acquired package %s is not offered: another tool has its name", record.name)
                    continue
                self._register(record.name)
                restored += 1
        return restored

    def key_trouble(self, name: str) -> str | None:
        """Why this hub's key cannot check the installed package of this name, and the way back;
        None when it can, or when there is none (H361). The registry is encrypted whole, so a
        signature that does not hold means another or a missing key, not a changed manifest."""
        from .first_key import key_lost, other_key

        record, signing = self.packages.get(name), self.packages.signing
        if record is None or signing.verify(record.manifest, record.signature):
            return None
        return key_lost(signing) or other_key(signing, self.packages.root)

    async def reconcile(self) -> dict[str, int]:
        """Finish or take back what a crash left half installed. What was signed with a key that is
        not there now keeps its open entry: the key may come back from a backup."""
        result = {"committed": 0, "rolled_back": 0}
        for entry in self.journal.open_entries():
            proposal = self.proposals.get(entry.proposal_id)
            record = self.packages.get(entry.name)
            if (
                proposal is not None
                and proposal.status == "approved"
                and record is not None
                and self.packages.verify(entry.name)
                and record.package_hash == entry.package_hash
                and not name_held_by_another_tool(self.tool_rpc, entry.name)
                and self._offered(record)
            ):
                quarantine = self.quarantine.get_record(entry.artifact_id)
                request_id = quarantine.package.request_id if quarantine is not None else proposal.request_id
                self._finalize(proposal, request_id)
                result["committed"] += 1
                continue
            # Only what this install left is taken away: the version that ran before it still
            # runs, or runs again. One the owner had revoked does not (H353).
            if record is not None and record.package_hash == entry.package_hash:
                if trouble := self.key_trouble(entry.name):
                    if entry.proposal_id not in self._told_waiting:       # this is asked at every look at the page
                        self._told_waiting.add(entry.proposal_id)
                        logger.warning("the interrupted install of %s waits: %s", entry.name, trouble)
                    continue
                await self._unregister(entry.name)
                self.packages.uninstall(entry.name)
                prior = self.packages.restore_previous(entry.name)
                if prior is None:
                    self._unlisted(entry.name)
                elif not name_held_by_another_tool(self.tool_rpc, entry.name):
                    self._offered(prior)
            self._rollback_state(entry, proposal)
            self.journal.advance(entry.proposal_id, "rolled_back", reason="restart reconciliation")
            result["rolled_back"] += 1
        return result

    def _offered(self, record) -> bool:
        """Put an installed package on the surface again. When that breaks each time, the install that
        a crash left behind cannot be finished, and is taken back instead of tried for ever."""
        try:
            self.marketplace.index_acquired_package(record.catalog_metadata())
            self._register(record.name)
        except Exception:
            logger.warning("the installed package %s could not be offered", record.name, exc_info=True)
            return False
        return True

    def _unlisted(self, name: str) -> None:
        """Nothing of this name is installed now, so the marketplace does not list it either."""
        try:
            self.marketplace.remove_acquired_package(name)
        except Exception:
            logger.warning("the marketplace still lists %s, which was taken back", name, exc_info=True)

    async def revoke(self, name: str) -> dict:
        """Deny new calls immediately and leave a durable revoked package record."""
        record = self.packages.get(name)
        if record is None:
            raise PromotionError("acquired package not found")
        await self._unregister(name)
        self._emit_package("registry.unregistered", record, status="revoking")
        self.packages.revoke(name)
        self.marketplace.remove_acquired_package(name)
        request = self.requests.get(record.manifest["request_id"])
        if request is not None and request.status == RequestStatus.INSTALLED:
            self.requests.transition(request.request_id, RequestStatus.REVOKED, actor="owner")
        quarantine = self.quarantine.get_record(record.manifest["artifact_id"])
        if quarantine is not None and quarantine.status == "promoted":
            self.quarantine.transition(quarantine.package.artifact_id, "revoked")
        self._emit_package("revocation.completed", record, status="revoked")
        return {"status": "revoked", "name": name}

    async def rollback(self, name: str, package_hash: str | None = None) -> dict:
        """Restore a retained prior version, or remove a net-new acquired package. With *package_hash*
        exactly that kept version comes back, and nothing is removed when it is not there."""
        current = self.packages.get(name)
        if current is None:
            raise PromotionError("acquired package not found")
        if trouble := self.key_trouble(name):
            # No earlier version could be checked either, and the rollback would remove this one.
            raise SigningKeyUnusable(trouble)
        earlier = self.packages.previous(name) if package_hash is None else self.packages.kept(name, package_hash)
        if package_hash is not None and earlier is None:
            raise PromotionError("that version is not kept")
        if earlier is not None and not self.packages.signing.verify(earlier.manifest, earlier.signature):
            raise SigningKeyUnusable(f"the earlier version of {name} was signed with another key and cannot come "
                                     "back, and nothing was changed; revoke stops the version that is installed now")
        if earlier is not None and not self.packages.intact(earlier):
            # The store would find nothing to restore, and the version that runs would be removed.
            raise PromotionError("the files of the earlier version are not what was signed")
        await self._unregister(name)
        self._emit_package("registry.unregistered", current, status="rolling_back")
        prior = self.packages.rollback(name, package_hash)
        if prior is None:
            self.packages.revoke(name)
            self.packages.uninstall(name)
            self.marketplace.remove_acquired_package(name)
            request = self.requests.get(current.manifest["request_id"])
            if request is not None and request.status == RequestStatus.INSTALLED:
                self.requests.transition(request.request_id, RequestStatus.REVOKED, actor="rollback")
            self._emit_package("rollback.completed", current, status="uninstalled")
            return {"status": "uninstalled", "name": name}
        self.marketplace.index_acquired_package(prior.catalog_metadata())
        self._register(name)
        self._emit_package("rollback.completed", prior, status="restored")
        return {"status": "restored", "name": name, "version": prior.version}

    async def remove(self, name: str) -> list:
        """Take every version of a package away for good (H028). A rollback brings the earlier one
        back and a revoke keeps the files; after this there is nothing of it to run. The package
        goes last: while its record is there, calling this again finishes what a crash or a store
        that refused has left."""
        current = self.packages.get(name)
        await self._unregister(name)
        self.marketplace.remove_acquired_package(name)
        for record in self.packages.list_records(include_retained=True):
            if record.name != name:
                continue
            request = self.requests.get(record.manifest["request_id"])
            if request is not None and request.status == RequestStatus.INSTALLED:
                self.requests.transition(request.request_id, RequestStatus.REVOKED, actor="owner")
            try:
                kept = self.quarantine.get_record(record.manifest["artifact_id"])
                if kept is not None and kept.status == "promoted":
                    self.quarantine.transition(kept.package.artifact_id, "revoked")
            except QuarantineError:
                logger.warning("the quarantined copy of a removed package could not be marked", exc_info=True)
        gone = self.packages.remove_all(name)
        if current is not None:
            self._emit_package("rollback.completed", current, status="uninstalled")
        return gone

    def _require_free_name(self, name: str) -> None:
        if name_held_by_another_tool(self.tool_rpc, name):
            raise PromotionError(f"another tool is already named {name}")

    async def _unregister(self, name: str) -> None:
        """Take the package's own tool off the surface. A tool that merely has the same name
        (a package installed before that was refused) stays."""
        if not name_held_by_another_tool(self.tool_rpc, name):
            await self.tool_rpc.unregister_tool(name, cancel_inflight=True)

    def _register(self, name: str) -> None:
        if self.tool_rpc.allows(name):
            return
        current = self.packages.get(name)
        if current is not None and current.manifest.get("model_route") == OWNER_SUBMITTED_ROUTE:
            # H566: an owner-submitted extension is never a generic acquired tool. Its tools
            # reach the surface only through consent and isolated activation
            # (agents.core.extensions.runtime), exactly as declared.
            return
        from agents.core.capability_manifests import RollbackContract

        async def handler(args):
            return await self.runtime.run(name, args)

        self.tool_rpc.register_tool(
            name,
            handler,
            gated=False,
            # H399 — fail closed: an acquired package declares no read-only
            # contract, so its calls never overlap the rest of a model step.
            parallel_safe=False,
            description=f"Sandbox-only acquired capability {name}.",
            input_schema={"type": "object", "additionalProperties": True},
            capability_id=f"tool:acquired.{name}",
            # H325 — the package declares no read-only contract either: label it as the
            # acquired skill record is labelled, not as a read.
            risk="sensitive",
            rollback=RollbackContract(
                mode="disable",
                description=f"Revoke and unregister acquired capability {name}.",
                limitations="Completed calls are not undone.",
            ),
        )
        record = self.packages.get(name)
        if record is not None:
            self._emit_package("registry.registered", record, status="registered")

    def _emit_package(self, event_type: str, record, *, status: str) -> None:
        if self._event_sink is not None:
            self._event_sink(
                event_type,
                actor="promotion-broker",
                request_id=record.manifest.get("request_id", ""),
                artifact_id=record.manifest.get("artifact_id", ""),
                status=status,
                details={
                    "name": record.name,
                    "version": record.version,
                    "package_hash": record.package_hash,
                },
            )

    def _finalize(self, proposal: PromotionProposal, request_id: str) -> None:
        request = self.requests.get(request_id)
        if request is not None and request.status == RequestStatus.APPROVAL_PENDING:
            self.requests.transition(request_id, RequestStatus.INSTALLED, actor="promotion-broker")
        quarantine = self.quarantine.get_record(proposal.artifact_id)
        if quarantine is not None and quarantine.status == "verified":
            self.quarantine.transition(proposal.artifact_id, "promoted")
        self.proposals.mark_installed(proposal.proposal_id)
        self.journal.advance(proposal.proposal_id, "committed")

    def _rollback_state(
        self,
        entry: JournalEntry,
        proposal: PromotionProposal | None,
    ) -> None:
        if proposal is not None:
            self.proposals.mark_failed(entry.proposal_id)
            request = self.requests.get(proposal.request_id)
            if request is not None and request.status == RequestStatus.APPROVAL_PENDING:
                self.requests.transition(request.request_id, RequestStatus.BLOCKED, actor="reconciler")
        try:
            quarantine = self.quarantine.get_record(entry.artifact_id)
        except QuarantineError:
            quarantine = None
        if quarantine is not None and quarantine.status == "verified":
            self.quarantine.transition(entry.artifact_id, "rejected")

    def _require_enabled(self) -> None:
        try:
            active = self.enabled() is True
        except Exception:
            active = False
        if not active:
            raise PromotionError("acquisition is disabled")

    def _fail(self, stage: str) -> None:
        if self.failpoint is not None:
            self.failpoint(stage)


__all__ = [
    "JournalEntry",
    "PromotionBroker",
    "PromotionError",
    "PromotionInstallFailed",
    "PromotionJournal",
    "PromotionProposal",
    "PromotionStore",
    "PromotionStoreUnavailable",
    "SigningKeyUnusable",
]

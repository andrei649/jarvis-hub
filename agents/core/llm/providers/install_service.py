"""Owner-controlled signed provider installation, with no implicit selection.

The HTTP controller supplies a live explicit OwnerConsentActor. No request body,
actor string or ambient principal can become permanent approval authority.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace
from urllib.parse import urlsplit

from agents.core.autonomy.consent_types import OwnerConsentActor
from agents.core.env_config import env_flag, env_str
from agents.core.kernel import Action, Decision, Verdict

from .admitted_registry import AdmittedProviderRegistry
from .candidates import Candidate, installed, installed_package, waiting
from .hook_runtime import _KNOWN_HOOKS, _REQUIRED_HOOKS, ProviderHookRuntime
from .packages import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PACKAGE_BYTES,
    ProviderPackageError,
    ProviderPackageStore,
    _profile_payload,
    _secure_root,
    signing_key_lost,
)

_NAME = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}\Z')
_SOURCES = {'user', 'legacy', 'bundled'}
_FIRST_KEY = threading.Lock()
_PREVIEW_KINDS = {'openai-compatible', 'deepinfra-chat',
                  'openai-compatible-local', 'ollama',
                  'gemini', 'anthropic', 'openai-responses', 'xai-responses'}
_SELECTABLE_KINDS = {'openai-compatible', 'deepinfra-chat', 'openai-responses',
                     'xai-responses', 'gemini', 'anthropic'}
_PREVIEW_MODES = {'chat_completions', 'gemini_generate_content',
                  'anthropic_messages', 'responses'}
_PREVIEW_AUTH = {'none', 'bearer', 'api-key'}
_PREVIEW_CAPABILITIES = {'chat', 'cloud', 'local', 'vision', 'streaming',
                         'reasoning', 'reasoning-effort', 'prompt-cache-key',
                         'model-catalog', 'long-context'}
_CREDENTIAL_RECEIPT: ContextVar[tuple | None] = ContextVar(
    'signed_provider_credential_receipt', default=None)
_SELECTION_RECEIPT: ContextVar[tuple | None] = ContextVar(
    'signed_provider_selection_receipt', default=None)
#: What the review of a package spells out; any other field that was set is named there.
_SHOWN = {'id', 'display_name', 'backend_kind', 'api_mode', 'auth_type', 'default_base_url', 'capabilities',
          'fallback_models', 'data_policy', 'aliases', 'default_headers', 'supports_health_check',
          'supports_model_listing', 'is_user_defined'}
_NO_IMAGE = ('no sandbox image is set: give NERVA_ACQUISITION_SANDBOX_IMAGE an image pinned by its digest '
             '(name@sha256:...) and restart the hub')
_SELECTION_AUDIT_DONE: ContextVar[Action | None] = ContextVar(
    'signed_provider_selection_audit_done', default=None)


def _owner_current(actor):
    try:
        return (type(actor) is OwnerConsentActor and actor.label in {'admin', 'owner'}
                and actor.decided_by == 'admin' and actor.live() is True)
    except Exception:
        return False


def credential_receipt_matches(action):
    """Kernel-visible proof of this exact live service operation."""
    receipt = _CREDENTIAL_RECEIPT.get()
    return (receipt is not None and receipt[2] is action
            and receipt[4] == threading.get_ident()
            and receipt[0].enabled() is True and _owner_current(receipt[3]))


def selection_receipt_matches(action):
    receipt = _SELECTION_RECEIPT.get()
    return (receipt is not None and receipt[1] is action
            and receipt[3] == threading.get_ident()
            and receipt[0].enabled() is True and _owner_current(receipt[2]))


def admitted_builtins():
    """The built-ins a signed package registry layers over: Nerva's native profiles only.

    The providers adopted from Hermes's profiles (``ADOPTED_PROFILES``) are not among them,
    so a signed package that already uses one of their ids (``deepseek``, ``zai``) or aliases
    keeps resolving to the owner's package: the owner's signed choice never changes under
    them, and no alias of an adopted profile can collide with a package alias.
    """
    from . import BUILTIN_PROFILES

    return list(BUILTIN_PROFILES)


class ProviderInstallService:
    def __init__(self, *, root, signing, profile, kernel, enabled=lambda: False,
                 home, runner=None, audit=None):
        from pathlib import Path
        self.root = Path(root)
        self.signing, self.profile, self.kernel = signing, profile, kernel
        self.enabled, self.home, self.runner, self.audit = enabled, home, runner, audit

    def _ready(self):
        if self.enabled() is not True:
            raise ProviderPackageError('provider installation is disabled')

    def _owner(self, actor):
        self._ready()
        if not _owner_current(actor):
            raise ProviderPackageError('current authenticated owner required')

    def incoming(self, source):
        self._ready()
        if source not in _SOURCES:
            raise ProviderPackageError('unknown provider source')
        return _secure_root(self.root / 'incoming' / source)[0]

    def _store(self, *, owner_authorizer=None, actor=None):
        self._ready()
        store = None
        def authorize(action):
            if (self.enabled() is not True
                    or action.payload.get('phase') == 'promote' and not _owner_current(actor)):
                return Decision(Verdict.DENY, reason='provider owner or runtime unavailable')
            if (action.kind == 'plugin.egress'
                    and (store is None or not store._native_egress_receipt_matches(action))):
                return Decision(Verdict.DENY, reason='signed provider egress receipt unavailable')
            if action.kind == 'provider.credential':
                receipt = _CREDENTIAL_RECEIPT.get()
                if (store is None or receipt is None or receipt[0] is not self
                        or receipt[1] is not store or not credential_receipt_matches(action)):
                    return Decision(Verdict.DENY, reason='signed provider credential receipt unavailable')
            gate = self.kernel()
            if not callable(gate):
                return Decision(Verdict.DENY, reason='bound action kernel unavailable')
            # This callback is called only after the store has reloaded exact
            # permanent owner approval. Bind that receipt to the complete Action;
            # a wider or changed action cannot borrow it.
            snapshot = deepcopy(action)
            return gate(action, approval_check=lambda candidate: candidate == snapshot
                        and (action.kind != 'provider.credential'
                             or candidate is action and credential_receipt_matches(action)))
        store = ProviderPackageStore(self.root / 'packages', signing=self.signing,
            authorizer=authorize, enabled=self.enabled, owner_authorizer=owner_authorizer)
        return store

    @staticmethod
    def _preview_profile(profile):
        """Validate and expose only typed trust attributes before any commit."""
        address = profile.default_base_url
        if (type(address) is not str or not address or len(address) > 2048
                or any(ord(char) < 33 or ord(char) > 126 for char in address)):
            raise ProviderPackageError('provider endpoint is invalid')
        try:
            endpoint = urlsplit(address)
            host, port = endpoint.hostname, endpoint.port
        except ValueError as exc:
            raise ProviderPackageError('provider endpoint is invalid') from exc
        if (endpoint.scheme not in {'https', 'http'} or not host
                or len(host) > 253 or re.fullmatch(r'[A-Za-z0-9.:-]+', host) is None
                or endpoint.username is not None or endpoint.password is not None
                or endpoint.query or endpoint.fragment):
            raise ProviderPackageError('provider endpoint is invalid')
        if (profile.backend_kind not in _PREVIEW_KINDS
                or profile.api_mode not in _PREVIEW_MODES
                or profile.auth_type not in _PREVIEW_AUTH
                or any(type(value) is not str or value not in _PREVIEW_CAPABILITIES
                       for value in profile.capabilities)):
            raise ProviderPackageError('provider trust attributes are unsupported')
        # Free-text package metadata, model names, notes, paths, and header names
        # never enter this response. The URL path is likewise omitted.
        return {'id': profile.id,
                'endpoint': {'scheme': endpoint.scheme, 'host': host, 'port': port},
                'backend_kind': profile.backend_kind, 'api_mode': profile.api_mode,
                'auth': {'type': profile.auth_type,
                         'configured': profile.auth_type == 'none'},
                'capabilities': sorted(profile.capabilities),
                'data_policy': {'policy': profile.data_policy},
                'supports_health_check': profile.supports_health_check,
                'supports_model_listing': profile.supports_model_listing}

    @staticmethod
    def preview(record):
        profile = ProviderInstallService._preview_profile(record.profile)
        return {'artifact_id': record.artifact_id, 'provider_id': record.provider_id,
                'package_hash': record.package_hash, 'source': record.source,
                'replacement_target': record.replacement_target, 'hooks': list(record.hooks),
                'endpoint_host': profile['endpoint']['host'],
                'auth_type': record.profile.auth_type, 'backend_kind': record.profile.backend_kind,
                'profile_summary': profile,
                'sandbox_image': record.manifest['runtime_image'],
                'sandbox': dict(record.manifest['sandbox']),
                'member_count': len(record.members),
                'member_bytes': sum(len(data) for _, data in record.members)}

    def stage(self, name, *, profile, hooks, source, actor, replacement_target=None):
        self._owner(actor)
        if type(name) is not str or _NAME.fullmatch(name) is None or name in {'.', '..'}:
            raise ProviderPackageError('invalid server-managed candidate reference')
        if _REQUIRED_HOOKS - set(hooks) or set(hooks) - _KNOWN_HOOKS:
            raise ProviderPackageError(
                'a provider package needs the hooks ' + ', '.join(sorted(_REQUIRED_HOOKS))
                + ' and may add ' + ', '.join(sorted(_KNOWN_HOOKS - _REQUIRED_HOOKS)))
        # Package metadata may not choose host credential/environment owners.
        if profile.auth_env or profile.env_vars or profile.base_url_env:
            raise ProviderPackageError('provider credential binding must be host owned')
        from agents.core.llm.provider_request import profile_headers
        profile_headers(profile)
        self._preview_profile(profile)
        from agents.core.llm.backend_factory import package_problem
        if problem := package_problem(profile):
            raise ProviderPackageError(problem)

        def store(directory, origin):
            return self.preview(self._store().stage(directory, profile=profile, hooks=hooks,
                source=origin, home=self.home if origin == 'user' else None,
                replacement_target=replacement_target, sandbox_profile=self._sandbox()))

        if source != 'pip':
            return store(self.incoming(source) / name, source)
        try:
            members = installed_package(name, max_files=MAX_FILES, max_file_bytes=MAX_FILE_BYTES,
                                        max_bytes=MAX_PACKAGE_BYTES)
        except ValueError as exc:
            raise ProviderPackageError(f'this package cannot be taken from pip: {exc}') from exc
        # From here on it is one more package the owner dropped in: same copy, same signature.
        with tempfile.TemporaryDirectory(dir=_secure_root(self.root / 'incoming')[0], prefix='.pip-') as copy:
            from pathlib import Path

            for relative, raw in members.items():
                target = Path(copy, *relative.split('/'))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            return store(Path(copy), 'user')

    def _sandbox(self):
        if self.profile is None:
            raise ProviderPackageError(_NO_IMAGE)
        return self.profile

    def overview(self, *, actor):
        """What the owner can do next: packages waiting in the drop directories or installed
        with pip, and every signed copy with its proposals and where it stands."""
        self._owner(actor)
        places = {source: self.incoming(source) for source in ('user', 'legacy', 'bundled')}
        found = [row for source, root in places.items() for row in waiting(root, source)]
        packages = []
        for row in self._store().overview():
            record = row.pop('record')
            packages.append({**row, **({} if record is None else self.preview(record)
                                       | {'declared': self._declared(record.profile)})})
        packages.sort(key=lambda row: (row.get('provider_id', ''), row['artifact_id']))
        return {'drop_directories': {name: str(root) for name, root in places.items()},
                'candidates': found + installed(), 'packages': packages}

    @staticmethod
    def _declared(profile):
        """What the owner declared when they staged it, for the review before they approve.
        Header values are left out: only their names are shown, and the names of any other
        field that is not at its default."""
        def line(value):
            return ''.join(char if char.isprintable() else ' ' for char in str(value))[:2048]

        plain = _profile_payload(type(profile)(profile.id, profile.display_name, profile.backend_kind))
        return {'display_name': line(profile.display_name), 'address': line(profile.default_base_url),
                'models': [line(model) for model in profile.fallback_models],
                'aliases': list(profile.aliases), 'header_names': sorted(profile.default_headers),
                'also_set': sorted(name for name, value in _profile_payload(profile).items()
                                   if name not in _SHOWN and value != plain[name])}

    def key_lost(self):
        """Why the signing key cannot be used, and the way back; None when it can or none was made yet."""
        from agents.core.acquisition.package_store import AcquiredPackageStore, PackageStoreError
        from agents.core.secrets import SecretStoreError

        signed = self._store().signed()
        # Acquired skills and extensions are signed with the same key.
        acquired = self.signing.root.parent / 'packages'
        if (acquired / 'registry.enc').exists():
            try:
                held = AcquiredPackageStore(acquired, signing=self.signing).list_records(include_retained=True)
            except (PackageStoreError, SecretStoreError, OSError):
                held = True
            if held and acquired not in signed:
                signed.append(acquired)
        return signing_key_lost(self.signing, signed)

    def create_signing_key(self, *, actor):
        """The first key this hub signs packages with. One that exists, or that signed something
        before it was lost, is never replaced: that would make every signed package unreadable."""
        import secrets

        from agents.core.acquisition.managed_signing import ManagedSigningKeyStore, SigningError
        from agents.core.security.types import SecurityEvent, SecurityEventType

        self._owner(actor)
        if not callable(getattr(self.audit, 'log', None)):
            raise ProviderPackageError('the audit log is unavailable, so no signing key was made')
        with _FIRST_KEY:
            # Read again from the disk: this process may remember an older state.
            keys = ManagedSigningKeyStore(self.signing.root)
            if lost := self.key_lost():
                raise ProviderPackageError(lost)
            if keys.path.exists():
                raise ProviderPackageError('this hub already has its signing key')
            self.audit.log(SecurityEvent(
                event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                action_taken='provider_package_signing_created', content_preview='first version'))
            try:
                keys.provision(key_id='owner', version=1, key=secrets.token_bytes(32))
            except SigningError as exc:
                raise ProviderPackageError('the signing key could not be written') from exc
            self.signing = keys
        return {'created': True}

    def discard(self, artifact_id, *, actor):
        """Forget a signed copy that is not in use, with the key saved for it."""
        self._owner(actor)
        store = self._store()
        rows = {row['artifact_id']: row for row in store.overview()}
        if (row := rows.get(artifact_id)) is None or row['state'] == 'active':
            store.discard(artifact_id)       # refuses, and says why
        record = row['record']
        if record is not None and self._forget_key(record) == 'left':
            raise ProviderPackageError('the key saved for this package could not be deleted; nothing was discarded')
        store.discard(artifact_id)
        return {'artifact_id': artifact_id, 'status': 'discarded'}

    def _forget_key(self, record):
        """Delete the key saved for a signed copy that can never run again: ``deleted``,
        ``none`` when there was none, ``left`` when it is still there."""
        from .credentials import credential_binding

        if record.profile.auth_type == 'none' or record.source == 'user' and record.home != self.home:
            return 'none'
        try:
            binding = credential_binding(record, self.home)
            vault = self._credentials()
            if not vault.path(binding).exists() or vault.status(binding)['configured'] is not True:
                return 'none'
            vault.delete(binding)
            return 'deleted'
        except (ProviderPackageError, OSError, ValueError):
            return 'left'

    def _active_copies(self, provider_id):
        return [row['record'] for row in self._store().overview() if row['state'] == 'active'
                and row['record'] is not None and row['record'].provider_id == provider_id]

    def _revoked(self, provider_id, copies):
        ends = {self._forget_key(record) for record in copies}
        return {'provider_id': provider_id, 'status': 'revoked',
                'key': next((end for end in ('left', 'deleted') if end in ends), 'none')}

    def inspect(self, artifact_id, *, actor):
        self._owner(actor)
        return self.preview(self._store().inspect(artifact_id))

    def propose(self, artifact_id, *, actor):
        self._owner(actor)
        store = self._store()
        record = store.inspect(artifact_id)
        proposal = store.propose(artifact_id)
        return {'proposal_id': proposal, 'status': 'pending', **self.preview(record)}

    def decide(self, proposal_id, *, artifact_id, package_hash, approved, permanent, actor):
        self._owner(actor)
        if type(approved) is not bool or permanent is not True:
            raise ProviderPackageError('literal permanent owner decision required')
        deadline, consumed, lock = time.monotonic() + 30, False, threading.Lock()
        def owner_authorizer(proposal, record, label):
            nonlocal consumed
            with lock:
                if (consumed or time.monotonic() > deadline or label != 'owner'
                        or proposal != proposal_id or record.artifact_id != artifact_id
                        or record.package_hash != package_hash or not _owner_current(actor)):
                    return False
                consumed = True
                return True
        store = self._store(owner_authorizer=owner_authorizer)
        record = store.inspect(artifact_id)
        if record.package_hash != package_hash:
            raise ProviderPackageError('provider decision scope changed')
        if not _owner_current(actor):
            raise ProviderPackageError('provider owner authority expired')
        store.decide(proposal_id, approved=approved, permanent=True, actor='owner',
                     expected_artifact_id=artifact_id, expected_package_hash=package_hash)
        return {'proposal_id': proposal_id, 'status': 'approved' if approved else 'denied'}

    def promote(self, proposal_id, *, actor):
        self._owner(actor)
        from . import lifecycle_gates

        store = self._store(actor=actor)
        with store._locked():
            state = store._load()
            proposal = state['proposals'].get(proposal_id)
            if proposal is None:
                raise ProviderPackageError('provider proposal unavailable')
            record = store._record(state['artifacts'][proposal['artifact_id']])
        with lifecycle_gates.exclusive(self.root, record.provider_id):
            self._owner(actor)
            return {'status': 'active', **self.preview(store.promote(proposal_id))}

    def promotion_target(self, proposal_id, *, actor):
        """Nonsecret provider identity for the owner's pre-mutation reader drain."""
        self._owner(actor)
        store = self._store(actor=actor)
        with store._locked():
            state = store._load()
            proposal = state['proposals'].get(proposal_id)
            if proposal is None:
                raise ProviderPackageError('provider proposal unavailable')
            return store._record(state['artifacts'][proposal['artifact_id']]).provider_id

    def revoke(self, provider_id, *, actor):
        from . import lifecycle_gates

        self._owner(actor)
        with lifecycle_gates.exclusive(self.root, provider_id):
            self._owner(actor)
            copies = self._active_copies(provider_id)
            self._store().revoke(provider_id)
            return self._revoked(provider_id, copies)

    async def revoke_async(self, provider_id, *, actor):
        from . import lifecycle_gates

        self._owner(actor)
        await lifecycle_gates.quiesce(self.root, provider_id, self._store(actor=actor))
        with lifecycle_gates.exclusive(self.root, provider_id):
            self._owner(actor)
            copies = await asyncio.to_thread(self._active_copies, provider_id)
            await self._store().revoke_async(provider_id)
            return await asyncio.to_thread(self._revoked, provider_id, copies)

    def _credentials(self):
        from .credentials import ProviderCredentialStore
        self._ready()
        return ProviderCredentialStore(self.root / 'credentials')

    def _credential_record_locked(self, store, provider_id, package_hash):
        if (type(provider_id) is not str or type(package_hash) is not str
                or re.fullmatch(r'[a-f0-9]{64}', package_hash) is None):
            raise ProviderPackageError('exact signed credential target required')
        record = store._require_runnable_locked(provider_id, package_hash, self.home)
        if record.provider_id != provider_id or record.package_hash != package_hash:
            raise ProviderPackageError('signed credential target changed')
        return record

    def credential_status(self, provider_id, package_hash, *, actor):
        from .credentials import credential_binding
        self._owner(actor)
        store = self._store(actor=actor)
        with store._locked():
            record = self._credential_record_locked(store, provider_id, package_hash)
            return self._credentials().status(credential_binding(record, self.home))

    def _credential_mutation(self, provider_id, package_hash, value, *, actor, operation):
        from . import lifecycle_gates

        self._owner(actor)
        with lifecycle_gates.exclusive(self.root, provider_id):
            return self._credential_mutation_locked(provider_id, package_hash, value,
                                                    actor=actor, operation=operation)

    def _credential_mutation_locked(self, provider_id, package_hash, value, *, actor, operation):
        from agents.core.action_origin import current_action_origin
        from agents.core.kernel import kernel_enabled
        from agents.core.security.types import SecurityEvent, SecurityEventType

        from .credentials import credential_binding
        self._owner(actor)
        if not kernel_enabled() or not callable(getattr(self.audit, 'log', None)):
            raise ProviderPackageError('credential kernel or audit unavailable')
        store = self._store(actor=actor)
        with store._locked():
            record = self._credential_record_locked(store, provider_id, package_hash)
            binding = credential_binding(record, self.home)
            if binding.auth_type == 'none':
                raise ProviderPackageError('provider does not accept a host credential')
            vault = self._credentials()
            before = {'generation': vault.high_water(binding)}
            action = Action(
                kind='provider.credential', agent='jarvis',
                title='Owner signed provider credential mutation',
                origin=current_action_origin(), scope='provider:' + record.provider_id,
                payload={'schema': 'provider-credential-v1',
                         'authority': binding.authority, 'home': binding.home,
                         'provider_id': record.provider_id, 'source': record.source,
                         'artifact_id': record.artifact_id, 'package_hash': record.package_hash,
                         'endpoint': binding.endpoint, 'auth_type': binding.auth_type,
                         'operation': operation, 'current_generation': before['generation'],
                         'risk_tier': 3, 'irreversible': True})
            receipt = _CREDENTIAL_RECEIPT.set((self, store, action, actor, threading.get_ident()))
            try:
                gate = self.kernel()
                if not callable(gate):
                    raise ProviderPackageError('credential kernel unavailable')
                decision = gate(action, approval_check=lambda candidate: candidate is action
                                and credential_receipt_matches(action))
            finally:
                _CREDENTIAL_RECEIPT.reset(receipt)
            if (type(decision) is not Decision or decision.verdict is not Verdict.GRANT
                    or decision.tier != 3):
                raise ProviderPackageError('credential mutation refused')
            try:
                self.audit.log(SecurityEvent(
                    event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                    action_taken='provider_credential_' + operation + '_authorized',
                    content_preview=(f'provider={record.provider_id}; '
                                     f'artifact={record.artifact_id}; '
                                     f'generation={before["generation"]}')))
            except Exception:
                raise ProviderPackageError('credential mutation audit unavailable') from None
            self._owner(actor)
            if self._credential_record_locked(store, provider_id, package_hash) != record:
                raise ProviderPackageError('signed credential record changed')
            return (vault.put(binding, value) if operation == 'write'
                    else vault.delete(binding))

    def put_credential(self, provider_id, package_hash, value, *, actor):
        return self._credential_mutation(provider_id, package_hash, value,
                                         actor=actor, operation='write')

    def delete_credential(self, provider_id, package_hash, *, actor):
        return self._credential_mutation(provider_id, package_hash, None,
                                         actor=actor, operation='delete')

    def selection_status(self, *, actor):
        from agents.core.llm.provider_selection import current_revision, read_selection

        from .selected_runtime import SelectedProviderRuntime

        self._owner(actor)
        try:
            selected = self._current_selection()
        except ProviderPackageError:
            selected = read_selection()
        if selected is None:
            # The next choice has to name it, and nothing else tells the console.
            return {'status': 'unselected', 'revision': current_revision()}
        b = selected.binding
        try:
            SelectedProviderRuntime(self, selected)
            state = 'selected'
        except (ProviderPackageError, KeyError, ValueError):
            state = 'stale'
        return {'status': state, 'provider': b.provider_id, 'model': b.model,
                'package_hash': b.package_hash, 'revision': selected.revision,
                'credential_generation': b.credential_generation}

    def selection_choices(self, *, actor):
        """Project verified installed metadata without touching credentials or runtime."""
        from agents.core import settings_db
        from agents.core.llm import provider_selection
        from agents.core.llm.providers import selection_gates

        from .credentials import credential_binding

        self._owner(actor)
        records = self._store().list_active(home=self.home)
        settings_db._ensure_init()
        with selection_gates.shared(settings_db.DB_PATH):
            revision, selected = provider_selection._read(settings_db.DB_PATH)
        choices = []
        for record in records:
            if record.profile.backend_kind not in _SELECTABLE_KINDS:
                continue
            try:
                scope = credential_binding(record, self.home)
                address = urlsplit(scope.endpoint)
                host = address.hostname
                if not host:
                    continue
                host = f'[{host}]' if ':' in host else host
                if address.port is not None:
                    host += f':{address.port}'
            except (ProviderPackageError, ValueError):
                continue
            for model in dict.fromkeys(record.profile.fallback_models):
                choices.append({
                    'provider': record.provider_id, 'model': model,
                    'package_hash': record.package_hash, 'host': host,
                    'data_policy': record.profile.data_policy_for(model)[0],
                    'active': (selected is not None and selected.home == self.home
                               and selected.provider_id == record.provider_id
                               and selected.model == model
                               and selected.source == record.source
                               and selected.artifact_id == record.artifact_id
                               and selected.package_hash == record.package_hash
                               and selected.endpoint == scope.endpoint),
                })
        choices.sort(key=lambda row: (row['provider'], row['model'], row['package_hash']))
        return {'revision': revision, 'choices': choices}

    def selected_runtime(self):
        from .selected_runtime import SelectedProviderRuntime

        self._ready()
        selection = self._current_selection()
        return SelectedProviderRuntime(self, selection) if selection is not None else None

    def _current_selection(self):
        """Rebind a still-current, privately proven pre-H367 choice once."""
        from agents.core import settings_db
        from agents.core.llm import provider_selection
        from agents.core.llm.providers import selection_gates

        from .credentials import credential_binding
        from .selection_consent import rebind_legacy

        selected = provider_selection.read_selection()
        if selected is None or selected.binding.choice_epoch != 0:
            return selected
        with selection_gates.exclusive(settings_db.DB_PATH, signed=True):
            conn = settings_db.get_conn()
            try:
                with conn:
                    conn.execute('BEGIN IMMEDIATE')
                    revision, binding = provider_selection._row(conn)
                    if binding is None or binding.choice_epoch != 0:
                        return (provider_selection.SelectionRecord(revision, binding)
                                if binding is not None else None)
                    raw = conn.execute('SELECT record_json,record_hash '
                                       'FROM signed_provider_selection WHERE singleton=1').fetchone()
                    fields = json.loads(raw[0])
                    old_fields = set(provider_selection.SelectionBinding.__dataclass_fields__) - {'choice_epoch'}
                    if set(fields) != old_fields:
                        # A current-format raw row with epoch zero is not an
                        # old authenticated record and gets no migration path.
                        return provider_selection.SelectionRecord(revision, binding)
                    epoch = conn.execute('SELECT epoch FROM provider_choice_epoch '
                                         'WHERE singleton=1').fetchone()
                    custom = conn.execute('SELECT active_key,consent_proof '
                                          'FROM custom_endpoint_choice WHERE singleton=1').fetchone()
                    if (epoch is None or epoch[0] != 0
                            or custom is None or custom[0] is not None
                            or custom[1] is not None or binding.home != self.home
                            or binding.unknown_price_ack is not True):
                        raise ProviderPackageError('legacy selection scope unavailable')
                    store = self._store()
                    record = store.require_runnable(binding.provider_id,
                        expected_hash=binding.package_hash, home=self.home)
                    if (record.artifact_id != binding.artifact_id
                            or record.source != binding.source
                            or record.profile.default_base_url != binding.endpoint
                            or record.profile.auth_type != binding.auth_type
                            or binding.model not in record.profile.fallback_models):
                        raise ProviderPackageError('legacy selection admission changed')
                    policy, _ = record.profile.data_policy_for(binding.model)
                    if (policy in {'unknown', 'trains-on-inputs'}
                            and binding.data_policy_ack is not True):
                        raise ProviderPackageError('legacy selection risk consent unavailable')
                    status = self._credentials().status(credential_binding(record, self.home))
                    if (status['generation'] != binding.credential_generation
                            or binding.auth_type != 'none' and not status['configured']):
                        raise ProviderPackageError('legacy selection credential changed')
                    proof = rebind_legacy(self.root, binding, revision,
                                          record.profile, policy, 1)
                    rebound = replace(binding, choice_epoch=1, consent_proof=proof)
                    payload = provider_selection._json(rebound)
                    changed = conn.execute('UPDATE signed_provider_selection '
                        'SET record_json=?,record_hash=? WHERE singleton=1 AND revision=? '
                        'AND record_json=? AND record_hash=?',
                        (payload, provider_selection._digest(revision, payload),
                         revision, raw[0], raw[1]))
                    if changed.rowcount != 1 or conn.execute(
                            'UPDATE provider_choice_epoch SET epoch=1 '
                            'WHERE singleton=1 AND epoch=0').rowcount != 1:
                        raise ProviderPackageError('legacy selection changed during migration')
                    if provider_selection._row(conn) != (revision, rebound):
                        raise ProviderPackageError('legacy selection readback failed')
            finally:
                conn.close()
            if provider_selection._read(settings_db.DB_PATH) != (revision, rebound):
                raise ProviderPackageError('legacy selection durable readback failed')
            return provider_selection.SelectionRecord(revision, rebound)

    def _selection_authorize(self, binding, *, operation, revision, actor,
                             price_ack, data_ack, candidate_profile=None):
        from agents.core.action_origin import current_action_origin
        from agents.core.kernel import kernel_enabled
        from agents.core.llm import selection_guards
        from agents.core.security.types import SecurityEvent, SecurityEventType

        if not kernel_enabled() or not callable(getattr(self.audit, 'log', None)):
            raise ProviderPackageError('selection kernel or audit unavailable')
        from agents.core import settings_db
        epoch_conn = settings_db.get_conn()
        try:
            epoch_row = epoch_conn.execute(
                'SELECT epoch FROM provider_choice_epoch WHERE singleton=1').fetchone()
            if epoch_row is None or type(epoch_row[0]) is not int:
                raise ProviderPackageError('effective provider choice unavailable')
            next_choice_epoch = epoch_row[0] + 1
        finally:
            epoch_conn.close()
        if operation == 'select' and binding.choice_epoch != next_choice_epoch:
            raise ProviderPackageError('effective provider choice changed')
        findings = []
        if operation == 'select':
            if candidate_profile is None:
                raise ProviderPackageError('signed selection candidate unavailable')
            choice = selection_guards.Choice('provider.selection', binding.provider_id,
                                             binding.model)
            try:
                with selection_guards._signed_candidate(
                        candidate_profile, binding.provider_id, binding.model):
                    findings = selection_guards.enforce(
                        [choice], acknowledge_training=data_ack)
            except selection_guards.SelectionRefused:
                raise
            except Exception:
                raise ProviderPackageError('selection guard unavailable') from None
        scope_digest = hashlib.sha256(json.dumps(
            [binding.authority, binding.home, binding.provider_id, binding.source,
             binding.artifact_id, binding.package_hash, binding.endpoint, binding.model,
             binding.credential_generation, revision + 1, next_choice_epoch, operation],
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        action = Action(
            kind='provider.selection', agent='jarvis',
            title='Owner signed provider selection', origin=current_action_origin(),
            scope='provider:' + binding.provider_id,
            payload={'schema': 'provider-selection-v1', 'authority': binding.authority,
                     'home': binding.home, 'provider_id': binding.provider_id,
                     'source': binding.source, 'artifact_id': binding.artifact_id,
                     'package_hash': binding.package_hash, 'endpoint': binding.endpoint,
                     'auth_type': binding.auth_type, 'model': binding.model,
                     'operation': operation, 'current_revision': revision,
                     'selected_revision': revision + 1,
                     'choice_epoch': next_choice_epoch,
                     'credential_generation': binding.credential_generation,
                     'scope_sha256': scope_digest,
                     'price_ack': price_ack, 'data_ack': data_ack,
                     'risk_tier': 3, 'irreversible': True})
        token = _SELECTION_RECEIPT.set((self, action, actor, threading.get_ident()))
        try:
            gate = self.kernel()
            if not callable(gate):
                raise ProviderPackageError('selection kernel unavailable')
            decision = gate(action, approval_check=lambda candidate: candidate is action
                            and selection_receipt_matches(action))
            if (type(decision) is not Decision or decision.verdict is not Verdict.GRANT
                    or decision.tier != 3):
                raise ProviderPackageError('selection mutation refused')
            try:
                self.audit.log(SecurityEvent(
                    event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                    action_taken='provider_selection_' + operation + '_authorized',
                    content_preview=(f'provider={binding.provider_id}; '
                                     f'artifact={binding.artifact_id}; revision={revision + 1}; '
                                     f'credential_generation={binding.credential_generation}; '
                                     f'scope_sha256={scope_digest}')))
                if operation == 'select':
                    self.audit.log(SecurityEvent(
                        event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                        action_taken='provider_selection_unknown_price_acknowledged',
                        content_preview=(f'provider={binding.provider_id}; '
                                         f'artifact={binding.artifact_id}; scope_sha256={scope_digest}')))
                    if data_ack:
                        self.audit.log(SecurityEvent(
                            event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                            action_taken='provider_selection_data_policy_acknowledged',
                            content_preview=(f'provider={binding.provider_id}; '
                                             f'artifact={binding.artifact_id}; scope_sha256={scope_digest}')))
            except Exception:
                raise ProviderPackageError('selection consent audit unavailable') from None
            if operation == 'select':
                try:
                    selection_guards.record(findings, 'signed provider selection', self.audit)
                except Exception:
                    raise ProviderPackageError('selection guard consent audit unavailable') from None
                from .selection_consent import _issue

                audited = _SELECTION_AUDIT_DONE.set(action)
                try:
                    return _issue(self, actor, action, decision, binding, revision + 1,
                                  candidate_profile,
                                  candidate_profile.data_policy_for(binding.model)[0])
                finally:
                    _SELECTION_AUDIT_DONE.reset(audited)
            return None
        finally:
            _SELECTION_RECEIPT.reset(token)

    def select_provider(self, provider_id, package_hash, model, *, expected_revision,
                        acknowledge_unknown_price=False, acknowledge_data_policy=False,
                        actor):
        from agents.core import settings_db
        from agents.core.llm import provider_selection
        from agents.core.llm.providers import selection_gates

        from .credentials import credential_binding

        self._owner(actor)
        if (type(expected_revision) is not int or expected_revision < 0
                or type(acknowledge_unknown_price) is not bool
                or type(acknowledge_data_policy) is not bool):
            raise ProviderPackageError('invalid selection request')
        with selection_gates.exclusive(settings_db.DB_PATH, signed=True):
            settings_db._ensure_init()
            current, _ = provider_selection._read(settings_db.DB_PATH)
            if current != expected_revision:
                raise provider_selection.SelectionConflict('selection revision changed')
            epoch_conn = settings_db.get_conn()
            try:
                next_choice_epoch = epoch_conn.execute(
                    'SELECT epoch FROM provider_choice_epoch WHERE singleton=1').fetchone()[0] + 1
            finally:
                epoch_conn.close()
            store = self._store(actor=actor)
            with store._locked():
                record = self._credential_record_locked(store, provider_id, package_hash)
                if (type(model) is not str or not model
                        or model not in record.profile.fallback_models
                        or record.profile.backend_kind not in _SELECTABLE_KINDS):
                    raise ProviderPackageError('model is not declared by signed provider')
                scope = credential_binding(record, self.home)
                vault = self._credentials()
                status = vault.status(scope)
                if scope.auth_type != 'none' and not status['configured']:
                    raise ProviderPackageError('host credential unavailable')
                policy, _note = record.profile.data_policy_for(model)
                if acknowledge_unknown_price is not True or (policy in {
                        'unknown', 'trains-on-inputs'} and acknowledge_data_policy is not True):
                    raise ProviderPackageError('explicit selected provider risk acknowledgement required')
                binding = provider_selection.SelectionBinding(
                    'local-owner-v1', self.home, record.provider_id, model,
                    record.source, record.artifact_id, record.package_hash,
                    scope.endpoint, scope.auth_type, status['generation'],
                    unknown_price_ack=True,
                    data_policy_ack=acknowledge_data_policy,
                    choice_epoch=next_choice_epoch)
                self._owner(actor)
                capability = self._selection_authorize(
                    binding, operation='select', revision=current, actor=actor,
                    price_ack=True, data_ack=acknowledge_data_policy,
                    candidate_profile=record.profile)
                from .selection_consent import _close, mint

                try:
                    self._owner(actor)
                    if self._credential_record_locked(store, provider_id, package_hash) != record:
                        raise ProviderPackageError('signed provider changed before selection')
                    binding = replace(binding, consent_proof=mint(
                        self.root, binding, current + 1, record.profile, policy,
                        capability=capability))
                finally:
                    _close(capability)
                saved = provider_selection.compare_and_swap(
                    settings_db.DB_PATH, binding, expected_revision=current)
        return {'status': 'selected', 'provider': binding.provider_id, 'model': binding.model,
                'package_hash': binding.package_hash, 'revision': saved.revision,
                'credential_generation': binding.credential_generation}

    def clear_selection(self, *, expected_revision, actor):
        from agents.core import settings_db
        from agents.core.llm import provider_selection
        from agents.core.llm.providers import selection_gates

        self._owner(actor)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ProviderPackageError('invalid selection revision')
        with selection_gates.exclusive(settings_db.DB_PATH, signed=True):
            settings_db._ensure_init()
            current, binding = provider_selection._read(settings_db.DB_PATH)
            if current != expected_revision:
                raise provider_selection.SelectionConflict('selection revision changed')
            if binding is None:
                raise ProviderPackageError('no signed provider selected')
            self._owner(actor)
            self._selection_authorize(binding, operation='clear', revision=current,
                                      actor=actor, price_ack=False, data_ack=False)
            self._owner(actor)
            revision = provider_selection.compare_and_clear(
                settings_db.DB_PATH, expected_revision=current)
        return {'status': 'cleared', 'revision': revision}

    def registry(self):
        store = self._store()
        records = store.list_active(home=self.home)
        chosen = {}
        rank = {'bundled': 1, 'legacy': 2, 'user': 3}
        for record in records:
            if record.provider_id not in chosen or rank[record.source] > rank[chosen[record.provider_id].source]:
                chosen[record.provider_id] = record
        runtime = ProviderHookRuntime(store, self._sandbox(), self.root / 'runs',
                                      runner=self.runner, enabled=self.enabled)
        candidates = []
        for record in chosen.values():
            metadata = dict(record.members)['provider.json']
            directory = _secure_root(self.root / 'views' / record.artifact_id)[0]
            # This host cache contains metadata only. Executable members remain
            # in the encrypted signed store and are projected only by the worker.
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as target:
                    temporary = target.name
                    target.write(metadata)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, directory / 'provider.json')
            finally:
                if temporary is not None and os.path.exists(temporary):
                    os.unlink(temporary)
            candidates.append(Candidate(record.provider_id, record.profile.aliases, record.source,
                record.home, hashlib.sha256(metadata).hexdigest(), record.replacement_target,
                root=directory.parent, directory=record.artifact_id))
        return AdmittedProviderRegistry(admitted_builtins(), candidates, packages=store,
            runtime=runtime, home=self.home,
            bindings={identity:record.package_hash for identity,record in chosen.items()})


def readiness(orch):
    """What a provider package needs from this hub before one can be installed and answer,
    each with what to do about it. With the switch off nothing is read or created."""
    import shutil

    from agents.core.kernel import kernel_enabled

    on = env_flag('JARVIS_PROVIDER_PLUGINS')
    rows = [('switch', on, 'set NERVA_PROVIDER_PLUGINS=1 and restart the hub')]
    if on:
        service = get_install_service(orch)
        lost = service.key_lost() if service is not None else None
        rows += [
            ('action_kernel', kernel_enabled(), 'set NERVA_ACTION_KERNEL=1 and restart the hub'),
            ('sandbox_image', service is not None and service.profile is not None, _NO_IMAGE),
            ('container_program', bool(service is not None and service.runner or shutil.which('docker')),
             'install Docker on the hub\'s computer: the code of a package runs only in a container'),
            # Another name when it is lost: the one below comes with the button and command that make a key.
            ('signing_key_lost', False, lost) if lost else
            ('signing_key', service is not None and service.signing.path.exists(),
             'create the key this hub signs packages with'),
        ]
    return [{'id': name, 'ok': bool(ok), 'fix': '' if ok else fix} for name, ok, fix in rows]


def get_install_service(orch):
    """Lazy production composition; disabled status creates no state or runtime."""
    def enabled():
        return env_flag('JARVIS_PROVIDER_PLUGINS')
    if orch is None or not enabled():
        return None
    existing = getattr(orch, 'provider_install_service', None)
    if existing is not None:
        return existing
    from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
    from agents.core.acquisition.sandbox_profile import (
        AcquisitionSandboxProfile,
        SandboxProfileError,
    )
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.paths import data_path
    root = data_path('provider-plugins')
    try:
        profile = AcquisitionSandboxProfile(image=env_str('JARVIS_ACQUISITION_SANDBOX_IMAGE'))
    except SandboxProfileError:
        profile = None       # the hub starts; staging and answering refuse and name the setting
    service = ProviderInstallService(root=root,
        signing=ManagedSigningKeyStore(data_path('acquisition') / 'signing'),
        profile=profile,
        kernel=lambda: make_action_kernel(orch), enabled=enabled, home=str(root),
        audit=getattr(orch, 'audit', None))
    orch.provider_install_service = service
    return service

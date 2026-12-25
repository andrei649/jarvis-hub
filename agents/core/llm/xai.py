"""Fixed xAI Responses policy with bounded, invocation-owned encrypted replay."""
import json
import weakref
from dataclasses import replace

import httpx

from .base import cloud_cap
from .egress import llm_async_client
from .provider_replay import (
    KEY,
    ProviderReplay,
    active_replay,
    projection,
    remember,
    validate_history,
)
from .provider_request import (
    apply_profile_request,
    prepare_profile_messages,
    profile_reasoning_config,
    profile_with_declarations,
    require_profile_base,
    require_profile_kind,
)
from .providers import DEFAULT_REGISTRY
from .providers.admitted_profiles import AdmittedProviderProfile, prepare_admitted_profile
from .providers.native_transport import native_admitted_client
from .reasoning_effort import ReasoningEffortRefused, clamp_vocabulary
from .request_context import (
    current_session,
    ensure_reasoning_active,
    selected_reasoning,
)
from .responses import TIMEOUT, ResponsesBackend
from .responses_dialect import (
    MAX_TEXT,
    ResponsesRefused,
    cut_short,
    encoded,
    identifier,
    input_items,
    parse_response,
    text,
)

XAI_PROFILE = DEFAULT_REGISTRY.get('xai')
GROK_LEVELS = XAI_PROFILE.reasoning_declarations


class XAIBackend(ResponsesBackend):
    supports_provider_replay = True
    #: What a Responses provider with encrypted reasoning differs in (``ramp_router``, H680).
    provider = 'xai'
    kind = 'xai-responses'
    #: A reasoning item without its encrypted text is refused, or left out of what is sent back.
    requires_ciphertext = True
    error = "[xAI Responses error: request could not be completed]"

    def _accept_completion(self):
        ensure_reasoning_active()
        active_replay()
    endpoint = 'https://api.x.ai/v1/responses'

    def _admits(self, profile, model):
        return isinstance(model, str) and model in profile.fallback_models

    def __init__(self, api_key, *, reasoning_effort='', effort_declarations=None,
                 auth_pool=None,
                 transport=None, profile=None, model=None):
        self.api_key = api_key
        self.auth_pool = auth_pool
        # H372 — which account answered each running tool loop (weak: ends with the loop).
        self._accounts = weakref.WeakKeyDictionary()
        self.reasoning_effort = reasoning_effort
        self.profile = (profile if isinstance(profile, AdmittedProviderProfile) else
                        profile_with_declarations(
                            profile or XAI_PROFILE, effort_declarations, defaults=GROK_LEVELS))
        require_profile_kind(self.profile, self.kind, 'responses')
        from .providers.selected_runtime import current_construction
        selected = current_construction()
        if selected is None:
            require_profile_base(self.profile, self.endpoint.rsplit('/', 1)[0])
        else:
            self.endpoint = str(self.profile.default_base_url).rstrip('/') + '/responses'
        self._replay_owner = object()
        if isinstance(self.profile, AdmittedProviderProfile):
            if (model not in (self.profile.fallback_models if selected is not None
                              else XAI_PROFILE.fallback_models)
                    or transport is not None and type(transport) is not httpx.MockTransport):
                raise ResponsesRefused()
            self.client = native_admitted_client(
                self.profile, api_key, model or self.profile.fallback_models[0],
                timeout=TIMEOUT, inner=transport)
        else:
            self.client = llm_async_client(self.provider, timeout=TIMEOUT, transport=transport,
                                          follow_redirects=False, trust_env=False)

    def context_window(self, model):
        # Only the currently documented exact model window is asserted.
        return 500000 if model == 'grok-4.6' else None

    def _payload(self, model, messages, max_tokens, temperature, tools=(), *, profile=None):
        profile = profile or self.profile
        ensure_reasoning_active()

        if not self._admits(profile, model):
            raise ResponsesRefused()
        if isinstance(self.profile, AdmittedProviderProfile):
            plain_messages = [{key: value for key, value in message.items() if key != KEY}
                              for message in messages]
            prepared = prepare_profile_messages(profile, plain_messages)
            messages = [{**row, **({KEY: original[KEY]} if KEY in original else {})}
                        for row, original in zip(prepared, messages, strict=True)]

        validate_history(messages, owner=self._replay_owner, provider=self.provider, model=model)
        plain = input_items(messages, allow_provider_replay=True)
        native, offset = [], 0
        for message in messages:
            calls = message.get('tool_calls', [])
            count = (int(bool(message.get('content')) or not calls) + len(calls)
                     if message.get('role') != 'tool' else 1)
            envelope = message.get(KEY)
            native.extend(json.loads(envelope.items) if envelope is not None
                          else plain[offset:offset + count])
            offset += count
        payload = {'model': model, 'input': native, 'store': False,
                   'include': ['reasoning.encrypted_content'],
                   'max_output_tokens': min(cloud_cap(max_tokens), 32768), 'temperature': temperature}

        apply_profile_request(
            profile, payload, cap_key="max_output_tokens",
            context={"reasoning_config": profile_reasoning_config(
                profile, model, self.reasoning_effort)},
        )
        level, reason = clamp_vocabulary(
            profile.supported_reasoning_efforts(model),
            selected_reasoning(self.reasoning_effort))

        if reason == 'below-minimum':
            raise ReasoningEffortRefused()
        if level is not None:
            payload['reasoning'] = {'effort': level}
        if tools:
            payload['tools'] = [{'type': 'function', 'name': t.name, 'description': t.description,
                                 'parameters': t.input_schema, 'strict': False} for t in tools]
            payload['tool_choice'] = 'auto'
        encoded(payload)
        return payload

    async def _prepared_payload(self, model, messages, max_tokens, temperature, tools=()):
        if not self._admits(self.profile, model):
            raise ResponsesRefused()
        plain = [{key: value for key, value in message.items() if key != KEY}
                 for message in messages]
        profile = await prepare_admitted_profile(
            self.profile, model=model, messages=plain,
            reasoning_config=profile_reasoning_config(
                self.profile, model, self.reasoning_effort),
            session_id=current_session() or None,
        )
        return self._payload(model, messages, max_tokens, temperature, tools,
                             profile=profile), profile

    def _parse_response(self, value, model):
        encoded(value)
        if not isinstance(value, dict) or not isinstance(value.get('output'), list):
            raise ResponsesRefused()
        if (cut := cut_short(value)) is not None:
            return cut
        rows = value['output']
        if len(rows) > 256:
            raise ResponsesRefused()
        native, ordinary, ids = [], [], set()
        for row in rows:
            if not isinstance(row, dict) or row.get('status', 'completed') != 'completed':
                raise ResponsesRefused()
            optional = {key: row[key] for key in ('id', 'status') if key in row}
            if 'id' in row:
                item_id = row['id']
                if not isinstance(item_id, str) or len(item_id) > 256:
                    raise ResponsesRefused()
                if item_id:
                    if item_id in ids:
                        raise ResponsesRefused()
                    ids.add(item_id)
            kind = row.get('type')
            if kind == 'reasoning':
                ciphertext = row.get('encrypted_content')
                if ciphertext is None and not self.requires_ciphertext:
                    continue
                if (not isinstance(ciphertext, str) or not ciphertext
                        or len(ciphertext.encode('utf-8')) > MAX_TEXT):
                    # Never retain or expose provider plaintext reasoning.
                    raise ResponsesRefused()
                for key, block_type in [('summary', 'summary_text'), ('content', 'reasoning_text')]:
                    blocks = row.get(key, [] if key == 'content' else None)
                    if not isinstance(blocks, list) or any(
                        not isinstance(block, dict) or block.get('type') != block_type
                        or not isinstance(block.get('text'), str) for block in blocks
                    ):
                        raise ResponsesRefused()
                native.append({'type': kind, **optional,
                               'summary': [], 'encrypted_content': ciphertext})
            elif kind == 'function_call':
                identifier(row.get('call_id'))
                identifier(row.get('name'))
                text(row.get('arguments'))
                ordinary.append(row)
                native.append({**optional, **{k: row[k] for k in ('type', 'call_id', 'name', 'arguments')}})
            elif kind == 'message':
                ordinary.append(row)
                native.append({'type': kind, **optional,
                               'role': row.get('role'), 'content': [
                                   {k: b[k] for k in ('type', 'text' if b.get('type') == 'output_text' else 'refusal')}
                                   for b in row.get('content', [])]})
            else:
                raise ResponsesRefused()
        turn = parse_response({**value, 'output': ordinary})
        if turn.tool_calls:
            envelope = ProviderReplay(self.provider, model, self._replay_owner,
                                      active_replay(required=True), current_session(),
                                      encoded(native), projection(turn.as_assistant_message()))
            turn = replace(turn, provider_replay=envelope)
        return turn

    async def generate_tool_turn(self, model, messages, tools, max_tokens=1024, temperature=0.7,
                                 on_token=None):
        active_replay(required=True)
        turn = await super().generate_tool_turn(model, messages, tools, max_tokens, temperature, on_token)
        ensure_reasoning_active()
        active_replay(required=True)
        if turn.provider_replay is not None:
            remember(turn.provider_replay)
        return turn

    def _pooled(self, payload):
        """As for every provider, except inside a tool loop: the encrypted reasoning it sends
        back can be read only by the account that wrote it, so those rounds keep that key and
        a refusal ends the turn. The next message starts on the next key."""
        if self.auth_pool is None:
            return None
        from .key_pools import PoolAuth

        life = active_replay()
        sealed = any(row.get('type') == 'reasoning' for row in payload['input'])
        accounts = self._accounts

        class _Remembered(PoolAuth):
            def auth_flow(self, request):
                yield from super().auth_flow(request)
                if life is not None:
                    accounts[life] = self.lease

        return _Remembered(self.auth_pool, self.provider, affinity=current_session(), pinned=sealed,
                           lease=accounts.get(life) if sealed and life is not None else None)

    async def _request(self, payload, *, profile=None):
        active_replay()
        turn = await super()._request(payload, profile=profile)
        self._accept_completion()
        return turn

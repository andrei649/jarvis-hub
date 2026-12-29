"""H361: a third-party provider arrives as a package; the owner reviews, approves, keys, chooses
and withdraws it from the command line and from the panel's own requests.

The CLI's ``main()`` talks to the real routes over the real service, store, Action Kernel and key
vault. Only DNS, the provider's HTTP answer and the container are stand-ins."""
import base64
import email.message
import hashlib
import io
import json
import os
import shutil
import sys
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from agents.cli.client import HubError, _error_details
from agents.cli.nerva import Context, main
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.security.capability import KillSwitch
from tests.test_h361_provider_hook_runtime import IMAGE, SimulatedSealedRunner

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='POSIX provider package store')

HEADERS = {'X-Admin-Token': 'synthetic-install-owner'}
PATH = '/api/llm/provider-packages'
KEY = 'synthetic-key-typed-by-the-owner'
HOOKS = ['prepare_messages', 'build_extra_body', 'build_api_kwargs_extras']
MANIFEST = {'schema_version': 1, 'id': 'acme-ai', 'aliases': ['acme']}
SUGGESTED = {'display_name': 'Acme AI', 'default_base_url': 'https://synthetic.invalid/v1',
             'auth_type': 'bearer', 'fallback_models': ['acme-chat'], 'hooks': HOOKS}
MAIN = ('def register_provider():\n    return ' + repr({'id': 'acme-ai', 'hooks': HOOKS}) + '\n'
        'def prepare_messages(messages):\n    return messages\n'
        'def build_extra_body(**kwargs):\n    return {"from_package": True}\n'
        'def build_api_kwargs_extras(**kwargs):\n    return {}, {}\n')


def drop(directory, *, manifest=MANIFEST, suggested=SUGGESTED, code=MAIN):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'provider.json').write_text(json.dumps(manifest))
    (directory / 'main.py').write_text(code)
    if suggested is not None:
        (directory / 'profile.json').write_text(json.dumps(suggested))


class Hub:
    """The CLI's client over the real app; an error is decoded by the client's own code."""

    def __init__(self, web):
        self.http, self.headers = TestClient(web), dict(HEADERS)

    def request(self, method, path, body=None):
        answer = self.http.request(method, path, headers=self.headers, json=body)
        if answer.status_code >= 400:
            reason, _, _, code, message, needs = _error_details(urllib.error.HTTPError(
                path, answer.status_code, 'refused', email.message.Message(), io.BytesIO(answer.content)))
            raise HubError(answer.status_code, reason, code=code, message=message, needs=needs)
        return answer.json()


@pytest.fixture(scope='module')
def parser():
    """The real command line, built once: building it is most of what a command costs here."""
    from agents.cli import nerva

    return nerva.build_parser()


@pytest.fixture
def hub(tmp_path, monkeypatch, parser):
    """A hub composed as in production: switches in the environment, state under its data folder."""
    from agents import web
    from agents.core import app_state, settings_db
    from agents.core.llm import data_handling
    from agents.core.llm.providers import selected_runtime
    from agents.core.routers import autonomy, models_llm

    monkeypatch.setattr('agents.cli.nerva.build_parser', lambda: parser)
    monkeypatch.setenv('JARVIS_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('JARVIS_PROVIDER_PLUGINS', '1')
    monkeypatch.setenv('JARVIS_ACTION_KERNEL', '1')
    monkeypatch.setenv('JARVIS_ACQUISITION_SANDBOX_IMAGE', IMAGE)
    monkeypatch.setattr(settings_db, 'DB_PATH', tmp_path / 'settings.db')
    monkeypatch.setattr(settings_db, '_initialized', False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(web, '_admin_configured', lambda: True)
    monkeypatch.setattr(web, '_admin_credential_ok', lambda token: token == HEADERS['X-Admin-Token'])
    monkeypatch.setattr(selected_runtime, 'resolve_and_validate', lambda host, mode: (['93.184.216.34'], None))
    monkeypatch.setattr(data_handling, '_scope_key', lambda: b'x' * 32)
    events = []
    orch = SimpleNamespace(autonomy=SimpleNamespace(policy=AutonomyPolicy()), capabilities=None,
                           kill_switch=KillSwitch(tmp_path / 'kill.json'), intent_log=None,
                           audit=SimpleNamespace(log=events.append), provider_install_service=None)
    for module in (models_llm, autonomy, app_state):
        monkeypatch.setattr(module, 'get_orch', lambda: orch)
    bridge = Hub(web.app)

    def cli(*args, typed='', url='http://127.0.0.1:8080'):
        out, err = io.StringIO(), io.StringIO()
        code = main(['provider', 'package', *args], context=Context(
            environ={'NERVA_HUB_URL': url}, out=out, err=err, inp=io.StringIO(typed),
            client_factory=lambda _env: bridge))
        return code, out.getvalue() + err.getvalue()

    return SimpleNamespace(cli=cli, http=bridge.http, orch=orch, events=events, home=tmp_path / 'home',
                           drop=tmp_path / 'home' / 'provider-plugins' / 'incoming')


def service(hub):
    from agents.core.llm.providers.install_service import get_install_service

    found = get_install_service(hub.orch)
    found.runner = SimulatedSealedRunner()
    return found


def overview(hub):
    code, said = hub.cli('list', '--json')
    assert code == 0, said
    return json.loads(said)


def staged(hub, name='acme-ai'):
    """Drop, key, stage: the state in which the owner is asked."""
    if not any(row['id'] == 'signing_key' and row['ok'] for row in overview(hub)['checks']):
        assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / name)
    code, said = hub.cli('stage', name)
    assert code == 0, said
    return max(overview(hub)['packages'], key=lambda row: row['state'] == 'staged')


def installed(hub):
    row = staged(hub)
    assert hub.cli('approve', row['artifact_id'], '--hash', row['package_hash'])[0] == 0
    assert hub.cli('activate', row['artifact_id'])[0] == 0
    return row


@pytest.mark.asyncio
async def test_the_owner_installs_keys_chooses_and_withdraws_a_provider_from_the_command_line(hub):
    from agents.core.llm.backend_factory import construct_selected_backend
    from agents.core.llm.data_handling import physical_request_scope

    first = hub.cli('list')[1]
    assert 'nerva provider package signing-key' in first and str(hub.drop / 'user') in first
    drop(hub.drop / 'user' / 'acme-ai')
    code, said = hub.cli('stage', 'acme-ai')
    assert code == 1 and 'signing key' in said
    assert hub.cli('signing-key')[0] == 0
    code, said = hub.cli('signing-key')
    assert code == 1 and 'already has its signing key' in said
    assert 'nerva provider package stage acme-ai' in hub.cli('list')[1]

    code, review = hub.cli('stage', 'acme-ai')
    assert code == 0
    row = overview(hub)['packages'][0]
    for shown in ('https://synthetic.invalid/v1', 'acme-chat', 'bearer', 'unknown policy', IMAGE,
                  row['package_hash'], 'Nothing runs yet'):
        assert shown in review
    artifact, digest = row['artifact_id'], row['package_hash']

    # Consent is for these bytes, before anything can be installed or keyed.
    assert hub.cli('activate', artifact)[0] == 2
    assert hub.cli('credential-set', 'acme-ai', typed=KEY + '\n')[0] == 2
    code, said = hub.cli('approve', artifact, '--hash', '0' * 64)
    assert code == 2 and "not this package's hash" in said
    assert hub.cli('approve', artifact, '--hash', digest)[0] == 0
    assert overview(hub)['packages'][0]['state'] == 'approved'
    code, said = hub.cli('activate', artifact)
    assert code == 0 and 'model that answers is unchanged' in said
    assert 'No package provider is chosen' in hub.cli('selection')[1]

    # Selection waits for the key and for both warnings.
    accepted = ('--acknowledge-unknown-price', '--acknowledge-data-policy')
    code, said = hub.cli('select', 'acme-ai', *accepted)
    assert code == 1 and 'credential unavailable' in said
    code, said = hub.cli('credential-set', 'acme-ai', typed=KEY + '\n')
    assert code == 0 and KEY not in said
    code, said = hub.cli('select', 'acme-ai', '--acknowledge-unknown-price')
    assert code == 2 and '--acknowledge-data-policy' in said and 'synthetic.invalid' in said
    assert hub.cli('select', 'acme-ai', *accepted)[0] == 0
    assert hub.cli('selection')[1].strip() == 'acme-ai acme-chat'

    # The chosen package answers a streamed request with the key the owner typed.
    runtime = service(hub).selected_runtime()
    backend = construct_selected_backend(runtime)
    runtime.bind_backend(backend, SimpleNamespace(_data_handling_used={}))
    wire, words = [], []
    backend.client._transport.inner = httpx.MockTransport(lambda request: wire.append(
        (request.headers['authorization'], json.loads(request.content))) or httpx.Response(
            200, headers={'content-type': 'text/event-stream'},
            text='data: {"choices":[{"delta":{"content":"hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'))
    with physical_request_scope(lambda: None):
        answer = await backend.generate_stream('acme-chat', 'hi', on_token=words.append)
    await backend.aclose()
    assert answer == 'hello' and words == ['hello']
    assert wire[0][0] == 'Bearer ' + KEY and wire[0][1]['from_package'] is True

    # Withdrawal: no route, no key, and the same bytes cannot come back without a new approval.
    assert hub.cli('clear')[0] == 0
    assert 'No package provider is chosen' in hub.cli('clear')[1]
    code, said = hub.cli('revoke', 'acme-ai')
    assert code == 0 and 'its key is deleted' in said
    assert overview(hub)['packages'][0]['state'] == 'revoked'
    vault, record = service(hub)._credentials(), service(hub)._store().inspect(artifact)
    from agents.core.llm.providers.credentials import credential_binding
    assert vault.status(credential_binding(record, service(hub).home))['configured'] is False
    assert hub.cli('activate', artifact)[0] == 2
    assert hub.cli('credential-set', 'acme-ai', typed=KEY + '\n')[0] == 2
    assert hub.cli('discard', artifact)[0] == 0 and overview(hub)['packages'] == []
    assert KEY not in repr(hub.events)


def test_the_first_request_of_the_console_form_is_accepted_by_the_hub(hub):
    """The body frontend/src/panels/provider-packages.test.tsx pins, sent to the real route."""
    assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / 'addon', manifest={'schema_version': 1, 'id': 'synthetic-addon', 'aliases': []})
    answer = hub.http.post(PATH + '/stage', headers=HEADERS, json={
        'candidate': 'addon', 'source': 'user', 'hooks': HOOKS, 'replacement_target': None,
        'profile': {'id': 'synthetic-addon', 'display_name': 'Synthetic Addon', 'aliases': [],
                    'backend_kind': 'openai-compatible', 'api_mode': 'chat_completions',
                    'default_base_url': 'https://api.example.org/v1', 'auth_type': 'bearer',
                    'data_policy': 'unknown', 'capabilities': ['chat', 'cloud'],
                    'fallback_models': ['addon-chat']}})
    assert answer.status_code == 200, answer.text
    assert overview(hub)['packages'][0]['declared']['models'] == ['addon-chat']


def test_a_package_whose_hooks_could_never_run_is_refused_before_it_is_approved(hub):
    assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / 'acme-ai')
    code, said = hub.cli('stage', 'acme-ai', '--hook', 'build_headers')
    assert code == 1 and 'prepare_messages' in said
    assert overview(hub)['packages'] == []


def test_the_console_can_choose_and_choose_again_with_the_revision_the_status_gives_it(hub):
    """The panel knows only this status; a revision it had to guess was always refused."""
    path = '/api/admin/llm/provider-selection'
    row = installed(hub)
    assert hub.cli('credential-set', 'acme-ai', typed=KEY)[0] == 0
    for _again in range(2):
        now = hub.http.get(path, headers=HEADERS).json()
        assert now['status'] == 'unselected'
        chosen = hub.http.put(path, headers=HEADERS, json={
            'provider': 'acme-ai', 'package_hash': row['package_hash'], 'model': 'acme-chat',
            'expected_revision': now['revision'], 'acknowledge_unknown_price': True,
            'acknowledge_data_policy': True})
        assert chosen.status_code == 200, chosen.text
        assert hub.cli('clear')[0] == 0


@pytest.mark.parametrize('declared, said', [
    ({'backend_kind': 'anthropic', 'api_mode': 'chat_completions'}, 'anthropic_messages'),
    ({'capabilities': ['chat']}, 'cloud'),
    ({'capabilities': ['cloud']}, 'chat')])
def test_a_declaration_that_could_never_answer_is_refused_before_it_is_approved(hub, declared, said):
    assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / 'acme-ai', suggested={**SUGGESTED, **declared})
    code, refusal = hub.cli('stage', 'acme-ai')
    assert code == 1 and said in refusal
    assert overview(hub)['packages'] == []


@pytest.mark.parametrize('missing', ['NERVA_ACQUISITION_SANDBOX_IMAGE', 'install Docker'])
def test_choosing_a_provider_that_cannot_run_yet_says_what_is_missing(hub, monkeypatch, missing):
    installed(hub)
    assert hub.cli('credential-set', 'acme-ai', typed=KEY)[0] == 0
    hub.orch.provider_install_service = None                 # a restart
    if missing == 'install Docker':
        monkeypatch.setattr('shutil.which', lambda *_args, **_options: None)
    else:
        monkeypatch.setenv('JARVIS_ACQUISITION_SANDBOX_IMAGE', '')
    code, said = hub.cli('select', 'acme-ai', '--acknowledge-unknown-price', '--acknowledge-data-policy')
    assert code == 0 and missing in said and 'answers from now on' not in said


def test_a_newer_copy_and_a_withdrawn_choice_both_say_what_to_do_next(hub):
    row = installed(hub)
    assert hub.cli('credential-set', 'acme-ai', typed=KEY)[0] == 0
    assert hub.cli('select', 'acme-ai', '--acknowledge-unknown-price', '--acknowledge-data-policy')[0] == 0
    drop(hub.drop / 'user' / 'acme-ai', code=MAIN + '# newer\n')
    assert hub.cli('stage', 'acme-ai')[0] == 0
    newer = next(item for item in overview(hub)['packages'] if item['artifact_id'] != row['artifact_id'])
    steps = (('approve', newer['artifact_id'], '--hash', newer['package_hash']), ('activate', newer['artifact_id']))
    assert hub.cli(*steps[0])[0] == 0
    code, said = hub.cli(*steps[1])
    assert code == 1 and 'revoke the provider first, then approve this one again' in said
    code, said = hub.cli('revoke', 'acme-ai')
    assert code == 0 and 'nerva provider package clear' in said
    assert [hub.cli(*step)[0] for step in steps] == [0, 0]


def test_what_waits_for_the_owner_is_still_there_after_a_restart(hub):
    row = staged(hub)
    hub.http.post(f"{PATH}/{row['artifact_id']}/propose", headers=HEADERS)
    hub.orch.provider_install_service = None
    again = overview(hub)['packages'][0]
    assert (again['artifact_id'], again['state']) == (row['artifact_id'], 'pending')
    assert hub.cli('deny', row['artifact_id'], '--hash', row['package_hash'])[0] == 0
    assert overview(hub)['packages'][0]['state'] == 'denied'
    assert hub.cli('activate', row['artifact_id'])[0] == 2


def test_only_the_owner_can_list_key_or_discard(hub):
    row = staged(hub)
    for method, path in (('GET', PATH), ('POST', PATH + '/signing-key'),
                         ('DELETE', f"{PATH}/{row['artifact_id']}")):
        assert hub.http.request(method, path).status_code == 401
        assert hub.http.request(method, path, headers={'X-Admin-Token': 'guest'}).status_code in (401, 403)
    assert len(overview(hub)['packages']) == 1


def test_an_active_package_is_revoked_before_it_can_be_discarded(hub):
    row = installed(hub)
    assert hub.cli('credential-set', 'acme-ai', typed=KEY)[0] == 0
    code, said = hub.cli('discard', row['artifact_id'])
    assert code == 1 and 'revoke the provider first' in said
    assert 'a key is saved' in hub.cli('credential-status', 'acme-ai')[1]
    assert hub.cli('credential-delete', 'acme-ai')[1].strip() == 'acme-ai: no key is saved'


def test_a_key_that_could_not_be_deleted_is_reported_and_goes_with_the_package(hub, monkeypatch):
    from agents.core.llm.providers.credentials import ProviderCredentialStore

    row = installed(hub)
    assert hub.cli('credential-set', 'acme-ai', typed=KEY)[0] == 0
    delete = ProviderCredentialStore.delete

    def full_disk(self, binding):
        raise OSError('no space left')

    monkeypatch.setattr(ProviderCredentialStore, 'delete', full_disk)
    code, said = hub.cli('revoke', 'acme-ai')
    assert code == 0 and 'could not be deleted' in said
    code, said = hub.cli('discard', row['artifact_id'])
    assert code == 1 and 'nothing was discarded' in said and len(overview(hub)['packages']) == 1
    monkeypatch.setattr(ProviderCredentialStore, 'delete', delete)
    assert hub.cli('discard', row['artifact_id'])[0] == 0 and overview(hub)['packages'] == []


def test_a_broken_or_linked_package_is_named_and_hides_no_other(hub, tmp_path):
    overview(hub)
    root = hub.drop / 'user'
    drop(root / 'good')
    drop(root / 'bad-json')
    (root / 'bad-json' / 'provider.json').write_text('{')
    (root / 'empty').mkdir()
    drop(root / 'deep')
    (root / 'deep' / 'provider.json').write_text('[' * 16_000)
    drop(root / 'deep-proposal')
    (root / 'deep-proposal' / 'profile.json').write_text('[' * 16_000)
    drop(root / 'claims', suggested={**SUGGESTED, 'data_policy': 'no-training'})
    drop(root / 'escape', suggested={**SUGGESTED, 'display_name': 'x\x1b[2J'})
    drop(root / 'here', suggested={**SUGGESTED, 'capabilities': ['chat', 'local']})
    drop(tmp_path / 'elsewhere')
    (root / 'linked').symlink_to(tmp_path / 'elsewhere')
    found = {row['name']: row['problem'] for row in overview(hub)['candidates']}
    assert found.pop('good') is None
    assert set(found) == {'bad-json', 'deep', 'deep-proposal', 'empty', 'claims', 'escape', 'here', 'linked'} and all(found.values())
    assert 'data_policy' not in found['claims'] and 'may only hold' in found['claims']
    assert '\x1b' not in hub.cli('list')[1]
    code, said = hub.cli('stage', 'claims')
    assert code == 2 and 'may only hold' in said


def test_a_package_that_replaces_one_of_nervas_providers_needs_the_owner_to_say_so(hub):
    assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / 'mine', manifest={
        'schema_version': 1, 'id': 'openrouter', 'aliases': [], 'replacement_target': 'openrouter'})
    code, said = hub.cli('stage', 'mine')
    assert code == 2 and '--replace openrouter' in said
    code, said = hub.cli('stage', 'mine', '--replace', 'openrouter')
    assert code == 0 and 'replaces:' in said


def test_the_owners_own_declaration_is_used_when_the_package_proposes_none(hub, tmp_path):
    assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / 'acme-ai', suggested=None)
    code, said = hub.cli('stage', 'acme-ai')
    assert code == 2 and '--base-url, --model, --auth-type' in said
    code, said = hub.cli('stage', 'acme-ai', '--base-url', 'https://synthetic.invalid/v1',
                         '--model', 'one', '--model', 'two', '--auth-type', 'none', '--data-policy', 'no-training')
    assert code == 0 and 'one, two' in said and 'as you declared' in said
    declared = tmp_path / 'declared.json'
    declared.write_text(json.dumps({**SUGGESTED, 'default_headers': {'X-Team': 'private-value'},
                                    'default_max_tokens': 64}))
    code, said = hub.cli('stage', 'acme-ai', '--profile', str(declared))
    assert code == 0 and 'X-Team' in said and 'private-value' not in said and 'default_max_tokens' in said


def test_a_package_installed_with_pip_is_reviewed_from_its_recorded_files_and_never_imported(
        hub, tmp_path, monkeypatch):
    site = tmp_path / 'site'
    drop(site / 'acme_nerva', code='raise SystemExit("imported")\n' + MAIN)
    info = site / 'acme_nerva-1.0.dist-info'
    info.mkdir()
    (info / 'METADATA').write_text('Metadata-Version: 2.1\nName: acme-nerva\nVersion: 1.0\n')
    (info / 'entry_points.txt').write_text('[nerva.model_providers]\nacme-ai = acme_nerva\n')
    rows = []
    for file in ('provider.json', 'main.py', 'profile.json'):
        digest = hashlib.sha256((site / 'acme_nerva' / file).read_bytes()).digest()
        rows.append(f"acme_nerva/{file},sha256={base64.urlsafe_b64encode(digest).rstrip(b'=').decode()},1")
    (info / 'RECORD').write_text('\n'.join([*rows, 'acme_nerva-1.0.dist-info/RECORD,,', '']))
    monkeypatch.syspath_prepend(str(site))

    assert hub.cli('signing-key')[0] == 0
    assert 'nerva provider package stage acme-ai --source pip' in hub.cli('list')[1]
    code, said = hub.cli('stage', 'acme-ai', '--source', 'pip')
    assert code == 0, said
    row = overview(hub)['packages'][0]
    assert row['member_count'] == 3 and row['provider_id'] == 'acme-ai'
    assert 'acme_nerva' not in sys.modules
    assert [path.name for path in hub.drop.iterdir() if path.name.startswith('.pip-')] == []

    (site / 'acme_nerva' / 'main.py').write_text(MAIN + '# changed after pip wrote it\n')
    code, said = hub.cli('stage', 'acme-ai', '--source', 'pip')
    assert code == 1 and 'changed after it was installed' in said
    assert len(overview(hub)['packages']) == 1

    # On Windows such a name leaves the directory it is copied to.
    for name in ('..\\..\\out.py', 'C:out.py'):
        (site / 'acme_nerva' / name).write_bytes(b'')
        empty = base64.urlsafe_b64encode(hashlib.sha256(b'').digest()).rstrip(b'=').decode()
        (info / 'RECORD').write_text(f'{rows[0]}\n{rows[2]}\nacme_nerva/{name},sha256={empty},0\n')
        code, said = hub.cli('stage', 'acme-ai', '--source', 'pip')
        assert code == 1 and 'cannot be copied safely' in said


@pytest.mark.parametrize('image', ['', 'python:3.12'])
def test_without_a_pinned_sandbox_image_the_hub_starts_and_says_what_is_missing(hub, monkeypatch, image):
    from agents.core.llm.providers.install_service import get_install_service

    monkeypatch.setenv('JARVIS_ACQUISITION_SANDBOX_IMAGE', image)
    assert get_install_service(hub.orch) is not None         # model detection asks this at every start
    assert 'NERVA_ACQUISITION_SANDBOX_IMAGE' in hub.cli('list')[1]
    assert hub.cli('signing-key')[0] == 0
    drop(hub.drop / 'user' / 'acme-ai')
    code, said = hub.cli('stage', 'acme-ai')
    assert code == 1 and 'NERVA_ACQUISITION_SANDBOX_IMAGE' in said


def test_with_the_switch_off_the_list_names_it_and_nothing_is_created(hub, monkeypatch):
    monkeypatch.delenv('JARVIS_PROVIDER_PLUGINS')
    code, said = hub.cli('list')
    assert code == 0 and said.strip() == 'needed: set NERVA_PROVIDER_PLUGINS=1 and restart the hub'
    assert hub.cli('signing-key')[0] == 1
    assert not hub.home.exists() or not list(hub.home.rglob('*'))


def test_a_managed_hub_keeps_its_administrators_choice(hub, monkeypatch):
    from agents.core import managed_scope

    row = staged(hub)

    def refuse(**_kwargs):
        raise managed_scope.ManagedRefused('this hub is managed')

    monkeypatch.setattr(managed_scope, 'check_llm_write', refuse)
    for args in (('discard', row['artifact_id']), ('signing-key',)):
        assert hub.cli(*args)[0] != 0
    assert len(overview(hub)['packages']) == 1


def test_a_key_is_never_sent_over_plain_http_to_another_computer(hub):
    installed(hub)
    code, said = hub.cli('credential-set', 'acme-ai', typed=KEY, url='http://nerva-box.lan:8080')
    assert code == 4 and 'over https' in said and KEY not in said
    assert 'no key is saved' in hub.cli('credential-status', 'acme-ai')[1]


def test_an_existing_signing_key_survives_a_hub_that_remembers_none(hub):
    from agents.core.acquisition.managed_signing import ManagedSigningKeyStore

    found = service(hub)
    assert found.signing._load()['active'] is None
    ManagedSigningKeyStore(found.signing.root).provision(key_id='earlier', version=3, key=b'k' * 32)
    code, said = hub.cli('signing-key')
    assert code == 1 and 'already has' in said
    assert ManagedSigningKeyStore(found.signing.root).active_identity() == ('earlier', 3)
    assert found.signing.active_identity() == ('earlier', 3)


def damage(signing, how):
    """What a disk, a careless copy or a locked keychain does to the folder of the signing key."""
    if how == 'the key file is gone':
        (signing / 'keys.enc').unlink()
    elif how == 'the folder is gone':
        shutil.rmtree(signing)
    elif how == 'the cipher of the key file is gone':
        for file in signing.glob('key-cipher.json.*'):
            file.unlink()
    elif how == 'the keychain line is damaged':
        (signing / 'key-cipher.json.key').write_text('nerva-wrapped:v1:cut off')
    else:
        shutil.rmtree(signing)
        from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
        ManagedSigningKeyStore(signing).provision(key_id='owner', version=1, key=b'n' * 32)


@pytest.mark.parametrize('how', [
    'the key file is gone', 'the folder is gone', 'the cipher of the key file is gone',
    'the keychain line is damaged', 'another key took its place'])
def test_a_lost_signing_key_is_named_with_the_way_back_and_no_new_one_takes_its_place(hub, tmp_path, how):
    row = installed(hub)
    signing = hub.home / 'acquisition' / 'signing'
    shutil.copytree(signing, tmp_path / 'backup')
    damage(signing, how)
    left = {path.name: path.read_bytes() for path in signing.glob('*')}
    hub.orch.provider_install_service = None                 # a restart; model detection asks this at every start
    from agents.core.llm.providers.install_service import get_install_service
    assert get_install_service(hub.orch) is not None
    for args in (('list',), ('signing-key',), ('stage', 'acme-ai'), ('show', row['artifact_id']),
                 ('discard', row['artifact_id']), ('revoke', 'acme-ai'), ('credential-status', 'acme-ai')):
        code, said = hub.cli(*args)
        if args == ('signing-key',) and how == 'another key took its place':
            assert code == 1 and 'already has its signing key' in said
            continue
        assert code == 1 and str(signing) in said and 'restart the hub' in said, (args, said)
    answer = hub.http.post(f"{PATH}/{row['artifact_id']}/propose", headers=HEADERS)
    assert answer.status_code == 409
    if how != 'another key took its place':
        assert str(signing) in answer.json()['message']
    assert {name: raw for name, raw in ((path.name, path.read_bytes()) for path in signing.glob('*'))
            if name in left} == left and (signing / 'keys.enc').exists() == ('keys.enc' in left)

    # The way back it names works.
    shutil.rmtree(signing)
    shutil.copytree(tmp_path / 'backup', signing)
    hub.orch.provider_install_service = None
    assert overview(hub)['packages'][0]['state'] == 'active'
    assert hub.cli('revoke', 'acme-ai')[0] == 0


def test_without_a_backup_the_owner_can_start_again_with_a_new_signing_key(hub, tmp_path):
    installed(hub)
    assert hub.cli('credential-set', 'acme-ai', typed=KEY)[0] == 0
    assert hub.cli('select', 'acme-ai', '--acknowledge-unknown-price', '--acknowledge-data-policy')[0] == 0
    (hub.home / 'acquisition' / 'signing' / 'keys.enc').unlink()
    code, said = hub.cli('signing-key')          # the hub still remembers the key, and must not overwrite its place
    packages = hub.home / 'provider-plugins' / 'packages'
    assert code == 1 and 'move away ' + str(packages) in said
    hub.orch.provider_install_service = None
    assert 'cannot answer now' in hub.cli('selection')[1]
    assert hub.cli('clear')[0] == 0              # the usual route comes back without the key
    packages.rename(tmp_path / 'moved')
    assert 'nerva provider package signing-key' in hub.cli('list')[1]
    assert installed(hub)['provider_id'] == 'acme-ai'


def test_a_lost_key_that_signed_an_acquired_skill_is_not_replaced_from_here(hub):
    """Skills and extensions are signed with the same key; nothing of a provider need exist."""
    from agents.core.acquisition.package_store import AcquiredPackageStore

    acquired = AcquiredPackageStore(signing=service(hub).signing)
    acquired._commit([])
    assert 'nerva provider package signing-key' in hub.cli('list')[1]      # nothing is signed in an empty registry
    acquired.path.write_bytes(b'not readable: it may hold signed skills')
    said = hub.cli('list')[1]
    assert f'move away {acquired.root}' in said and 'nerva provider package signing-key' not in said
    code, said = hub.cli('signing-key')
    assert code == 1 and str(acquired.root) in said
    assert not service(hub).signing.path.exists()


@pytest.fixture
def page(hub, monkeypatch):
    """The Acquisition page's way to make the same key: its route over its own runtime."""
    from agents.core.acquisition.runtime import AcquisitionRuntime
    from agents.core.routers import acquisition

    hub.orch.acquisition = AcquisitionRuntime(enabled=lambda: True)
    hub.orch.acquisition.bind_promotion(tool_rpc=SimpleNamespace(), marketplace=SimpleNamespace())
    monkeypatch.setattr(acquisition, 'get_orch', lambda: hub.orch)
    return lambda: hub.http.post('/api/acquisition/signing-key', headers=HEADERS)


@pytest.mark.parametrize('switch', ['1', '0'])
def test_the_acquisition_page_makes_no_new_key_over_one_that_signed_a_provider(hub, page, monkeypatch, switch):
    installed(hub)
    key = hub.home / 'acquisition' / 'signing' / 'keys.enc'
    page()                                       # this side remembers the key too
    key.unlink()
    monkeypatch.setenv('JARVIS_PROVIDER_PLUGINS', switch)      # the packages are there with the switch off as well
    answer = page()
    assert answer.status_code == 503 and answer.json()['reason'] == 'signing_store_unavailable'
    sentence, = answer.json()['needs']
    assert str(key.parent) in sentence and str(hub.home / 'provider-plugins' / 'packages') in sentence
    assert not key.exists()
    if switch == '1':
        assert sentence in hub.cli('signing-key')[1]           # the same rule, in the same words


def test_a_key_made_again_from_one_place_is_the_key_the_other_signs_with(hub, page):
    from agents.core.acquisition.managed_signing import ManagedSigningKeyStore

    assert hub.cli('signing-key')[0] == 0
    assert page().json() == {'status': 'exists'}
    shutil.rmtree(hub.home / 'acquisition' / 'signing')        # nothing was signed with it
    assert page().json() == {'status': 'created'}
    assert staged(hub)['state'] == 'staged'
    hub.orch.provider_install_service = None                   # a restart reads both from the disk
    assert overview(hub)['packages'][0]['provider_id'] == 'acme-ai'

    shutil.rmtree(hub.home / 'provider-plugins' / 'packages')
    shutil.rmtree(hub.home / 'acquisition' / 'signing')
    assert hub.cli('signing-key')[0] == 0
    signed = hub.orch.acquisition.package_store.signing.sign({'name': 'acquired'})
    assert ManagedSigningKeyStore().verify({'name': 'acquired'}, signed)


def test_two_first_keys_asked_for_at_once_from_both_places_are_one(hub, page, monkeypatch):
    from agents.core.acquisition.managed_signing import ManagedSigningKeyStore

    written, provision = [], ManagedSigningKeyStore.provision

    def slow(self, **key):
        time.sleep(0.1)
        written.append(key['key'])
        provision(self, **key)

    hub.orch.acquisition.ensure_promotion()
    service(hub)
    monkeypatch.setattr(ManagedSigningKeyStore, 'provision', slow)
    with ThreadPoolExecutor(2) as pool:
        said, answer = pool.submit(hub.cli, 'signing-key'), pool.submit(page)
        ends = (said.result()[0] == 0, answer.result().json() == {'status': 'created'})
    assert sorted(ends) == [False, True] and len(written) == 1

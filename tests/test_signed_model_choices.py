"""Read-only signed model choices use installed metadata, not provider execution."""
from dataclasses import replace
from types import SimpleNamespace

from agents.core import settings_db
from agents.core.autonomy.consent_types import OwnerConsentActor
from agents.core.llm import provider_selection
from agents.core.llm.providers import ProviderProfile
from agents.core.llm.providers.install_service import ProviderInstallService
from agents.core.llm.providers.packages import ProviderRecord


def test_choices_project_signed_install_metadata_without_loading_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, 'DB_PATH', tmp_path / 'settings.db')
    monkeypatch.setattr(settings_db, '_initialized', False)
    settings_db.init_db(force=True)
    profile = ProviderProfile(
        'signed-cloud', 'Signed cloud', 'openai-compatible', auth_type='bearer',
        default_base_url='https://cloud.invalid:8443/private/v1',
        fallback_models=('model-a', 'model-b'), data_policy='unknown',
        data_policy_models=(('model-b', 'no-training', 'model-specific'),))
    record = ProviderRecord('a' * 32, 'signed-cloud', 'b' * 64, {}, None, profile,
                            (), (), 'user', 'owner-home', None)
    local = replace(record, provider_id='local-only', profile=replace(
        profile, id='local-only', backend_kind='ollama'))
    scoped_out = replace(record, provider_id='other-home', home='other-home', profile=replace(
        profile, id='other-home'))
    service = ProviderInstallService(root=tmp_path / 'providers', signing=None,
        profile=None, kernel=None, enabled=lambda: True, home='owner-home')
    monkeypatch.setattr(service, '_store', lambda: SimpleNamespace(
        list_active=lambda *, home: (record, local, scoped_out)))
    monkeypatch.setattr(service, '_credentials', lambda: (_ for _ in ()).throw(
        AssertionError('must not load credentials')))
    actor = OwnerConsentActor('owner', 'admin', lambda: True, principal_key='synthetic-owner')

    first = service.selection_choices(actor=actor)
    initial_revision = first['revision']
    assert initial_revision >= 0
    assert first == {'revision': initial_revision, 'choices': [
        {'provider': 'signed-cloud', 'model': 'model-a', 'package_hash': 'b' * 64,
         'host': 'cloud.invalid:8443', 'data_policy': 'unknown', 'active': False},
        {'provider': 'signed-cloud', 'model': 'model-b', 'package_hash': 'b' * 64,
         'host': 'cloud.invalid:8443', 'data_policy': 'no-training', 'active': False}]}
    binding = provider_selection.SelectionBinding(
        'local-owner-v1', 'owner-home', record.provider_id, 'model-b', record.source,
        record.artifact_id, record.package_hash, profile.default_base_url, 'bearer', 1,
        unknown_price_ack=True, data_policy_ack=True)
    provider_selection.compare_and_swap(
        settings_db.DB_PATH, binding, expected_revision=initial_revision)
    chosen = service.selection_choices(actor=actor)
    assert chosen['revision'] == initial_revision + 1
    assert [row['active'] for row in chosen['choices']] == [False, True]
    provider_selection.compare_and_clear(
        settings_db.DB_PATH, expected_revision=initial_revision + 1)
    cleared = service.selection_choices(actor=actor)
    assert cleared['revision'] == initial_revision + 2
    assert [row['active'] for row in cleared['choices']] == [False, False]

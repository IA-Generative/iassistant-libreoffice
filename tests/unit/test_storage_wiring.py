"""MainJob lit et écrit dans <UserConfig>/mirai/ ; les jetons du DM restent en
mémoire ; une clé retirée par le DM cesse de s'appliquer ; une version normale ne
garde pas le service d'IA de l'utilisateur."""

import json
import logging
import os
from unittest.mock import MagicMock

import pytest

from src.mirai import credentials, local_config
from src.mirai.shell import runtime
from src.mirai.shell.settings_result import apply_settings_result
from tests.stubs.helpers import http_response, refuse_settings_writes
from tests.stubs.uno_stubs import install, make_job, read_user_config, seed_user_config

install()

from src.mirai.core.shell_facade import MainJobShell


def _fetch(job, config):
    job._failover_ordered_urls = lambda: ["https://dm.example"]
    job._urlopen = MagicMock(return_value=http_response(config))
    return job._fetch_config(force=True)


def _first_migration_fails(monkeypatch):
    real = local_config.LocalConfig.migrate_legacy
    calls = []

    def migrate(self, home_dir):
        calls.append(home_dir)
        if len(calls) == 1:
            raise PermissionError("[WinError 5] Accès refusé")
        return real(self, home_dir)

    monkeypatch.setattr(local_config.LocalConfig, "migrate_legacy", migrate)


def test_failed_storage_preparation_is_retried_by_the_next_job(tmp_path, monkeypatch):
    _first_migration_fails(monkeypatch)
    make_job(config_dir=str(tmp_path))
    install_state = os.path.join(local_config.data_dir(str(tmp_path)),
                                 local_config.INSTALL_STATE_FILE)
    assert not os.path.exists(install_state)
    make_job(config_dir=str(tmp_path))
    assert os.path.exists(install_state)


def test_secret_renewed_during_the_session_survives_the_next_job(tmp_path, monkeypatch):
    settings = os.path.join(local_config.data_dir(str(tmp_path)), local_config.SETTINGS_FILE)
    local_config.write_json_atomic(settings, {"relay_client_key": "ancienne"})
    refuse_settings_writes(monkeypatch)
    make_job(config_dir=str(tmp_path)).set_config("relay_client_key", "nouvelle")
    assert make_job(config_dir=str(tmp_path)).get_config("relay_client_key", "") == "nouvelle"


def test_set_config_writes_settings_file_not_config_json(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    job.set_config("assistant_active_tab", "actions")
    assert read_user_config(str(tmp_path))["assistant_active_tab"] == "actions"
    legacy = tmp_path / "config.json"
    assert not legacy.exists() or "assistant_active_tab" not in legacy.read_text()


def test_dm_token_lives_in_memory_only(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    _fetch(job, {"config": {"llmToken": "SECRET-tok-123", "llm_api_tokens": "SECRET-tok-123"}})
    other = make_job(config_dir=str(tmp_path))
    other.config_cache = None
    other._hydrate_config_cache()
    assert other.get_config("llm_api_tokens", "") == "SECRET-tok-123"
    for folder, _dirs, files in os.walk(tmp_path):
        for name in files:
            assert "SECRET" not in open(os.path.join(folder, name), errors="ignore").read()


def test_key_removed_by_dm_stops_applying(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    _fetch(job, {"config": {"systemPrompt": "ancien"}})
    assert job._get_config_from_file("systemPrompt", "") == "ancien"
    _fetch(job, {"config": {"doc_url": "https://doc"}})
    assert job._get_config_from_file("systemPrompt", "") == ""


def test_keycloak_aliases_are_normalised_into_the_snapshot(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    _fetch(job, {"config": {"keycloak": {"issuerUrl": "https://sso", "realm": "r",
                                         "client_id": "c"}}})
    assert job._get_config_from_file("keycloakIssuerUrl", "") == "https://sso"
    assert job._get_config_from_file("keycloakRealm", "") == "r"
    assert "keycloakIssuerUrl" not in read_user_config(str(tmp_path))


def test_seeded_transport_still_drives_tests(tmp_path):
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_url": "https://dm"})
    job = make_job(config_dir=str(tmp_path))
    assert job._device_management_enabled() is True
    assert job._bootstrap_urls() == ["https://dm"]


def test_revoked_dm_token_is_forgotten(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    _fetch(job, {"config": {"llmToken": "tok-123456"}})
    _fetch(job, {"config": {"llmToken": ""}})
    assert credentials.recall(credentials.DM_LLM_TOKEN) == ""


def _package(tmp_path, model):
    path = tmp_path / "config.default.json"
    path.write_text(json.dumps({"llm_default_models": model}), encoding="utf-8")
    return str(path)


def _models(job, network, models):
    """La liste que le service d'IA a donnée à l'ouverture de la palette."""
    job.config_cache = None
    network.on("GET", "/models", {"data": [{"id": name} for name in models]})
    MainJobShell(job).refresh_models()
    network.settle()


def test_default_model_falls_back_to_the_dm_snapshot(tmp_path, network):
    job = make_job(config_dir=str(tmp_path))
    job._local_config().save_dm_snapshot({"config": {"llm_default_models": "modele-dm"}})
    _models(job, network, [])
    assert job.get_config("llm_default_models", "defaut-appelant") == "modele-dm"


def test_default_model_falls_back_to_the_package_config(tmp_path, network):
    job = make_job(config_dir=str(tmp_path))
    job._local_cfg = local_config.LocalConfig(
        str(tmp_path), [_package(tmp_path, "llama3.2:latest")])
    _models(job, network, ["aaa-other:latest", "llama3.2:latest"])
    assert job.get_config("llm_default_models", "") == "llama3.2:latest"


def test_where_the_user_sets_the_service_their_model_wins_over_dm_and_package(tmp_path, network):
    job = make_job(config_dir=str(tmp_path))
    job._local_cfg = local_config.LocalConfig(
        str(tmp_path), [_package(tmp_path, "llama3.2:latest")])
    job._local_config().save_dm_snapshot({"config": {"llm_default_models": "modele-dm"}})
    job.set_config("llm_default_models", "choix-utilisateur")
    _models(job, network, ["llama3.2:latest", "modele-dm", "choix-utilisateur"])
    assert job.get_config("llm_default_models", "") == "choix-utilisateur"


def _hydrate_new_instance(tmp_path, snapshot):
    local_config.LocalConfig(str(tmp_path), []).save_dm_snapshot(snapshot)
    job = make_job(config_dir=str(tmp_path))
    job.config_cache = None
    job._hydrate_config_cache()
    return job.config_cache


def test_snapshot_with_token_hydrates_in_a_new_process_without_the_token(tmp_path):
    credentials.forget_all()
    cache = _hydrate_new_instance(tmp_path, {"config": {"llmToken": "tok-123456"}})
    assert cache == {"config": {"llmToken": ""}}


def test_snapshot_with_token_hydrates_when_memory_holds_the_token(tmp_path):
    credentials.remember(credentials.DM_LLM_TOKEN, "tok-123456")
    cache = _hydrate_new_instance(tmp_path, {"config": {"llmToken": "tok-123456"}})
    assert cache == {"config": {"llmToken": ""}}


def test_snapshot_without_token_hydrates_with_empty_memory(tmp_path):
    credentials.forget_all()
    cache = _hydrate_new_instance(tmp_path, {"config": {"doc_url": "d"}})
    assert cache == {"config": {"doc_url": "d"}}


NORMAL = {"enabled": True, "bootstrap_urls": ["https://dm.example"]}
DEVELOPER = {**NORMAL, "developer": True}
WITH_FIELDS = pytest.mark.parametrize(
    "profile", [DEVELOPER, {"enabled": False}], ids=["developer", "without-dm"])
SERVICE = {"llm_base_urls": "https://ia.exemple.fr/v1", "llm_api_tokens": "CLE-DU-POSTE",
           "llm_default_models": "modele-du-poste"}
OTHERS = {"plugin_uuid": "poste-1", "enrolled": True, "relay_client_id": "relais",
          "relay_client_key": "cle-relais", "refresh_token": "session",
          "proxy_url": "http://proxy.exemple.fr", "proxy_password": "mot-de-passe",
          "assistant_window_rect": "1,2,3,4", "llm_tool_mode": "json"}


@pytest.fixture
def installed(tmp_path, package):
    """`installed(profil, clé=valeur…)` : LibreOffice démarre avec l'extension construite
    sur ce profil, qui enregistre ces réglages."""
    def start(profile, **settings):
        runtime.reset_for_tests()
        credentials.forget_all()
        package(**profile)
        job = make_job(config_dir=str(tmp_path))
        for key, value in settings.items():
            job.set_config(key, value)
        return job

    return start


def _kept(tmp_path):
    """Ce que le poste garde du service d'IA : fichier de réglages, coffre et mémoire."""
    kept = {key: value for key, value in read_user_config(str(tmp_path)).items() if key in SERVICE}
    scope = local_config.LocalConfig(
        str(tmp_path), local_config.package_config_candidates("")).transport_scope()
    key = (credentials.recall("llm_api_tokens")
           or credentials.get_secret("llm_api_tokens", scope))
    return {**kept, "llm_api_tokens": key} if key else kept


@pytest.mark.parametrize("profile, others", [
    (NORMAL, OTHERS), ({**NORMAL, "enabled": "true"}, OTHERS),
    (NORMAL, {**OTHERS, "developer": True})],
    ids=["normal", "enabled-as-text", "developer-mark-in-the-settings"])
def test_a_normal_version_erases_at_start_only_the_ai_service_of_the_user(
        tmp_path, installed, profile, others):
    """Seul l'OXT dit qu'une version est de développement, jamais les réglages."""
    installed(DEVELOPER, **SERVICE, **others)

    job = installed(profile)

    assert _kept(tmp_path) == {}
    assert {key: job.get_config(key, None) for key in others} == others


class _RefusingStore(credentials.MemoryStore):
    def set(self, name, value):
        return False


def test_a_key_the_vault_refused_is_erased_from_memory_too(tmp_path, installed):
    credentials.use_store(_RefusingStore())
    local_config.write_json_atomic(
        os.path.join(local_config.data_dir(str(tmp_path)), local_config.SETTINGS_FILE), SERVICE)
    installed(NORMAL)
    assert _kept(tmp_path) == {}


def test_what_an_older_version_brings_back_is_erased_at_the_next_start(tmp_path, installed):
    """Après un retour arrière, config.json porte de nouveau les réglages du poste."""
    installed(NORMAL)
    (tmp_path / "config.json").write_text(
        json.dumps({**SERVICE, "proxy_url": "http://proxy.exemple.fr"}), encoding="utf-8")

    installed(NORMAL)

    assert _kept(tmp_path) == {}
    assert read_user_config(str(tmp_path))["proxy_url"] == "http://proxy.exemple.fr"


def test_the_log_names_what_was_erased_without_its_value(tmp_path, installed, caplog):
    installed(DEVELOPER, **SERVICE)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        installed(NORMAL)
        said = [line for line in caplog.messages if "effacé" in line]
        installed(NORMAL)
    assert len(said) == 1 and all(key in said[0] for key in SERVICE)
    assert not any(value in caplog.text for value in SERVICE.values())
    assert [line for line in caplog.messages if "effacé" in line] == said


def test_an_erasure_the_settings_file_refuses_is_done_and_logged_by_the_next_action(
        tmp_path, installed, monkeypatch, caplog):
    installed(DEVELOPER, **SERVICE)
    refuse_settings_writes(monkeypatch, refusals=1)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        installed(NORMAL)
        assert not [line for line in caplog.messages if "effacé" in line]
        make_job(config_dir=str(tmp_path))
    [said] = [line for line in caplog.messages if "effacé" in line]
    assert all(key in said for key in SERVICE)
    assert _kept(tmp_path) == {}


class _KeepingStore(credentials.MemoryStore):
    """Un coffre qui refuse d'effacer, sans le dire, tant que `refusing` est vrai."""
    refusing = True

    def delete(self, name):
        if not self.refusing:
            super().delete(name)


def test_a_key_the_vault_keeps_is_said_so_and_erased_by_a_later_start(
        tmp_path, installed, caplog):
    vault = _KeepingStore()
    credentials.use_store(vault)
    installed(DEVELOPER, **SERVICE)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        installed(NORMAL)
    [refused] = [line for line in caplog.messages if "llm_api_tokens" in line]
    [erased] = [line for line in caplog.messages if "llm_base_urls" in line]
    assert "coffre" in refused and refused != erased
    assert SERVICE["llm_api_tokens"] not in caplog.text
    vault.refusing = False
    installed(NORMAL)
    assert _kept(tmp_path) == {}


@WITH_FIELDS
def test_the_versions_with_fields_keep_the_ai_service_of_the_user(tmp_path, installed, profile):
    installed(profile, **SERVICE)
    installed(profile)
    assert _kept(tmp_path) == SERVICE


def _validated():
    return {"endpoint": SERVICE["llm_base_urls"], "api_key": SERVICE["llm_api_tokens"],
            "model": SERVICE["llm_default_models"]}


def test_validating_the_settings_window_of_a_normal_version_saves_none_of_them(
        tmp_path, installed):
    job = installed(NORMAL)
    apply_settings_result(job, _validated())
    job.set_config("proxy_url", "http://proxy.exemple.fr")
    assert _kept(tmp_path) == {}
    assert read_user_config(str(tmp_path))["proxy_url"] == "http://proxy.exemple.fr"


@WITH_FIELDS
def test_validating_the_settings_window_of_the_versions_with_fields_saves_them(
        tmp_path, installed, profile):
    job = installed(profile)
    apply_settings_result(job, _validated())
    assert _kept(tmp_path) == SERVICE

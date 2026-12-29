"""Précédence de la configuration : la valeur que prend une clé selon les couches
qu'on donne à `config_store` (réponse du DM en mémoire, instantané du DM,
réglages de l'utilisateur, défauts de l'OXT, coffre et mémoire)."""

import json
import os

import pytest

from src.mirai import config_store, credentials, local_config

PAST = 1_000
FUTURE = 4_102_444_800
DEFAULT_ADDRESS = "http://127.0.0.1:5000"
NORMAL = {"enabled": True, "bootstrap_urls": ["https://dm.oxt"]}


def _files(tmp_path, package=None, settings=None, snapshot=None):
    pkg = tmp_path / "pkg"
    pkg.mkdir(exist_ok=True)
    if package is not None:
        (pkg / "config.default.json").write_text(json.dumps(package), encoding="utf-8")
    user = tmp_path / "user"
    user.mkdir(exist_ok=True)
    files = local_config.LocalConfig(str(user), [str(pkg / "config.default.json")])
    if settings:
        files.update(settings)
    if snapshot is not None:
        files.save_dm_snapshot({"config": snapshot})
    return files


def _sources(files, answer=None, models=None, asked=None):
    def known_models(address):
        if asked is not None:
            asked.append(address)
        return list((models or {}).get(address, []))

    return config_store.Sources(
        dm_answer=lambda: {"config": answer} if answer is not None else None,
        snapshot_address=lambda: config_store.snapshot_address(files),
        local=lambda key, default: config_store.local(lambda: files, key, default, files.transport_scope),
        user_sets_service=lambda: config_store.user_sets_service(files),
        user_settings=files.settings,
        known_models=known_models,
        expired=lambda expires_at: expires_at == PAST,
    )


def _value(key, default, files, **layers):
    return config_store.value(key, default, _sources(files, **layers))


def test_the_answer_of_the_device_management_beats_the_users_setting(tmp_path):
    files = _files(tmp_path, settings={"systemPrompt": "utilisateur"})
    assert _value("systemPrompt", "", files, answer={"systemPrompt": "dm"}) == "dm"


def test_without_an_answer_the_snapshot_beats_the_users_setting(tmp_path):
    files = _files(tmp_path, package={"systemPrompt": "oxt"},
                   settings={"systemPrompt": "utilisateur"},
                   snapshot={"systemPrompt": "instantané"})
    assert _value("systemPrompt", "", files) == "instantané"
    assert config_store.from_files(files, "systemPrompt") == "instantané"


def test_without_the_device_managements_value_the_users_setting_beats_the_package(tmp_path):
    files = _files(tmp_path, package={"systemPrompt": "oxt"},
                   settings={"systemPrompt": "utilisateur"},
                   snapshot={"doc_url": "https://doc.dm"})
    assert config_store.from_files(files, "systemPrompt") == "utilisateur"


@pytest.mark.parametrize("blank", [None, ""])
def test_a_blank_setting_of_the_user_does_not_hide_the_snapshot(tmp_path, blank):
    files = _files(tmp_path, settings={"systemPrompt": blank},
                   snapshot={"systemPrompt": "instantané"})
    assert config_store.from_files(files, "systemPrompt") == "instantané"


@pytest.mark.parametrize("blank", [None, ""])
def test_a_blank_setting_of_the_user_still_hides_the_package(tmp_path, blank):
    files = _files(tmp_path, package={"systemPrompt": "oxt"}, settings={"systemPrompt": blank})
    assert config_store.from_files(files, "systemPrompt", "défaut") == blank


def test_without_an_answer_the_snapshot_beats_the_package(tmp_path):
    files = _files(tmp_path, package={"systemPrompt": "oxt"},
                   snapshot={"systemPrompt": "instantané"})
    assert _value("systemPrompt", "", files) == "instantané"


def test_with_no_layer_holding_the_key_the_callers_default_applies(tmp_path):
    files = _files(tmp_path, package={"autre": "oxt"})
    assert _value("systemPrompt", "défaut", files) == "défaut"


def test_an_empty_value_of_the_answer_is_still_the_device_managements(tmp_path):
    files = _files(tmp_path, settings={"doc_url": "https://doc.utilisateur"})
    assert _value("doc_url", "défaut", files, answer={"doc_url": ""}) == ""


def test_a_secret_left_blank_in_the_answer_counts_as_absent(tmp_path):
    files = _files(tmp_path, settings={"embdToken": "cle-utilisateur"})
    assert _value("embdToken", "", files, answer={"embdToken": ""}) == "cle-utilisateur"


def test_a_transport_key_comes_from_the_package_never_from_the_users_settings(tmp_path):
    files = _files(tmp_path, package={"bootstrap_urls": ["https://dm.oxt"]},
                   settings={"bootstrap_urls": ["https://dm.ancien"],
                             "config_path": "/perime"})
    assert config_store.from_files(files, "bootstrap_urls") == ["https://dm.oxt"]
    assert config_store.from_files(files, "config_path", "/defaut") == "/defaut"


def test_without_a_package_the_transport_comes_from_the_users_settings(tmp_path):
    files = _files(tmp_path, settings={"bootstrap_url": "https://dm.dev"})
    assert config_store.from_files(files, "bootstrap_url") == "https://dm.dev"


@pytest.mark.parametrize("key, user_value, served", [
    ("proxy_url", "http://proxy.poste:3128", "http://proxy.dm:3128"),
    ("ca_bundle_path", "/ca/du/poste.pem", "/ca/du/dm.pem"),
    ("config_path", "/config/config.json", "/chemin/du/dm.json"),
    ("enabled", True, False),
])
def test_the_answer_never_serves_a_setting_of_the_workstation_or_the_transport(
        tmp_path, key, user_value, served):
    files = _files(tmp_path, settings={key: user_value})
    assert _value(key, None, files, answer={key: served}) == user_value


def test_a_setting_of_the_workstation_never_comes_from_the_snapshot(tmp_path):
    files = _files(tmp_path, package={"proxy_url": "http://proxy.oxt"},
                   snapshot={"proxy_url": "http://proxy.dm"})
    assert config_store.from_files(files, "proxy_url") == "http://proxy.oxt"


def test_a_blank_value_of_the_snapshot_is_skipped(tmp_path):
    files = _files(tmp_path, package={"doc_url": "https://doc.oxt"},
                   snapshot={"doc_url": ""})
    assert config_store.from_files(files, "doc_url") == "https://doc.oxt"


def test_a_secret_of_the_device_management_is_never_read_from_the_snapshot(tmp_path):
    """Même un instantané écrit sans que ses secrets aient été vidés (fichier
    modifié à la main, ancienne version) ne sert pas un secret du DM."""
    files = _files(tmp_path)
    local_config.write_json_atomic(
        os.path.join(files.dir, local_config.SNAPSHOT_FILE),
        {"ts": 0, "config_data": {"config": {"embdToken": "sk-instantane"}}})
    assert config_store.from_files(files, "embdToken", "") == ""
    assert _value("embdToken", "", files) == ""


def test_a_stored_secret_comes_from_the_vault_of_the_environment(tmp_path):
    files = _files(tmp_path, settings={"relay_client_key": "sur-disque"})
    credentials.set_secret("relay_client_key", "du-coffre", files.transport_scope())
    assert config_store.local(lambda: files, "relay_client_key", "", files.transport_scope) == "du-coffre"


def test_a_secret_the_vault_refused_is_read_from_memory_first(tmp_path):
    files = _files(tmp_path)
    credentials.set_secret("relay_client_key", "ancienne", files.transport_scope())
    credentials.remember("relay_client_key", "refusee-par-le-coffre")
    assert config_store.local(lambda: files, "relay_client_key", "", files.transport_scope) == "refusee-par-le-coffre"


def test_a_session_token_comes_from_memory_only(tmp_path):
    files = _files(tmp_path, settings={"access_token": "sur-disque"})
    assert config_store.local(lambda: files, "access_token", "aucun", files.transport_scope) == "aucun"
    credentials.remember("access_token", "en-memoire")
    assert config_store.local(lambda: files, "access_token", "aucun", files.transport_scope) == "en-memoire"


def test_the_address_of_the_ai_service_counts_from_six_characters(tmp_path):
    files = _files(tmp_path, settings={"llm_base_urls": "https://ia.utilisateur"})
    assert _value("llm_base_urls", "", files,
                  answer={"llm_base_urls": "x" * 6}) == "x" * 6
    assert _value("llm_base_urls", "", files,
                  answer={"llm_base_urls": "x" * 5}) == "https://ia.utilisateur"


@pytest.mark.parametrize("served, read", [("x" * 6, "x" * 6), ("x" * 5 + " ", "x" * 5 + " "),
                                          ("x" * 5, "https://ia.utilisateur")])
def test_the_address_of_the_snapshot_counts_from_six_characters_as_in_the_answer(
        tmp_path, served, read):
    files = _files(tmp_path, settings={"llm_base_urls": "https://ia.utilisateur"},
                   snapshot={"llm_base_urls": served})
    assert config_store.from_files(files, "llm_base_urls") == read
    assert _value("llm_base_urls", "", files) == read
    assert _value("llm_base_urls", "", files, answer={"llm_base_urls": served}) == read


def test_the_token_of_the_answer_is_sent_until_it_expires(tmp_path):
    files = _files(tmp_path)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-en-memoire")
    valid = {"llmToken": "x", "llm_api_tokens": "jeton-de-la-reponse",
             "llmTokenExpiresAt": FUTURE}
    expired = dict(valid, llmTokenExpiresAt=PAST)
    assert _value("llm_api_tokens", "", files, answer=valid) == "jeton-de-la-reponse"
    assert _value("llm_api_tokens", "", files, answer=expired) == "jeton-en-memoire"


def test_a_token_of_the_answer_counts_from_six_characters(tmp_path):
    files = _files(tmp_path)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-en-memoire")
    served = {"llmToken": "x", "llmTokenExpiresAt": FUTURE}
    assert _value("llm_api_tokens", "", files,
                  answer=dict(served, llm_api_tokens="t" * 6)) == "t" * 6
    assert _value("llm_api_tokens", "", files,
                  answer=dict(served, llm_api_tokens="t" * 5)) == "jeton-en-memoire"


@pytest.mark.parametrize("layers", [
    {"answer": {"llm_base_urls": "https://ia-du-dm.example/v1"}},
    {"snapshot": {"llm_base_urls": "https://ia-du-dm.example/v1"}},
], ids=["answer", "snapshot"])
def test_the_users_key_is_not_given_for_an_address_of_the_device_management(tmp_path, layers):
    """Même quand l'utilisateur a enregistré une adresse, ou la même que le DM."""
    for saved in ("https://ia-du-poste.example/v1", "https://ia-du-dm.example/v1"):
        files = _files(tmp_path, settings={"llm_base_urls": saved},
                       snapshot=layers.get("snapshot"))
        credentials.set_secret("llm_api_tokens", "cle-utilisateur", files.transport_scope())
        assert _value("llm_api_tokens", "aucune", files, answer=layers.get("answer")) == "aucune"


@pytest.mark.parametrize("served", [{}, {"llm_base_urls": ""}, {"llm_base_urls": "ia.fr"}],
                         ids=["none", "empty", "under-six-characters"])
def test_the_users_key_is_given_when_the_device_management_announces_no_address(
        tmp_path, served):
    files = _files(tmp_path, package={"llm_base_urls": "https://ia-de-l-oxt.example/v1"},
                   snapshot=served)
    credentials.set_secret("llm_api_tokens", "cle-utilisateur", files.transport_scope())
    assert _value("llm_api_tokens", "aucune", files, answer=served) == "cle-utilisateur"
    assert _value("llm_api_tokens", "aucune", files) == "cle-utilisateur"


def test_a_remembered_token_goes_out_even_when_the_snapshot_keeps_the_users_key_back(
        tmp_path):
    files = _files(tmp_path, snapshot={"llm_base_urls": "https://ia-du-dm.example/v1"})
    credentials.set_secret("llm_api_tokens", "cle-utilisateur", files.transport_scope())
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-en-memoire")
    assert _value("llm_api_tokens", "aucune", files) == "jeton-en-memoire"


@pytest.mark.parametrize("name", ["modele-du-dm", "o3"])
@pytest.mark.parametrize("layer", ["answer", "snapshot"])
def test_a_normal_version_always_uses_the_model_of_the_device_management(tmp_path, layer, name):
    """Même si un autre est enregistré, et que le service d'IA ne liste que celui-là."""
    served = {"llm_default_models": name}
    files = _files(tmp_path, package=NORMAL, settings={"llm_default_models": "modele-utilisateur"},
                   snapshot=served if layer == "snapshot" else None)
    assert _value("llm_default_models", "", files, answer=served if layer == "answer" else None,
                  models={DEFAULT_ADDRESS: ["modele-utilisateur"]}) == name


@pytest.mark.parametrize("served", [None, "", "  "])
def test_without_a_model_of_the_device_management_a_normal_version_uses_the_first_listed(
        tmp_path, served):
    answer = {} if served is None else {"llm_default_models": served}
    files = _files(tmp_path, package=NORMAL, settings={"llm_default_models": "modele-utilisateur"},
                   snapshot=answer)
    assert _value("llm_default_models", "", files, answer=answer,
                  models={DEFAULT_ADDRESS: ["premier", "modele-utilisateur"]}) == "premier"
    assert _value("llm_default_models", "aucun", files, answer=answer) == "aucun"


def test_the_files_of_a_normal_version_give_the_model_of_the_device_management(tmp_path):
    """Ce que lit =PROMPT()."""
    files = _files(tmp_path, package=NORMAL, settings={"llm_default_models": "modele-utilisateur"},
                   snapshot={"llm_default_models": "o3"})
    assert config_store.merged(files)["llm_default_models"] == "o3"
    files.save_dm_snapshot({"config": {}})
    assert not config_store.merged(files).get("llm_default_models")


@pytest.mark.parametrize("package", [{**NORMAL, "developer": True}, {"enabled": False}],
                         ids=["developer", "without-dm"])
def test_the_versions_with_fields_keep_the_users_model(tmp_path, package):
    files = _files(tmp_path, package=package, settings={"llm_default_models": "modele-utilisateur"},
                   snapshot={"llm_default_models": "modele-du-dm"})
    models = {DEFAULT_ADDRESS: ["modele-du-dm", "modele-utilisateur"]}
    assert _value("llm_default_models", "", files, models=models) == "modele-utilisateur"
    assert config_store.merged(files)["llm_default_models"] == "modele-utilisateur"


def test_the_users_model_is_kept_when_the_ai_service_lists_it(tmp_path):
    files = _files(tmp_path, settings={"llm_default_models": "modele-utilisateur"})
    models = {DEFAULT_ADDRESS: ["modele-du-dm", "modele-utilisateur"]}
    assert _value("llm_default_models", "", files, answer={"llm_default_models": "modele-du-dm"},
                  models=models) == "modele-utilisateur"


def test_a_model_the_ai_service_does_not_list_gives_way(tmp_path):
    files = _files(tmp_path, settings={"llm_default_models": "modele-disparu"})
    answer = {"llm_default_models": "modele-du-dm"}
    assert _value("llm_default_models", "", files, answer=answer,
                  models={DEFAULT_ADDRESS: ["autre", "modele-du-dm"]}) == "modele-du-dm"
    assert _value("llm_default_models", "", files, answer=answer,
                  models={DEFAULT_ADDRESS: ["premier", "second"]}) == "premier"


def test_before_any_list_the_users_model_is_kept(tmp_path):
    files = _files(tmp_path, settings={"llm_default_models": "modele-utilisateur"})
    assert _value("llm_default_models", "", files,
                  answer={"llm_default_models": "modele-du-dm"}) == "modele-utilisateur"


@pytest.mark.parametrize("served, read", [("o3", "o3"), (" o3 ", "o3"), (" ", "modele-de-l-oxt"),
                                          ("", "modele-de-l-oxt")])
def test_a_model_name_counts_whatever_its_length_unless_it_is_blank(tmp_path, served, read):
    files = _files(tmp_path, package={"llm_default_models": "modele-de-l-oxt"},
                   snapshot={"llm_default_models": served})
    assert _value("llm_default_models", "", files) == read
    assert _value("llm_default_models", "", files, answer={"llm_default_models": served}) == read


def test_the_users_model_comes_before_the_snapshots(tmp_path):
    files = _files(tmp_path, settings={"llm_default_models": "modele-utilisateur"},
                   snapshot={"llm_default_models": "modele-du-dm"})
    assert config_store.from_files(files, "llm_default_models") == "modele-utilisateur"
    assert _value("llm_default_models", "", files) == "modele-utilisateur"


@pytest.mark.parametrize("blank", [None, ""])
def test_a_blank_model_of_the_user_gives_way_to_the_snapshots_but_not_to_the_package(
        tmp_path, blank):
    files = _files(tmp_path, package={"llm_default_models": "modele-de-l-oxt"},
                   settings={"llm_default_models": blank},
                   snapshot={"llm_default_models": "modele-du-dm"})
    assert config_store.from_files(files, "llm_default_models") == "modele-du-dm"
    files.save_dm_snapshot({"config": {}})
    assert config_store.from_files(files, "llm_default_models", "défaut") == blank


def test_the_users_model_is_read_in_the_users_settings_only(tmp_path):
    """Un modèle livré par l'OXT n'est pas celui de l'utilisateur : celui du DM passe
    avant lui."""
    files = _files(tmp_path, package={"llm_default_models": "modele-de-l-oxt"})
    models = {DEFAULT_ADDRESS: ["modele-de-l-oxt", "modele-du-dm"]}
    assert _value("llm_default_models", "", files, answer={"llm_default_models": "modele-du-dm"},
                  models=models) == "modele-du-dm"


def test_the_list_of_models_consulted_is_the_one_of_the_address_in_use(tmp_path):
    files = _files(tmp_path)
    asked = []
    _value("llm_default_models", "", files, answer={"llm_base_urls": "https://ia.dm"},
           asked=asked)
    assert asked == ["https://ia.dm"]


def test_the_telemetry_key_comes_from_memory_when_the_answer_has_none(tmp_path):
    files = _files(tmp_path)
    credentials.remember(credentials.DM_TELEMETRY_KEY, "cle-de-telemetrie")
    assert _value("telemetryKey", "", files, answer={"telemetryKey": ""}) == "cle-de-telemetrie"
    assert _value("telemetryKey", "", files, answer={}) == "cle-de-telemetrie"


def test_the_telemetry_key_of_the_answer_comes_before_the_one_in_memory(tmp_path):
    files = _files(tmp_path)
    credentials.remember(credentials.DM_TELEMETRY_KEY, "cle-en-memoire")
    assert _value("telemetryKey", "", files,
                  answer={"telemetryKey": "cle-de-la-reponse"}) == "cle-de-la-reponse"


def test_a_telemetry_default_applies_only_when_the_caller_gives_none(tmp_path):
    files = _files(tmp_path)
    assert _value("telemetryEnabled", None, files) is True
    assert _value("telemetryEnabled", False, files) is False

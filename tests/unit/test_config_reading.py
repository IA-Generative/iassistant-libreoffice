"""Lecture d'un réglage par la coquille : la source qui l'emporte et les caches
qu'elle tient. Une lecture ne demande rien au réseau ; la demande à l'IA va
chercher la configuration dont elle a besoin."""

import json
import logging
import os
import threading
import time
import urllib.error
import webbrowser

import pytest

from src.mirai import credentials, entrypoint
from src.mirai.core.shell_facade import MainJobShell
from src.mirai.shell.model_list import ModelLists
from tests.stubs.fake_network import HeldAnswer
from tests.stubs.helpers import spans_sent
from tests.stubs.uno_stubs import age_dm_snapshot, make_job, read_user_config, seed_user_config

DM = "https://dm.example"
CONFIG = "/config/config.json"
TOKEN = "jeton-du-dm"
LOCAL_LLM = "https://ia-du-poste.example/v1"
DM_LLM = "https://ia-du-dm.example/v1"
NEW_DM_LLM = "https://nouvelle-ia-du-dm.example/v1"
COLLECTOR = "https://collecteur.example/v1/traces"
ENROLLED = {"enrolled": True, "relay_client_id": "poste-1", "relay_client_key": "cle-1",
            "relay_dm_base": DM, "relay_key_expires_at": 4102444800}


@pytest.fixture(autouse=True)
def browser(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    return opened


def _job(tmp_path, background_refresh=False, **settings):
    """Un poste rattaché au Device Management, sans télémétrie."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False,
                                     "doc_url": "https://doc.example", **settings})
    return make_job(config_dir=str(tmp_path), background_refresh=background_refresh)


def _warm(tmp_path, network, served=None, **settings):
    """Un poste qui vient de recevoir `served` du Device Management."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, **(served or {})}})
    job = _job(tmp_path, **settings)
    MainJobShell(job).recover_llm_auth()
    return job


def _new_instance(tmp_path):
    """L'instance que LibreOffice crée pour l'action suivante : rien en cache,
    l'instantané du Device Management sur disque."""
    return make_job(config_dir=str(tmp_path))


def _next_action(tmp_path):
    """La même, une fois l'action déclenchée."""
    job = _new_instance(tmp_path)
    job.trigger("Documentation")
    return job


def _all_text(root):
    chunks = []
    for folder, _dirs, files in os.walk(root):
        for name in files:
            with open(os.path.join(folder, name), encoding="utf-8", errors="ignore") as handle:
                chunks.append(handle.read())
    return "\n".join(chunks)


def test_no_secret_of_the_device_management_reaches_the_disk(tmp_path, network):
    _warm(tmp_path, network, {"llmToken": "SECRET-1", "embdToken": "SECRET-2",
                              "telemetryKey": "SECRET-3"})
    assert "SECRET" not in _all_text(tmp_path)


def test_the_next_action_still_presents_the_token_of_the_device_management(tmp_path, network):
    """Le jeton vidé de l'instantané rechargé ne masque pas celui que garde la
    mémoire du processus."""
    _warm(tmp_path, network, {"llm_api_tokens": TOKEN})
    assert _next_action(tmp_path).get_config("llm_api_tokens", "") == TOKEN


def test_the_next_action_still_has_the_telemetry_key(tmp_path, network):
    """Vidée sur disque, la clé reste dans la mémoire du processus."""
    _warm(tmp_path, network, {"telemetryKey": "cle-de-telemetrie"})
    assert _next_action(tmp_path).get_config("telemetryKey", None) == "cle-de-telemetrie"


def test_a_secret_blanked_on_disk_counts_as_absent_for_the_next_action(tmp_path, network):
    """L'instantané rechargé porte la clé vidée : la lecture passe aux couches
    locales comme si le Device Management ne l'avait pas envoyée."""
    job = _warm(tmp_path, network, {"embdToken": "cle-du-dm"})
    assert job.get_config("embdToken", "defaut") == "cle-du-dm"
    assert _next_action(tmp_path).get_config("embdToken", "defaut") == "defaut"


def test_once_the_device_management_has_answered_its_value_beats_the_users(tmp_path, network):
    job = _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    assert job.get_config("api_type", None) == "completions"


def test_without_a_cache_the_snapshot_beats_the_users_value(tmp_path, network):
    _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    assert _new_instance(tmp_path).get_config("api_type", None) == "completions"


@pytest.mark.usefixtures("developer_version")
def test_the_address_the_user_saved_gives_way_to_the_one_the_device_management_serves(
        tmp_path, network):
    """Paramètres a enregistré l'adresse que servait le Device Management ; il en
    sert une autre depuis."""
    _warm(tmp_path, network, {"llm_base_urls": NEW_DM_LLM}, llm_base_urls=DM_LLM)
    assert _new_instance(tmp_path).get_config("llm_base_urls", "") == NEW_DM_LLM
    assert _next_action(tmp_path).get_config("llm_base_urls", "") == NEW_DM_LLM


def test_without_a_cache_the_snapshot_beats_the_packaged_default(tmp_path, network, package):
    package(api_type="du-paquet")
    _warm(tmp_path, network, {"api_type": "completions"})
    assert _new_instance(tmp_path).get_config("api_type", None) == "completions"


def test_with_neither_cache_nor_snapshot_the_packaged_default_applies(tmp_path, package):
    package(api_type="du-paquet")
    assert _job(tmp_path).get_config("api_type", None) == "du-paquet"


@pytest.mark.parametrize("user_value", [None, ""])
def test_a_blank_user_setting_hides_the_packaged_default_but_not_the_snapshot(
        tmp_path, network, package, user_value):
    """Par sa seule présence, le réglage de l'utilisateur passe avant le défaut de
    l'OXT ; la valeur du Device Management passe avant lui."""
    package(api_type="du-paquet", systemPrompt="du-paquet")
    _warm(tmp_path, network, {"api_type": "completions"},
          api_type=user_value, systemPrompt=user_value)
    job = _new_instance(tmp_path)
    assert job.get_config("api_type", "defaut") == "completions"
    assert job.get_config("systemPrompt", "defaut") == user_value


def test_an_empty_value_from_the_device_management_lasts_as_long_as_the_cache(
        tmp_path, network, package):
    """Rendu tel quel par le cache, il est ignoré dans l'instantané."""
    package(api_type="du-paquet")
    job = _warm(tmp_path, network, {"api_type": ""})
    assert job.get_config("api_type", None) == ""
    assert _new_instance(tmp_path).get_config("api_type", None) == "du-paquet"


@pytest.mark.parametrize("key, user_value, served", [
    ("proxy_url", "http://proxy-du-poste.example:3128", "http://proxy-du-dm.example:3128"),
    ("config_path", "/config/config.json", "/chemin/du/dm.json"),
])
def test_the_settings_the_device_management_never_drives_never_come_from_it(
        tmp_path, network, key, user_value, served):
    """Réglages du poste et transport ne viennent ni de la réponse du Device
    Management ni de son instantané."""
    job = _warm(tmp_path, network, {key: served}, **{key: user_value})
    assert job.get_config(key, None) == user_value
    assert _new_instance(tmp_path).get_config(key, None) == user_value
    assert _next_action(tmp_path).get_config(key, None) == user_value


@pytest.mark.parametrize("served, read", [("ia.exa", "ia.exa"), ("ia.ex", LOCAL_LLM)])
@pytest.mark.usefixtures("developer_version")
def test_an_llm_address_from_the_device_management_counts_from_six_characters(
        tmp_path, network, served, read):
    job = _warm(tmp_path, network, {"llm_base_urls": served}, llm_base_urls=LOCAL_LLM)
    assert job.get_config("llm_base_urls", "") == read


def test_a_short_llm_address_does_not_come_back_through_the_snapshot(tmp_path, network):
    job = _warm(tmp_path, network, {"llm_base_urls": "ia.ex"})
    assert job.get_config("llm_base_urls", "defaut") == "defaut"
    assert _new_instance(tmp_path).get_config("llm_base_urls", "defaut") == "defaut"


@pytest.mark.parametrize("default, read", [(None, "Basic"), ("", ""), ("Bearer", "Bearer")])
def test_a_telemetry_default_applies_only_when_the_caller_gives_none(tmp_path, default, read):
    assert _job(tmp_path).get_config("telemetryAuthorizationType", default) == read


def test_the_files_of_the_extension_live_in_the_user_profile(tmp_path):
    shell = MainJobShell(make_job(config_dir=str(tmp_path)))
    assert shell.data_dir() == os.path.join(str(tmp_path), "mirai")


MODELS = "/v1/models"


def _listing(network, models):
    """Réponse de /models : une liste de noms, ou un statut d'échec."""
    if isinstance(models, int):
        network.on("GET", MODELS, status=models)
    else:
        network.on("GET", MODELS, {"data": [{"id": name} for name in models]})


def _refreshed(job, network):
    """La liste redemandée comme à l'ouverture de la palette, réponse reçue."""
    MainJobShell(job).refresh_models()
    network.settle()
    return job


def _workstation(tmp_path, network, local=None, served=None):
    """Un poste en version développeur dont le modèle choisi est `local`, celui du
    Device Management `served`."""
    settings = {"llm_base_urls": LOCAL_LLM}
    if local:
        settings["llm_default_models"] = local
    return _warm(tmp_path, network, {"llm_default_models": served} if served else {}, **settings)


def _choosing(tmp_path, network, models, local=None, served=None):
    """Le même, face à la liste `models` que le service d'IA a donnée à
    l'ouverture de la palette."""
    _listing(network, models)
    return _refreshed(_workstation(tmp_path, network, local, served), network)


@pytest.mark.parametrize("models, local, served, chosen", [
    (["modele-dm", "modele-local"], "modele-local", "modele-dm", "modele-local"),
    ([], "modele-local", "modele-dm", "modele-local"),
    (500, "modele-local", "modele-dm", "modele-local"),
    (["modele-premier", "modele-dm"], "modele-local", "modele-dm", "modele-dm"),
    (["modele-premier", "modele-dm"], None, "modele-dm", "modele-dm"),
    ([], None, "modele-dm", "modele-dm"),
    (["modele-premier", "modele-second"], "modele-local", "modele-dm", "modele-premier"),
    ([], None, None, "modele-par-defaut"),
])
@pytest.mark.usefixtures("developer_version")
def test_the_model_chosen_follows_the_list_of_the_ai_service(
        tmp_path, network, models, local, served, chosen):
    """Le modèle local s'il est proposé ou si la liste est vide ; sinon celui du
    Device Management au même test ; sinon le premier de la liste ; sinon
    local, Device Management ou défaut."""
    job = _choosing(tmp_path, network, models, local, served)
    assert job.get_config("llm_default_models", "modele-par-defaut") == chosen


@pytest.mark.parametrize("models, local, served, said", [
    (["modele-dm", "modele-local"], "modele-local", "modele-dm",
     ["Model selection (local): modele-local"]),
    (["modele-premier", "modele-dm"], "modele-local", "modele-dm",
     ["Model not found in list (local): modele-local", "Model selection (dm): modele-dm"]),
    (["modele-premier", "modele-second"], "modele-local", "modele-dm",
     ["Model not found in list (local): modele-local", "Model not found in list (dm): modele-dm",
      "Model selection (fallback first): modele-premier"]),
    ([], None, None, ["Model selection (fallback): modele-par-defaut"]),
])
@pytest.mark.usefixtures("developer_version")
def test_the_log_says_which_model_was_chosen_and_why(
        tmp_path, network, caplog, models, local, served, said):
    job = _choosing(tmp_path, network, models, local, served)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        job.get_config("llm_default_models", "modele-par-defaut")
    assert [line for line in caplog.messages if line.startswith("Model ")] == said


@pytest.mark.parametrize("models, local, served, chosen", [
    ([], None, "m-dm", "m-dm"),
    (["modele-premier", "m-dm"], "modele-local", "m-dm", "m-dm"),
])
@pytest.mark.usefixtures("developer_version")
def test_a_short_model_name_from_the_device_management_counts(
        tmp_path, network, models, local, served, chosen):
    job = _choosing(tmp_path, network, models, local, served)
    assert job.get_config("llm_default_models", "modele-par-defaut") == chosen


def _requested_model(job):
    """Le modèle que porte la demande de l'assistant."""
    request = MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])
    return json.loads(request.data).get("model")


@pytest.mark.parametrize("models", [["modele-premier", "modele-local"], [], 500],
                         ids=["autre-liste", "liste-vide", "liste-en-echec"])
@pytest.mark.parametrize("served", ["modele-dm", "m-dm"], ids=["long", "court"])
def test_a_normal_version_asks_for_the_model_of_the_device_management(
        tmp_path, network, models, served):
    """Quels que soient le modèle enregistré sur le poste, la liste du service d'IA et
    la longueur du nom ; de la réponse du Device Management comme de son instantané."""
    _listing(network, models)
    job = _refreshed(_warm(tmp_path, network, {"llm_base_urls": DM_LLM,
                                               "llm_default_models": served},
                           llm_default_models="modele-local"), network)
    assert _requested_model(job) == served
    assert _requested_model(_new_instance(tmp_path)) == served


def test_without_a_model_of_the_device_management_a_normal_version_asks_for_the_first_listed(
        tmp_path, network):
    _listing(network, ["modele-premier", "modele-local"])
    job = _refreshed(_warm(tmp_path, network, {"llm_base_urls": DM_LLM},
                           llm_default_models="modele-local"), network)
    assert _requested_model(job) == "modele-premier"


def test_without_a_model_of_the_device_management_nor_a_list_the_request_names_none(
        tmp_path, network):
    """Le proxy du Device Management y met le sien."""
    job = _warm(tmp_path, network, {"llm_base_urls": DM_LLM}, llm_default_models="modele-local")
    assert _requested_model(job) is None


@pytest.mark.usefixtures("developer_version")
def test_a_model_replaced_by_the_first_of_the_list_is_not_saved(tmp_path, network):
    job = _choosing(tmp_path, network, ["modele-premier"], local="modele-local")
    assert job.get_config("llm_default_models", "") == "modele-premier"
    assert read_user_config(str(tmp_path))["llm_default_models"] == "modele-local"


@pytest.mark.parametrize("local, served, chosen", [
    ("modele-local", "modele-dm", "modele-local"),
    (None, "modele-dm", "modele-dm"),
    (None, None, "modele-par-defaut"),
])
@pytest.mark.usefixtures("developer_version")
def test_before_any_list_the_model_is_chosen_as_with_an_empty_list(
        tmp_path, network, local, served, chosen):
    job = _workstation(tmp_path, network, local, served)
    assert job.get_config("llm_default_models", "modele-par-defaut") == chosen


OTHER_LLM = "https://autre-ia.example/v1"
LIST_STATES = {
    "sans-liste": lambda job, network, clock: None,
    "perimee": lambda job, network, clock: (_refreshed(job, network), clock.sleep(301)),
    "autre-adresse": lambda job, network, clock: (
        _refreshed(job, network), job.set_config("llm_base_urls", OTHER_LLM)),
    "en-echec": lambda job, network, clock: _refreshed(job, network),
}


@pytest.mark.parametrize("state", LIST_STATES)
@pytest.mark.usefixtures("developer_version")
def test_reading_the_model_asks_the_ai_service_nothing(tmp_path, network, fast_clock, state):
    """Quel que soit l'état de la liste, la lecture ne l'attend pas."""
    _listing(network, 500 if state == "en-echec" else ["modele-premier"])
    job = _workstation(tmp_path, network, local="modele-local")
    LIST_STATES[state](job, network, fast_clock)
    asked = len(network.requests("GET", MODELS))
    job.get_config("llm_default_models", "")
    network.settle()
    assert len(network.requests("GET", MODELS)) == asked


LISTS = pytest.mark.parametrize("models", [["modele-local"], [], 500],
                                ids=["pleine", "vide", "en-echec"])


@LISTS
@pytest.mark.usefixtures("developer_version")
def test_the_list_is_asked_again_five_minutes_after_the_last_attempt(
        tmp_path, network, fast_clock, models):
    """Pleine, vide ou en échec : un service lent ou injoignable n'est pas
    redemandé à chaque ouverture de la palette."""
    job = _choosing(tmp_path, network, models, local="modele-local")
    fast_clock.sleep(299)
    _refreshed(job, network)
    assert len(network.requests("GET", MODELS)) == 1
    fast_clock.sleep(2)
    _refreshed(job, network)
    # 299 s après la deuxième tentative, 600 s après la première.
    fast_clock.sleep(299)
    _refreshed(job, network)
    assert len(network.requests("GET", MODELS)) == 2
    fast_clock.sleep(2)
    _refreshed(job, network)
    assert [sent.timeout for sent in network.requests("GET", MODELS)] == [10, 10, 10]


@pytest.mark.usefixtures("developer_version")
def test_another_token_does_not_ask_the_list_again(tmp_path, network, fast_clock):
    """Le Device Management délivre un jeton neuf à chaque /config : la liste
    est celle de l'adresse du service d'IA."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}})
    network.on("GET", CONFIG, {"config": {"llmToken": "autre-jeton-du-dm"}})
    _listing(network, ["modele-premier"])
    job = _job(tmp_path, llm_base_urls=LOCAL_LLM, llm_default_models="modele-local")
    shell = MainJobShell(job)
    shell.recover_llm_auth()
    _refreshed(job, network)
    # Une reprise attend 30 s après la précédente.
    fast_clock.sleep(31)
    shell.recover_llm_auth()
    _refreshed(job, network)
    asked = network.requests("GET", MODELS)
    assert [sent.header("Authorization") for sent in asked] == [f"Bearer {TOKEN}"]


@LISTS
@pytest.mark.usefixtures("developer_version")
def test_another_address_asks_its_own_list(tmp_path, network, models):
    job = _choosing(tmp_path, network, models, local="modele-local")
    job.set_config("llm_base_urls", OTHER_LLM)
    _refreshed(job, network)
    assert [sent.url for sent in network.sent if sent.url.endswith("/models")] == [
        LOCAL_LLM + "/models", OTHER_LLM + "/models"]


@pytest.mark.usefixtures("developer_version")
def test_each_address_keeps_its_own_list(tmp_path, network):
    job = _choosing(tmp_path, network, ["modele-premier"], local="modele-local")
    job.set_config("llm_base_urls", OTHER_LLM)
    assert job.get_config("llm_default_models", "") == "modele-local"
    job.set_config("llm_base_urls", LOCAL_LLM)
    assert job.get_config("llm_default_models", "") == "modele-premier"


@pytest.mark.usefixtures("developer_version")
def test_the_next_action_reads_the_list_without_asking_it_again(tmp_path, network):
    _choosing(tmp_path, network, ["modele-premier"], local="modele-local")
    assert _new_instance(tmp_path).get_config("llm_default_models", "") == "modele-premier"
    assert len(network.requests("GET", MODELS)) == 1


@pytest.mark.parametrize("failure", [
    {"status": 500},
    {"error": urllib.error.URLError("hors ligne")},
    {"error": TimeoutError("timed out")},
], ids=["http-500", "hors-ligne", "delai-depasse"])
@pytest.mark.usefixtures("developer_version")
def test_a_failed_attempt_keeps_the_last_list(tmp_path, network, fast_clock, failure):
    _listing(network, ["modele-premier"])
    network.on("GET", MODELS, **failure)
    job = _refreshed(_workstation(tmp_path, network, local="modele-local"), network)
    fast_clock.sleep(301)
    _refreshed(job, network)
    assert len(network.requests("GET", MODELS)) == 2
    assert job.get_config("llm_default_models", "") == "modele-premier"


@pytest.mark.usefixtures("developer_version")
def test_an_empty_answer_replaces_the_last_list(tmp_path, network, fast_clock):
    _listing(network, ["modele-premier"])
    _listing(network, [])
    job = _refreshed(_workstation(tmp_path, network, local="modele-local"), network)
    fast_clock.sleep(301)
    _refreshed(job, network)
    assert len(network.requests("GET", MODELS)) == 2
    assert job.get_config("llm_default_models", "") == "modele-local"


def _restarted_with_the_dm_token_on_its_way(tmp_path, network, config_answer, **settings):
    """LibreOffice relancé : le jeton du Device Management n'est plus en mémoire, et
    l'action vient de redemander la configuration (`config_answer`)."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM}})
    config_answer()
    network.on("GET", MODELS, {"data": [{"id": "modele-du-dm"}]})
    MainJobShell(_job(tmp_path, **settings)).recover_llm_auth()
    credentials.forget_all()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    return job


def test_after_a_restart_the_list_of_models_is_asked_with_the_token_of_the_device_management(
        tmp_path, network):
    """La liste attend, dans son thread, la configuration que l'action a demandée :
    elle part à l'adresse et avec le jeton qu'elle apporte. Son attente n'émet aucun
    span et ne retient pas l'ouverture de la palette."""
    network.on("POST", COLLECTOR)
    network.on("GET", "/v1/models", {"data": [{"id": "modele-du-dm"}]})
    on_its_way = HeldAnswer()
    job = _restarted_with_the_dm_token_on_its_way(
        tmp_path, network,
        lambda: network.on("GET", CONFIG, {"config": {
            "llmToken": "jeton-neuf", "llm_base_urls": NEW_DM_LLM}}, hold=on_its_way),
        telemetryEnabled=True, telemetryEndpoint=COLLECTOR)
    MainJobShell(job).refresh_models()
    on_its_way.set()
    network.settle()
    asked = [(sent.url, sent.header("Authorization"))
             for sent in network.requests("GET", "/models")]
    assert (asked, on_its_way.timed_out) == (
        [(NEW_DM_LLM + "/models", "Bearer jeton-neuf")], False)
    assert job.runtime.model_lists.known(NEW_DM_LLM) == ["modele-du-dm"]
    assert not [name for name, attributes in spans_sent(network, COLLECTOR)
                if "config.wait_ms" in attributes]


def test_the_list_of_models_does_not_wait_for_a_configuration_past_fifteen_seconds(
        tmp_path, network, fast_clock, threads_started):
    """Une configuration qui tarde ne retient pas la liste plus de quinze secondes :
    elle part vers l'adresse que le poste connaissait, la configuration toujours en
    route."""
    on_its_way = HeldAnswer()
    job = _restarted_with_the_dm_token_on_its_way(
        tmp_path, network,
        lambda: network.on("GET", CONFIG, {"config": {"llmToken": "jeton-neuf",
                                                      "llm_base_urls": NEW_DM_LLM}},
                           hold=on_its_way))
    started_before = len(threads_started)
    MainJobShell(job).refresh_models()
    [listing] = threads_started[started_before:]
    listing.join(timeout=1)
    asked = [sent.url for sent in network.requests("GET", MODELS)]
    on_its_way.set()
    network.settle()
    assert (asked, on_its_way.timed_out) == ([DM_LLM + "/models"], False)


def test_with_the_device_management_down_the_list_of_models_is_asked_all_the_same(
        tmp_path, network):
    job = _restarted_with_the_dm_token_on_its_way(
        tmp_path, network, lambda: network.on("GET", CONFIG, status=503))
    config_before = _config_fetches(network)
    MainJobShell(job).refresh_models()
    network.settle()
    assert len(network.requests("GET", MODELS)) == 1
    assert len(network.requests("GET", CONFIG)) == config_before


def test_a_list_of_models_whose_wait_fails_is_asked_with_what_is_there(network, caplog):
    """Comme une demande, la liste part quand l'attente de la configuration échoue ;
    l'échec est journalisé."""
    fetched = []

    def broken_wait():
        raise RuntimeError("attente en panne")
    with caplog.at_level(logging.INFO):
        ModelLists().refresh(lambda: DM_LLM, fetched.append, prepare=broken_wait)
        network.settle()
    assert "[models] attente de la configuration impossible : attente en panne" in caplog.messages
    assert fetched == [DM_LLM]


def test_a_list_of_models_without_an_address_says_so_in_the_log(network, caplog):
    fetched = []

    def no_address():
        raise RuntimeError("adresse illisible")
    with caplog.at_level(logging.INFO):
        ModelLists().refresh(no_address, fetched.append)
        network.settle()
    assert "[models] rafraîchissement de la liste impossible : adresse illisible" in caplog.messages
    assert fetched == []


def _config_fetches(network):
    network.settle()
    return len(network.requests("GET", CONFIG))


@pytest.fixture
def threads_started(monkeypatch):
    """Les threads démarrés à partir de là, enregistrés dès leur démarrage."""
    started = []
    start = threading.Thread.start

    def counted(thread):
        started.append(thread)
        start(thread)
    monkeypatch.setattr(threading.Thread, "start", counted)
    return started


def _expiring_token_served(tmp_path, network, later):
    served = {"llm_api_tokens": TOKEN, "api_type": "completions",
              "llmTokenExpiresAt": int(time.time()) + 30}
    return _warm(tmp_path, network, served, background_refresh=True, api_type="chat"), "completions"


def _expiring_token_in_memory(tmp_path, network, later):
    job = _warm(tmp_path, network, {"api_type": "completions"}, background_refresh=True,
                api_type="chat")
    credentials.remember(credentials.DM_LLM_TOKEN, TOKEN, int(time.time()) + 30)
    return job, "completions"


def _stale(tmp_path, network, later):
    job = _warm(tmp_path, network, {"api_type": "completions"}, background_refresh=True,
                api_type="chat")
    later(301)
    return job, "completions"


def _device_management_down(tmp_path, network, later):
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True, api_type="chat")
    job.trigger("Documentation")
    network.settle()
    return job, "chat"


READ_STATES = {
    "aucune-configuration": lambda tmp_path, network, later: (
        _job(tmp_path, background_refresh=True, api_type="chat"), "chat"),
    "configuration-de-plus-de-cinq-minutes": _stale,
    "jeton-servi-qui-expire-dans-la-minute": _expiring_token_served,
    "jeton-en-memoire-qui-expire-dans-la-minute": _expiring_token_in_memory,
    "device-management-injoignable": _device_management_down,
}


@pytest.mark.parametrize("state", READ_STATES)
def test_a_read_starts_no_thread_and_sends_nothing(
        tmp_path, network, later, threads_started, state):
    """Lire la configuration, dans la coquille ou par la façade du moteur, rend ce
    qui est en mémoire et ne demande rien au Device Management."""
    job, api_type = READ_STATES[state](tmp_path, network, later)
    network.settle()
    sent_before, started_before = len(network.sent), len(threads_started)
    for read in (job.get_config, MainJobShell(job).get_config):
        assert read("api_type", None) == api_type
        for key in ("llm_base_urls", "llm_api_tokens", "llm_default_models"):
            read(key, "")
    network.settle()
    assert threads_started[started_before:] == []
    assert network.sent[sent_before:] == []


def test_testing_the_model_without_one_names_none_and_asks_no_list(tmp_path, network):
    """Le Device Management n'en donne pas : sa requête part sur le thread principal,
    sans attendre la liste du service d'IA."""
    network.on("POST", "/chat/completions", status=500)
    _listing(network, ["modele-premier"])
    job = _warm(tmp_path, network, {"llm_base_urls": DM_LLM},
                llm_default_models="modele-local", **ENROLLED)
    job.trigger("TestModel")
    network.settle()
    probes = network.requests("POST", "/chat/completions")
    assert probes and not any("model" in sent.json() for sent in probes)
    assert network.requests("GET", MODELS) == []


def test_a_read_fetches_nothing_when_the_device_management_is_off(tmp_path, network):
    job = _job(tmp_path, background_refresh=True, enabled=False, api_type="chat")
    assert job.get_config("api_type", None) == "chat"
    assert _config_fetches(network) == 0


def test_a_request_and_the_list_of_models_fetch_no_configuration_when_the_device_management_is_off(
        tmp_path, network):
    """Sans Device Management, la demande et la liste des modèles partent avec les
    réglages du poste, sans demander de configuration."""
    _listing(network, ["modele-local"])
    job = _job(tmp_path, background_refresh=True, enabled=False, llm_base_urls=LOCAL_LLM)
    MainJobShell(job).wait_for_config("run")
    _refreshed(job, network)
    assert (network.requests("GET", CONFIG), len(network.requests("GET", MODELS))) == ([], 1)


def test_libreoffice_asks_its_configuration_at_start_even_with_a_recent_snapshot(
        tmp_path, network):
    """Au démarrage, le poste redemande sa configuration même si la dernière a moins
    de cinq minutes : une mise à jour, une fonction coupée ou une communication
    publiée entre-temps arrive sans attendre une action."""
    network.on("GET", CONFIG, {"config": {"api_type": "completions"}})
    MainJobShell(_job(tmp_path, background_refresh=True)).wait_for_config("run")
    credentials.forget_all()
    before = _config_fetches(network)
    make_job(config_dir=str(tmp_path), ask_config_at_start=True)
    assert _config_fetches(network) == before + 1


def test_a_failed_refresh_of_one_action_does_not_hold_back_another(
        tmp_path, network, later):
    """La pause après un échec vit sur chaque instance : la demande d'une palette
    encore ouverte redemande la configuration juste après l'échec d'une autre
    action."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}})
    network.on("GET", CONFIG, status=503)
    palette = _job(tmp_path, background_refresh=True)
    MainJobShell(palette).recover_llm_auth()
    later(301)
    make_job(config_dir=str(tmp_path), background_refresh=True).trigger("Documentation")
    after_failure = _config_fetches(network)
    assert after_failure > 1
    later(5)
    MainJobShell(palette).wait_for_config("run")
    assert _config_fetches(network) > after_failure


def test_a_triggered_action_reads_the_snapshot_as_a_cache(tmp_path, network):
    _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    assert _next_action(tmp_path).get_config("api_type", None) == "completions"


def test_a_recovery_with_the_device_management_down_serves_the_snapshot(tmp_path, network):
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}})
    network.on("GET", CONFIG, status=503)
    MainJobShell(_job(tmp_path, api_type="chat")).recover_llm_auth()
    job = _new_instance(tmp_path)
    MainJobShell(job).recover_llm_auth()
    assert _config_fetches(network) > 1
    assert job.get_config("api_type", None) == "completions"


SNAPSHOT_STATES = {
    "plus-de-cinq-minutes": lambda tmp_path: age_dm_snapshot(str(tmp_path), 301),
    # Le jeton du Device Management ne survit pas au processus.
    "libreoffice-relance": lambda tmp_path: credentials.forget_all(),
}


@pytest.mark.parametrize("state", SNAPSHOT_STATES)
def test_the_next_action_reads_the_snapshot_whatever_its_age(tmp_path, network, state):
    _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    SNAPSHOT_STATES[state](tmp_path)
    assert _next_action(tmp_path).get_config("api_type", None) == "completions"


@pytest.mark.parametrize("state", SNAPSHOT_STATES)
def test_an_action_starts_on_the_snapshot_without_waiting_for_the_configuration(
        tmp_path, network, state):
    """La configuration en route remplace l'instantané à son arrivée."""
    on_its_way = HeldAnswer()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}})
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "responses"}},
               hold=on_its_way)
    MainJobShell(_job(tmp_path, api_type="chat")).recover_llm_auth()
    SNAPSHOT_STATES[state](tmp_path)
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    during = job.get_config("api_type", None)
    on_its_way.set()
    network.settle()
    assert (during, on_its_way.timed_out) == ("completions", False)
    assert job.get_config("api_type", None) == "responses"


@pytest.mark.parametrize("action", ["settings", "AboutDialog", "Documentation"])
def test_settings_about_and_documentation_open_while_the_configuration_is_on_its_way(
        tmp_path, network, monkeypatch, action):
    """Seul « Tester le modèle » attend la configuration avant de s'ouvrir."""
    on_its_way = HeldAnswer()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}})
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}}, hold=on_its_way)
    MainJobShell(_job(tmp_path)).recover_llm_auth()
    credentials.forget_all()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    monkeypatch.setattr(entrypoint, "open_settings", lambda _job: None)
    job.trigger(action)
    on_its_way.set()
    network.settle()
    assert not on_its_way.timed_out, f"{action} a attendu la configuration"


def test_without_a_snapshot_an_action_starts_on_the_local_settings(tmp_path, network):
    on_its_way = HeldAnswer()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "responses"}},
               hold=on_its_way)
    job = _job(tmp_path, background_refresh=True, api_type="chat")
    job.trigger("Documentation")
    during = job.get_config("api_type", None)
    on_its_way.set()
    assert (during, on_its_way.timed_out) == ("chat", False)


@pytest.mark.usefixtures("developer_version")
def test_testing_the_model_waits_for_the_configuration_on_its_way(tmp_path, network):
    """Sa requête part sur le thread principal : elle va au service d'IA que la
    configuration annonce, pas à celui du poste."""
    on_its_way = HeldAnswer()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM,
                                          "llm_default_models": "modele-du-dm"}},
               hold=on_its_way)
    network.on("POST", "/chat/completions", status=500)
    network.on("POST", COLLECTOR)
    job = _job(tmp_path, background_refresh=True, llm_base_urls=LOCAL_LLM,
               telemetryEnabled=True, telemetryEndpoint=COLLECTOR, **ENROLLED)
    threading.Timer(0.2, on_its_way.set).start()
    job.trigger("TestModel")
    network.settle()
    probes = network.requests("POST", "/chat/completions")
    assert probes and all(sent.url.startswith(DM_LLM) for sent in probes)
    waits = [(name, attributes) for name, attributes in spans_sent(network, COLLECTOR)
             if name.startswith("ConfigWait")]
    assert [name for name, _ in waits] == ["ConfigWaitAtTrigger"]
    assert waits[0][1]["config.wait_ms"] >= 200


def _on_a_stale_snapshot(tmp_path, network, on_its_way, state="libreoffice-relance",
                         status=200, **settings):
    """Une action vient de demander la configuration, encore en route, sur un
    instantané qui n'est plus frais (`state`)."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM}})
    network.on("GET", CONFIG, {"config": {"llmToken": "jeton-neuf", "llm_base_urls": NEW_DM_LLM}},
               status=status, hold=on_its_way)
    MainJobShell(_job(tmp_path, **settings)).recover_llm_auth()
    SNAPSHOT_STATES[state](tmp_path)
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    return MainJobShell(job)


@pytest.mark.parametrize("state", SNAPSHOT_STATES)
def test_a_request_waits_for_the_configuration_on_its_way(tmp_path, network, state):
    """Elle part avec le service d'IA et le jeton que la configuration apporte."""
    on_its_way = HeldAnswer()
    shell = _on_a_stale_snapshot(tmp_path, network, on_its_way, state)
    threading.Timer(0.2, on_its_way.set).start()
    shell.wait_for_config("run")
    request = shell.build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(NEW_DM_LLM)
    assert request.get_header("Authorization") == "Bearer jeton-neuf"


@pytest.mark.parametrize("status, available", [(200, True), (503, False)],
                         ids=["configuration-recue", "dm-en-echec"])
def test_the_wait_of_a_request_is_measured(tmp_path, network, status, available):
    network.on("POST", COLLECTOR)
    on_its_way = HeldAnswer()
    shell = _on_a_stale_snapshot(tmp_path, network, on_its_way, status=status,
                                 telemetryEnabled=True, telemetryEndpoint=COLLECTOR)
    threading.Timer(0.2, on_its_way.set).start()
    shell.wait_for_config("run")
    [wait] = [attributes for name, attributes in spans_sent(network, COLLECTOR)
              if name == "ConfigWaitAtRun"]
    assert wait["plugin.action"] == "config.wait"
    assert wait["config.available"] is available
    assert wait["config.wait_ms"] >= 200


def test_a_request_that_starts_the_configuration_itself_measures_its_wait(tmp_path, network, later):
    """Sans configuration de moins de cinq minutes ni /config en route, la demande
    demande la configuration elle-même et mesure l'attente qu'elle lui impose."""
    network.on("POST", COLLECTOR)
    on_its_way = HeldAnswer()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM}})
    network.on("GET", CONFIG, {"config": {"llmToken": "jeton-neuf", "llm_base_urls": NEW_DM_LLM}},
               hold=on_its_way)
    job = _job(tmp_path, background_refresh=True,
               telemetryEnabled=True, telemetryEndpoint=COLLECTOR)
    MainJobShell(job).recover_llm_auth()
    later(360)
    threading.Timer(0.2, on_its_way.set).start()
    MainJobShell(job).wait_for_config("run")
    [wait] = [attributes for name, attributes in spans_sent(network, COLLECTOR)
              if name == "ConfigWaitAtRun"]
    assert (wait["config.available"], wait["action"]) == (True, "run")
    assert wait["config.wait_ms"] > 0


def test_a_request_waits_fifteen_seconds_at_most(tmp_path, network, fast_clock):
    """Une configuration qui tarde ne retient pas la demande plus de quinze
    secondes : elle part, la configuration toujours en route."""
    network.on("POST", COLLECTOR)
    on_its_way = HeldAnswer()
    shell = _on_a_stale_snapshot(tmp_path, network, on_its_way,
                                 telemetryEnabled=True, telemetryEndpoint=COLLECTOR)
    shell.wait_for_config("run")
    on_its_way.set()
    network.settle()
    [wait] = [attributes for name, attributes in spans_sent(network, COLLECTOR)
              if name == "ConfigWaitAtRun"]
    assert not on_its_way.timed_out, "la demande a attendu la configuration"
    assert wait["config.available"] is False
    assert 15000 <= wait["config.wait_ms"] < 16000


def test_a_request_does_not_wait_when_its_configuration_is_fresh(tmp_path, network):
    """Une configuration de moins de cinq minutes suffit : la demande part sans
    attendre celle que l'action vient de redemander."""
    network.on("POST", COLLECTOR)
    on_its_way = HeldAnswer()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}})
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}}, hold=on_its_way)
    MainJobShell(_job(tmp_path, telemetryEnabled=True,
                      telemetryEndpoint=COLLECTOR)).recover_llm_auth()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    MainJobShell(job).wait_for_config("run")
    on_its_way.set()
    network.settle()
    assert not on_its_way.timed_out, "la demande a attendu la configuration"
    assert "ConfigWaitAtRun" not in [name for name, _ in spans_sent(network, COLLECTOR)]


def test_a_request_in_the_pause_after_a_failed_configuration_waits_for_nothing(tmp_path, network):
    """Dans la pause de trente secondes qui suit le 503 du Device Management, la
    demande n'attend rien : aucun span d'attente n'est émis."""
    network.on("POST", COLLECTOR)
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True,
               telemetryEnabled=True, telemetryEndpoint=COLLECTOR)
    job.trigger("Documentation")
    network.settle()
    MainJobShell(job).wait_for_config("run")
    assert "ConfigWaitAtRun" not in [name for name, _ in spans_sent(network, COLLECTOR)]


def test_a_request_starts_no_configuration_while_one_is_on_its_way(tmp_path, network):
    """Celle que l'action vient de demander suffit : la demande l'attend sans en
    demander une autre."""
    on_its_way = HeldAnswer()
    shell = _on_a_stale_snapshot(tmp_path, network, on_its_way)
    threading.Timer(0.2, on_its_way.set).start()
    shell.wait_for_config("run")
    network.settle()
    assert len(network.requests("GET", CONFIG)) == 2


WITHOUT_A_FRESH_CONFIGURATION = ["aucune-configuration", "palette-ouverte-depuis-six-minutes"]


def _without_a_fresh_configuration(tmp_path, network, later, state, held):
    """Un poste sans configuration fraîche en mémoire (`state`) ni /config en route.
    Le prochain /config annonce un autre service d'IA, un nouveau jeton et un modèle ;
    il reste en vol jusqu'à `held.set()`."""
    left_open = state == "palette-ouverte-depuis-six-minutes"
    if left_open:
        network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM}})
    network.on("GET", CONFIG, {"config": {"llmToken": "jeton-neuf", "llm_base_urls": NEW_DM_LLM,
                                          "llm_default_models": "modele-neuf"}},
               hold=held)
    job = _job(tmp_path, background_refresh=True)
    if left_open:
        MainJobShell(job).recover_llm_auth()
        later(360)
    return MainJobShell(job)


@pytest.mark.parametrize("state", WITHOUT_A_FRESH_CONFIGURATION)
def test_a_request_without_a_fresh_configuration_asks_for_it_and_waits(
        tmp_path, network, later, state):
    """Elle va chercher la configuration hors du thread principal, l'attend, puis
    part avec le service d'IA et le jeton qu'elle apporte."""
    held = HeldAnswer()
    shell = _without_a_fresh_configuration(tmp_path, network, later, state, held)
    asked_before = len(network.requests("GET", CONFIG))
    threading.Timer(0.2, held.set).start()
    shell.wait_for_config("run")
    request = shell.build_chat_request([{"role": "user", "content": "bonjour"}])
    [asked] = network.requests("GET", CONFIG)[asked_before:]
    assert not asked.on_main_thread
    assert request.full_url.startswith(NEW_DM_LLM)
    assert request.get_header("Authorization") == "Bearer jeton-neuf"
    assert json.loads(request.data)["model"] == "modele-neuf"


def test_after_a_failed_configuration_a_request_asks_again_only_thirty_seconds_later(
        tmp_path, network, later):
    """Dans la pause qui suit un échec, la demande part aussitôt avec ce qu'elle a."""
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True)
    job.trigger("Documentation")
    network.settle()
    shell = MainJobShell(job)
    failed = len(network.requests("GET", CONFIG))
    later(29)
    shell.wait_for_config("run")
    network.settle()
    within_the_pause = len(network.requests("GET", CONFIG))
    later(2)
    shell.wait_for_config("run")
    network.settle()
    assert failed > 0
    assert within_the_pause == failed
    assert len(network.requests("GET", CONFIG)) > failed


WAITING_FOR_THE_DM_TOKEN = {
    "proxy": {"llmToken": TOKEN},
    "proxy-sans-jeton-emis": {"llmToken": "", "llm_api_tokens": ""},
    "direct-avec-cle-du-dm": {"llm_api_tokens": TOKEN},
    "reglages-keycloak": {"keycloakIssuerUrl": "https://sso.example", "keycloakRealm": "mirai",
                          "keycloakClientId": "bureautique"},
}


@pytest.mark.parametrize("dm_token", WAITING_FOR_THE_DM_TOKEN)
@pytest.mark.usefixtures("developer_version")
def test_after_a_restart_a_service_waiting_for_the_dm_token_gets_no_key_of_the_user(
        tmp_path, network, dm_token):
    """Relancé sans le jeton du Device Management, le poste n'envoie pas au
    service d'IA du DM la clé enregistrée pour son propre service."""
    network.on("GET", CONFIG, {"config": {**WAITING_FOR_THE_DM_TOKEN[dm_token],
                                          "llm_base_urls": DM_LLM}})
    MainJobShell(_job(tmp_path, llm_base_urls=LOCAL_LLM,
                      llm_api_tokens="cle-du-poste")).recover_llm_auth()
    credentials.forget_all()
    request = MainJobShell(_next_action(tmp_path)).build_chat_request(
        [{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(DM_LLM)
    assert request.get_header("Authorization") is None


@pytest.mark.usefixtures("developer_version")
def test_without_an_ai_service_from_the_dm_the_key_goes_to_the_service_of_the_user(
        tmp_path, network):
    """Le DM nomme un jeton vide sans annoncer de service d'IA : la demande va au
    service du poste, avec la clé enregistrée pour lui."""
    network.on("GET", CONFIG, {"config": {"llm_base_urls": "", "llm_api_tokens": ""}})
    job = _job(tmp_path, background_refresh=True, llm_base_urls=LOCAL_LLM,
               llm_api_tokens="cle-du-poste")
    job.trigger("Documentation")
    network.settle()
    request = MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(LOCAL_LLM)
    assert request.get_header("Authorization") == "Bearer cle-du-poste"


@pytest.mark.usefixtures("developer_version")
def test_the_service_the_dm_has_just_announced_without_a_token_gets_no_key_of_the_user(
        tmp_path, network):
    """En mode direct, le DM annonce son service d'IA sans jeton : la clé
    enregistrée sur le poste ne part pas vers ce service."""
    network.on("GET", CONFIG, {"config": {"llm_base_urls": DM_LLM, "llm_api_tokens": ""}})
    job = _job(tmp_path, background_refresh=True, llm_api_tokens="cle-du-poste")
    job.trigger("Documentation")
    network.settle()
    request = MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(DM_LLM)
    assert request.get_header("Authorization") is None


@pytest.mark.usefixtures("developer_version")
def test_in_direct_mode_the_key_of_the_user_stays_when_the_dm_does_not_answer(
        tmp_path, network):
    """Le DM annonce son service d'IA sans clé pour lui : quand il ne répond plus,
    la demande part vers ce service sans la clé du poste."""
    network.on("GET", CONFIG, {"config": {"llm_base_urls": DM_LLM, "llm_api_tokens": ""}})
    network.on("GET", CONFIG, status=503)
    first = _job(tmp_path, background_refresh=True, llm_api_tokens="cle-du-poste")
    first.trigger("Documentation")
    network.settle()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    network.settle()
    shell = MainJobShell(job)
    shell.wait_for_config("run")
    request = shell.build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(DM_LLM)
    assert request.get_header("Authorization") is None


@pytest.mark.usefixtures("developer_version")
def test_the_service_another_action_has_just_received_gets_no_key_of_the_user(
        tmp_path, network):
    """L'action ouverte tient une réponse sans service d'IA ; celui que le DM annonce
    ensuite à une autre action devient le sien par l'instantané, sans la clé du poste."""
    network.on("GET", CONFIG, {"config": {"llm_api_tokens": ""}})
    network.on("GET", CONFIG, {"config": {"llm_base_urls": DM_LLM, "llm_api_tokens": ""}})
    job = _job(tmp_path, llm_base_urls=LOCAL_LLM, llm_api_tokens="cle-du-poste")
    MainJobShell(job).recover_llm_auth()
    MainJobShell(_new_instance(tmp_path)).recover_llm_auth()
    request = MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(DM_LLM)
    assert request.get_header("Authorization") is None


@pytest.mark.usefixtures("developer_version")
def test_the_configuration_that_lands_decides_the_key_of_the_user(tmp_path, network):
    """Le DM n'annonce plus de service d'IA : la configuration qui arrive laisse
    partir la clé du poste vers le sien, quel que soit l'instantané relu."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM}})
    network.on("GET", CONFIG, {"config": {"llm_api_tokens": ""}})
    MainJobShell(_job(tmp_path, llm_base_urls=LOCAL_LLM,
                      llm_api_tokens="cle-du-poste")).recover_llm_auth()
    credentials.forget_all()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    network.settle()
    request = MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(LOCAL_LLM)
    assert request.get_header("Authorization") == "Bearer cle-du-poste"


@pytest.mark.usefixtures("developer_version")
def test_a_request_keeps_the_rule_of_the_snapshot_it_was_given(tmp_path, network):
    """Une autre action réécrit l'instantané entre-temps : la demande en cours
    garde la clé du poste pour elle, comme l'exige le service dont elle tient
    l'adresse."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "llm_base_urls": DM_LLM}})
    network.on("GET", CONFIG, {"config": {"llm_base_urls": NEW_DM_LLM}})
    MainJobShell(_job(tmp_path, llm_base_urls=LOCAL_LLM,
                      llm_api_tokens="cle-du-poste")).recover_llm_auth()
    credentials.forget_all()
    job = _next_action(tmp_path)
    MainJobShell(_job(tmp_path, llm_base_urls=LOCAL_LLM,
                      llm_api_tokens="cle-du-poste")).recover_llm_auth()
    request = MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])
    assert request.full_url.startswith(DM_LLM)
    assert request.get_header("Authorization") is None


def test_a_snapshot_reread_without_its_token_does_not_hold_back_the_next_fetch(
        tmp_path, network, fast_clock):
    """Récent mais relu dans un LibreOffice relancé, il ne compte pas comme une
    configuration fraîche : une demande redemande la configuration."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}})
    network.on("GET", CONFIG, status=503)
    MainJobShell(_job(tmp_path, api_type="chat")).recover_llm_auth()
    credentials.forget_all()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.trigger("Documentation")
    asked = _config_fetches(network)
    fast_clock.sleep(31)
    MainJobShell(job).wait_for_config("run")
    assert _config_fetches(network) == asked + 1
    assert job.get_config("api_type", None) == "completions"

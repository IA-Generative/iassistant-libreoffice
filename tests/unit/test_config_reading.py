"""Lecture d'un réglage par la coquille : la source qui l'emporte, ce que la
lecture déclenche et les caches qu'elle tient."""

import json
import logging
import os
import threading
import time
import urllib.error
import webbrowser

import pytest

from src.mirai import credentials, local_config
from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.uno_stubs import make_job, read_user_config, seed_user_config

DM = "https://dm.example"
CONFIG = "/config/config.json"
TOKEN = "jeton-du-dm"
LOCAL_LLM = "https://ia-du-poste.example/v1"


@pytest.fixture(autouse=True)
def browser(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    return opened


@pytest.fixture
def package(tmp_path, monkeypatch):
    """Écrit les réglages embarqués dans l'OXT, à poser avant la première instance."""
    path = tmp_path / "oxt" / local_config.PACKAGE_CONFIG_FILE

    def write(**values):
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")

    monkeypatch.setattr(local_config, "package_config_candidates", lambda module_dir: [str(path)])
    return write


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


def test_without_a_cache_the_users_value_beats_the_snapshot(tmp_path, network):
    _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    assert _new_instance(tmp_path).get_config("api_type", None) == "chat"


def test_without_a_cache_the_snapshot_beats_the_packaged_default(tmp_path, network, package):
    package(api_type="du-paquet")
    _warm(tmp_path, network, {"api_type": "completions"})
    assert _new_instance(tmp_path).get_config("api_type", None) == "completions"


def test_with_neither_cache_nor_snapshot_the_packaged_default_applies(tmp_path, package):
    package(api_type="du-paquet")
    assert _job(tmp_path).get_config("api_type", None) == "du-paquet"


@pytest.mark.parametrize("user_value", [None, ""])
def test_a_blank_user_setting_hides_the_snapshot_and_the_packaged_default(
        tmp_path, network, package, user_value):
    """Le réglage de l'utilisateur l'emporte par sa seule présence."""
    package(api_type="du-paquet")
    _warm(tmp_path, network, {"api_type": "completions"}, api_type=user_value)
    assert _new_instance(tmp_path).get_config("api_type", "defaut") == user_value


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
def test_the_cache_serves_even_the_settings_the_device_management_never_drives(
        tmp_path, network, key, user_value, served):
    """Réglages du poste et transport ne viennent jamais de l'instantané, mais le
    cache les rend comme les autres."""
    job = _warm(tmp_path, network, {key: served}, **{key: user_value})
    assert job.get_config(key, None) == served
    assert _new_instance(tmp_path).get_config(key, None) == user_value


@pytest.mark.parametrize("served, read", [("ia.exa", "ia.exa"), ("ia.ex", LOCAL_LLM)])
def test_an_llm_address_from_the_device_management_counts_from_six_characters(
        tmp_path, network, served, read):
    job = _warm(tmp_path, network, {"llm_base_urls": served}, llm_base_urls=LOCAL_LLM)
    assert job.get_config("llm_base_urls", "") == read


def test_a_short_llm_address_comes_back_through_the_snapshot_without_a_user_setting(
        tmp_path, network):
    job = _warm(tmp_path, network, {"llm_base_urls": "ia.ex"})
    assert job.get_config("llm_base_urls", "defaut") == "ia.ex"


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
    """Un poste dont le modèle choisi est `local`, celui du Device Management
    `served`."""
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
def test_the_model_chosen_follows_the_list_of_the_ai_service(
        tmp_path, network, models, local, served, chosen):
    """Le modèle local s'il est proposé ou si la liste est vide ; sinon celui du
    Device Management au même test ; sinon le premier de la liste ; sinon
    local, Device Management ou défaut."""
    job = _choosing(tmp_path, network, models, local, served)
    assert job.get_config("llm_default_models", "modele-par-defaut") == chosen


@pytest.mark.parametrize("models, local, served, chosen", [
    ([], None, "m-dm", "m-dm"),
    (["modele-premier", "m-dm5"], "modele-local", "m-dm5", "modele-premier"),
    (["modele-premier", "m-dm-6"], "modele-local", "m-dm-6", "m-dm-6"),
])
def test_a_short_model_name_from_the_device_management_is_dropped_from_the_cache_only(
        tmp_path, network, models, local, served, chosen):
    """Sous six caractères, il revient par l'instantané quand l'utilisateur n'a
    pas choisi de modèle ; sinon il est ignoré, même proposé par le service."""
    job = _choosing(tmp_path, network, models, local, served)
    assert job.get_config("llm_default_models", "modele-par-defaut") == chosen


def test_a_model_replaced_by_the_first_of_the_list_is_not_saved(tmp_path, network):
    job = _choosing(tmp_path, network, ["modele-premier"], local="modele-local")
    assert job.get_config("llm_default_models", "") == "modele-premier"
    assert read_user_config(str(tmp_path))["llm_default_models"] == "modele-local"


@pytest.mark.parametrize("local, served, chosen", [
    ("modele-local", "modele-dm", "modele-local"),
    (None, "modele-dm", "modele-dm"),
    (None, None, "modele-par-defaut"),
])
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
def test_another_address_asks_its_own_list(tmp_path, network, models):
    job = _choosing(tmp_path, network, models, local="modele-local")
    job.set_config("llm_base_urls", OTHER_LLM)
    _refreshed(job, network)
    assert [sent.url for sent in network.sent if sent.url.endswith("/models")] == [
        LOCAL_LLM + "/models", OTHER_LLM + "/models"]


def test_each_address_keeps_its_own_list(tmp_path, network):
    job = _choosing(tmp_path, network, ["modele-premier"], local="modele-local")
    job.set_config("llm_base_urls", OTHER_LLM)
    assert job.get_config("llm_default_models", "") == "modele-local"
    job.set_config("llm_base_urls", LOCAL_LLM)
    assert job.get_config("llm_default_models", "") == "modele-premier"


def test_the_next_action_reads_the_list_without_asking_it_again(tmp_path, network):
    _choosing(tmp_path, network, ["modele-premier"], local="modele-local")
    assert _new_instance(tmp_path).get_config("llm_default_models", "") == "modele-premier"
    assert len(network.requests("GET", MODELS)) == 1


@pytest.mark.parametrize("failure", [
    {"status": 500},
    {"error": urllib.error.URLError("hors ligne")},
    {"error": TimeoutError("timed out")},
], ids=["http-500", "hors-ligne", "delai-depasse"])
def test_a_failed_attempt_keeps_the_last_list(tmp_path, network, fast_clock, failure):
    _listing(network, ["modele-premier"])
    network.on("GET", MODELS, **failure)
    job = _refreshed(_workstation(tmp_path, network, local="modele-local"), network)
    fast_clock.sleep(301)
    _refreshed(job, network)
    assert len(network.requests("GET", MODELS)) == 2
    assert job.get_config("llm_default_models", "") == "modele-premier"


def test_an_empty_answer_replaces_the_last_list(tmp_path, network, fast_clock):
    _listing(network, ["modele-premier"])
    _listing(network, [])
    job = _refreshed(_workstation(tmp_path, network, local="modele-local"), network)
    fast_clock.sleep(301)
    _refreshed(job, network)
    assert len(network.requests("GET", MODELS)) == 2
    assert job.get_config("llm_default_models", "") == "modele-local"


def _config_fetches(network):
    network.settle()
    return len(network.requests("GET", CONFIG))


def test_a_read_without_cache_fetches_the_configuration_in_the_background(tmp_path, network):
    """La lecture rend aussitôt la valeur locale ; la suivante, celle du Device
    Management."""
    release = threading.Event()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}},
               hold=release)
    job = _job(tmp_path, background_refresh=True, api_type="chat")
    assert job.get_config("api_type", None) == "chat"
    release.set()
    assert _config_fetches(network) == 1
    assert not network.requests("GET", CONFIG)[0].on_main_thread
    assert job.get_config("api_type", None) == "completions"


def test_a_stale_cache_is_still_served_and_the_read_asks_for_a_new_one(
        tmp_path, network, fast_clock):
    release = threading.Event()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}})
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "chat-du-dm"}},
               hold=release)
    job = _job(tmp_path, background_refresh=True, api_type="chat")
    MainJobShell(job).recover_llm_auth()
    fast_clock.sleep(299)
    assert job.get_config("api_type", None) == "completions"
    assert _config_fetches(network) == 1
    fast_clock.sleep(2)
    assert job.get_config("api_type", None) == "completions"
    release.set()
    assert _config_fetches(network) == 2
    assert job.get_config("api_type", None) == "chat-du-dm"


def test_a_read_without_cache_reloads_the_snapshot_when_the_device_management_is_down(
        tmp_path, network):
    """La récupération lancée par la lecture recharge l'instantané avant
    d'appeler le Device Management, et le garde faute de réponse."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}})
    network.on("GET", CONFIG, status=503)
    MainJobShell(_job(tmp_path, api_type="chat")).recover_llm_auth()
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    job.get_config("api_type", None)
    assert _config_fetches(network) > 1
    assert job.get_config("api_type", None) == "completions"


def test_a_read_fetches_nothing_when_the_device_management_is_off(tmp_path, network):
    job = _job(tmp_path, background_refresh=True, enabled=False, api_type="chat")
    assert job.get_config("api_type", None) == "chat"
    assert _config_fetches(network) == 0


def test_without_a_cache_each_read_fetches_again_even_after_a_failure(tmp_path, network):
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True)
    job.get_config("api_type", None)
    after_first_read = _config_fetches(network)
    job.get_config("api_type", None)
    assert 0 < after_first_read < _config_fetches(network)


def test_a_read_starts_no_second_fetch_while_one_is_in_flight(tmp_path, network, caplog):
    """Le journal de la coquille ne montre aucune autre tentative."""
    caplog.set_level(logging.INFO)
    release = threading.Event()
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}}, hold=release)
    job = _job(tmp_path, background_refresh=True)
    job.get_config("api_type", None)
    deadline = time.monotonic() + 2
    while not network.requests("GET", CONFIG) and time.monotonic() < deadline:
        time.sleep(0.01)
    job.get_config("api_type", None)
    job.get_config("api_type", None)
    release.set()
    assert _config_fetches(network) == 1
    assert "recursion guard" not in caplog.text


def test_a_read_starts_no_refresh_within_twenty_seconds_of_the_last_one(
        tmp_path, network, fast_clock):
    """Après un échec, la pause de 30 s retient la récupération qu'une lecture
    lance ; passé cette pause, une lecture faite moins de 20 s après ce lancement
    n'en lance pas d'autre, celle d'après si."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, "api_type": "completions"}})
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True)
    MainJobShell(job).recover_llm_auth()
    fast_clock.sleep(301)
    job.get_config("api_type", None)
    after_failure = _config_fetches(network)
    assert after_failure > 1
    fast_clock.sleep(21)
    job.get_config("api_type", None)
    assert _config_fetches(network) == after_failure
    fast_clock.sleep(19)
    assert job.get_config("api_type", None) == "completions"
    assert _config_fetches(network) == after_failure
    fast_clock.sleep(1)
    job.get_config("api_type", None)
    assert _config_fetches(network) > after_failure


def test_a_read_fetches_again_once_the_pause_after_a_failure_is_over(
        tmp_path, network, fast_clock):
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}})
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True)
    MainJobShell(job).recover_llm_auth()
    fast_clock.sleep(301)
    job.get_config("api_type", None)
    after_failure = _config_fetches(network)
    fast_clock.sleep(31)
    job.get_config("api_type", None)
    assert _config_fetches(network) > after_failure


def test_a_failed_refresh_of_one_action_does_not_hold_back_another(
        tmp_path, network, fast_clock):
    """Anti-rebond et pause après un échec vivent sur chaque instance : la palette
    encore ouverte relance sa récupération juste après l'échec d'une autre
    action."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN}})
    network.on("GET", CONFIG, status=503)
    palette = _job(tmp_path, background_refresh=True)
    MainJobShell(palette).recover_llm_auth()
    fast_clock.sleep(301)
    make_job(config_dir=str(tmp_path), background_refresh=True).get_config("api_type", None)
    after_failure = _config_fetches(network)
    assert after_failure > 1
    fast_clock.sleep(5)
    palette.get_config("api_type", None)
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


def test_a_snapshot_older_than_five_minutes_is_not_reloaded(tmp_path, network, fast_clock):
    _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    fast_clock.sleep(299)
    assert _next_action(tmp_path).get_config("api_type", None) == "completions"
    fast_clock.sleep(2)
    assert _next_action(tmp_path).get_config("api_type", None) == "chat"


def test_a_snapshot_naming_a_token_is_not_reloaded_without_the_token_in_memory(
        tmp_path, network):
    """Ainsi d'un LibreOffice relancé : le jeton ne survit pas au processus."""
    _warm(tmp_path, network, {"api_type": "completions"}, api_type="chat")
    credentials.forget_all()
    assert _next_action(tmp_path).get_config("api_type", None) == "chat"

"""Le jeton que l'extension présente à l'IA : d'où il vient, sous quel en-tête,
quand il expire, comment la session se renouvelle et ce que fait une requête
refusée (401)."""

import time

import pytest

from src.mirai import credentials
from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.dm_responses import dm_response
from tests.stubs.uno_stubs import make_job, seed_user_config

DM = "https://dm-a.example"
CONFIG = "/config/config.json"
LLM = "https://ia.example/v1"
LATER = 4102444800
PAIR = {"relay_client_id": "client-1", "relay_client_key": "cle-1", "relay_dm_base": DM,
        "relay_key_expires_at": LATER}


@pytest.fixture(autouse=True)
def _models(network):
    """La liste des modèles, que chaque requête de chat consulte avec le même jeton."""
    network.on("GET", "/models", {"data": [{"id": "modele"}]})


def _job(tmp_path, paired=True, background_refresh=False, **settings):
    """Un poste rattaché au Device Management `DM`, sans télémétrie ; `paired`, il
    tient une paire relais valide et une reprise ne l'enrôle pas."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False, "llm_base_urls": LLM,
                                     **(PAIR if paired else {}), **settings})
    return make_job(config_dir=str(tmp_path), background_refresh=background_refresh)


def _answer(**settings):
    """Une réponse /config sans jeton pour l'IA, complétée de `settings` sous `config`."""
    served = dm_response("v2")
    del served["config"]["llmToken"]
    served["config"].update(settings)
    return served


def _warm(job):
    """Une reprise : la réponse /config est alors en cache."""
    return MainJobShell(job).recover_llm_auth()


def _build(job):
    """La requête de chat que le moteur enverrait."""
    return MainJobShell(job).build_chat_request([{"role": "user", "content": "bonjour"}])


def _presented(request, name="Authorization"):
    return {key.lower(): value for key, value in request.header_items()}.get(name.lower())


@pytest.mark.parametrize("served, presented", [
    (_answer(llmToken="jeton-du-dm", llm_api_tokens="jeton-du-cache", llmTokenExpiresAt=LATER),
     "jeton-du-cache"),
    (_answer(llmToken="jeton-du-dm", llm_api_tokens="court", llmTokenExpiresAt=LATER),
     "jeton-du-dm"),
    (_answer(llmToken="jeton-du-dm", llmTokenExpiresAt=LATER), "jeton-du-dm"),
], ids=["llm_api_tokens", "llm_api_tokens-under-six-characters", "llmToken"])
def test_the_token_of_the_answer_comes_before_the_key_of_the_user(
        tmp_path, network, served, presented):
    """`llm_api_tokens` de la réponse en cache s'il a six caractères ou plus, sinon
    la copie en mémoire du jeton de la réponse (`llmToken` d'abord)."""
    network.on("GET", CONFIG, served)
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur")
    _warm(job)
    assert _presented(_build(job)) == "Bearer " + presented


def test_the_token_of_the_device_management_in_memory_comes_before_the_key_of_the_user(
        tmp_path, network):
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur")
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
    assert _presented(_build(job)) == "Bearer jeton-du-dm"


def test_without_a_token_of_the_device_management_the_key_of_the_user_is_presented(
        tmp_path, network):
    assert _presented(_build(_job(tmp_path, llm_api_tokens="cle-utilisateur"))) == (
        "Bearer cle-utilisateur")


def test_without_any_token_the_default_is_given(tmp_path, network):
    assert _job(tmp_path).get_config("llm_api_tokens", "par-defaut") == "par-defaut"


@pytest.mark.parametrize("section, presented", [("config", "Bearer abc"), ("settings", None)])
def test_a_token_under_six_characters_is_presented_only_from_the_config_section(
        tmp_path, network, section, presented):
    """Sous `config`, la réponse remplit aussi la mémoire, qui ne compte pas les
    caractères."""
    network.on("GET", CONFIG, {section: {"llm_base_urls": LLM, "llm_api_tokens": "abc"}})
    job = _job(tmp_path)
    _warm(job)
    assert _presented(_build(job)) == presented


@pytest.mark.parametrize("expires_in, presented, asked_again", [
    (3600, "Bearer jeton-du-dm", False), (30, None, True)], ids=["valid", "within-a-minute"])
def test_a_token_of_the_answer_that_expires_within_a_minute_asks_the_configuration_again(
        tmp_path, network, expires_in, presented, asked_again):
    network.on("GET", CONFIG, _answer(llm_api_tokens="jeton-du-dm",
                                      llmTokenExpiresAt=int(time.time()) + expires_in))
    job = _job(tmp_path, background_refresh=True)
    _warm(job)
    request = _build(job)
    network.settle()
    assert _presented(request) == presented
    assert (len(network.requests("GET", CONFIG)) > 1) is asked_again


@pytest.mark.parametrize("expires_in, presented, asked_again", [
    (3600, "Bearer jeton-du-dm", False), (30, None, True)], ids=["valid", "within-a-minute"])
def test_a_token_in_memory_that_expires_within_a_minute_asks_the_configuration_again(
        tmp_path, network, expires_in, presented, asked_again):
    network.on("GET", CONFIG, _answer())
    job = _job(tmp_path, background_refresh=True)
    _warm(job)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm", int(time.time()) + expires_in)
    request = _build(job)
    network.settle()
    assert _presented(request) == presented
    assert (len(network.requests("GET", CONFIG)) > 1) is asked_again


def test_reading_the_token_asks_the_configuration_when_none_is_held(tmp_path, network):
    network.on("GET", CONFIG, dm_response("v2"))
    _job(tmp_path, background_refresh=True).get_config("llm_api_tokens", "")
    network.settle()
    assert len(network.requests("GET", CONFIG)) == 1

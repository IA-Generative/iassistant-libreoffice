"""Ce que l'ouverture de la palette envoie sur le réseau, avec quel délai et
depuis quel thread.

À l'ouverture, l'assistant redemande en arrière-plan la liste des modèles du
service d'IA, puis lit l'adresse et le modèle de l'IA pour la mesure
d'ouverture, sur le thread principal de LibreOffice, avant d'afficher la
fenêtre. Ces tests disent quelles requêtes l'ouverture envoie, avec quel
délai, depuis quel thread, et si elle attend leur réponse.
"""

import time
import urllib.parse

from src.mirai.core import entry
from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.dm_responses import dm_response
from tests.stubs.fake_network import HeldAnswer
from tests.stubs.uno_stubs import age_dm_snapshot, make_job, make_jwt, seed_user_config

DM = "https://dm-a.example"
CONFIG = "/config/config.json"
PROXY = DM + "/llm/v1"
TOKEN = "https://sso.example/realms/mirai/protocol/openid-connect/token"
LIST = {"data": [{"id": "modele"}]}
ENROLLED = {"enrolled": True, "relay_client_id": "poste-1", "relay_client_key": "cle-1",
            "relay_dm_base": DM, "relay_key_expires_at": 4102444800}


class _Selection:
    def getByIndex(self, _index):
        return self

    def getString(self):
        return ""


class _WriterDocument:
    Text = object()

    class CurrentController:
        @staticmethod
        def getSelection():
            return _Selection()


def _job(tmp_path, **settings):
    """Un poste rattaché au Device Management `DM`, sans télémétrie, dont le
    rafraîchissement de fond de la configuration part comme dans LibreOffice."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False, **settings})
    return make_job(config_dir=str(tmp_path), background_refresh=True)


def _warm(job):
    """Une première demande : la réponse /config est ensuite en cache."""
    MainJobShell(job).wait_for_config("run")


def _proxy_answer(**config):
    """Une réponse /config qui annonce le proxy du Device Management."""
    served = dm_response("v2")
    served["config"].update({"llm_base_urls": PROXY,
                             "llmTokenExpiresAt": int(time.time()) + 3600, **config})
    return served


def _opening(job, network, held=None):
    """Ouvre la palette sur un document Writer ; rend, dans l'ordre d'envoi, les
    requêtes de l'ouverture, celles qu'elle lance en arrière-plan comprises :
    (méthode, chemin, délai, partie du thread principal). `held` libère, une
    fois la palette ouverte, la réponse retenue en vol."""
    network.settle()
    network.sent.clear()
    palette = entry.open_palette(job, _WriterDocument())
    if held is not None:
        held.set()
    network.settle()
    assert palette is not None
    return [(sent.method, urllib.parse.urlparse(sent.url).path, sent.timeout,
             sent.on_main_thread) for sent in network.sent]


def test_with_a_fresh_configuration_the_opening_asks_the_list_of_models_in_the_background(
        tmp_path, network, palette_module):
    """La palette s'affiche sans attendre la liste, encore en vol."""
    models = HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer())
    network.on("GET", "/models", LIST, hold=models)
    job = _job(tmp_path)
    _warm(job)
    assert _opening(job, network, models) == [("GET", "/llm/v1/models", 10, False)]
    assert not models.timed_out, "l'ouverture a attendu la liste des modèles"


def test_without_a_configuration_the_list_of_models_waits_for_the_one_it_asks(
        tmp_path, network, palette_module):
    """La palette s'affiche sans attendre : le thread de la liste demande la
    configuration et l'attend avant de demander les modèles, avec son jeton."""
    config = HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer(), hold=config)
    network.on("GET", "/models", LIST)
    job = _job(tmp_path, llm_base_urls=PROXY)
    assert _opening(job, network, config) == [
        ("GET", CONFIG, 4, False), ("GET", "/llm/v1/models", 10, False)]
    assert not config.timed_out, "l'ouverture a attendu la configuration"
    assert network.requests("GET", "/models")[0].header("Authorization") == "Bearer jeton-du-dm"


def test_an_expired_token_of_the_device_management_is_renewed_before_the_list_of_models(
        tmp_path, network, palette_module):
    """La liste des modèles attend le renouvellement, hors du thread principal, et
    part avec le nouveau jeton."""
    renewal = HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer(llmTokenExpiresAt=1))
    network.on("GET", CONFIG, _proxy_answer(llmToken="jeton-renouvele"), hold=renewal)
    network.on("GET", "/models", LIST)
    job = _job(tmp_path)
    _warm(job)
    assert _opening(job, network, renewal) == [
        ("GET", CONFIG, 4, False), ("GET", "/llm/v1/models", 10, False)]
    assert not renewal.timed_out, "l'ouverture a attendu le renouvellement"
    assert network.requests("GET", "/models")[0].header("Authorization") == \
        "Bearer jeton-renouvele"


def test_outside_the_proxy_an_expired_session_is_renewed_in_the_background(
        tmp_path, network, palette_module):
    """Hors proxy, la liste des modèles demande une session : le renouvellement
    Keycloak part avant elle, en arrière-plan comme elle."""
    renewal = HeldAnswer()
    network.on("GET", CONFIG, dm_response("keycloak"))
    network.on("POST", TOKEN, {"access_token": "acces-renouvele"}, hold=renewal)
    network.on("GET", "/models", LIST)
    session = make_jwt({"email": "agent@ministere.example", "exp": int(time.time()) - 60})
    job = _job(tmp_path, llm_base_urls="https://ia.example/v1", access_token=session,
               refresh_token="renouvellement-1")
    _warm(job)
    assert _opening(job, network, renewal) == [
        ("POST", "/realms/mirai/protocol/openid-connect/token", 35, False),
        ("GET", "/v1/models", 10, False)]
    assert not renewal.timed_out, "l'ouverture a attendu le renouvellement"


def test_a_failing_list_of_models_is_asked_once_and_the_palette_still_opens(
        tmp_path, network, palette_module):
    network.on("GET", CONFIG, _proxy_answer())
    network.on("GET", "/models", status=500)
    job = _job(tmp_path)
    _warm(job)
    assert _opening(job, network) == [("GET", "/llm/v1/models", 10, False)]


def test_an_opening_within_five_minutes_asks_nothing(tmp_path, network, palette_module):
    network.on("GET", CONFIG, _proxy_answer())
    network.on("GET", "/models", LIST)
    job = _job(tmp_path)
    _warm(job)
    _opening(job, network)
    assert _opening(job, network) == []


def test_two_openings_in_a_row_ask_the_list_once(tmp_path, network, palette_module):
    """La seconde ouverture arrive avant la réponse à la première."""
    answer = HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer())
    network.on("GET", "/models", LIST, hold=answer)
    job = _job(tmp_path)
    _warm(job)
    network.settle()
    entry.open_palette(job, _WriterDocument())
    entry.open_palette(job, _WriterDocument())
    answer.set()
    network.settle()
    assert not answer.timed_out, "la première ouverture a attendu la liste"
    assert len(network.requests("GET", "/models")) == 1


def test_an_action_opens_the_palette_while_the_configuration_is_on_its_way(
        tmp_path, network, palette_module):
    """Plus de cinq minutes après l'action précédente, la palette s'ouvre sur
    l'instantané sans attendre le /config que l'action vient de lancer."""
    config = HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer())
    network.on("GET", CONFIG, _proxy_answer(), hold=config)
    network.on("GET", "/models", LIST)
    _warm(_job(tmp_path, **ENROLLED))
    network.settle()
    age_dm_snapshot(str(tmp_path), 301)
    action = _job(tmp_path, **ENROLLED)
    desktop = action.ctx.ServiceManager.createInstanceWithContext.return_value
    desktop.getCurrentComponent.return_value = _WriterDocument()
    action.trigger("OpenAssistant")
    config.set()
    network.settle()
    assert not config.timed_out, "l'action a attendu la configuration"
    assert network.requests("GET", "/llm/v1/models")

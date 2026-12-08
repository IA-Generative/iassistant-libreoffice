"""Ce que l'ouverture de la palette envoie sur le réseau, avec quel délai et
depuis quel thread.

À l'ouverture, l'assistant redemande en arrière-plan la liste des modèles du
service d'IA, puis lit l'adresse et le modèle de l'IA pour la mesure
d'ouverture, sur le thread principal de LibreOffice, avant d'afficher la
fenêtre. Ces tests disent quelles requêtes l'ouverture envoie, avec quel
délai, depuis quel thread, et si elle attend leur réponse.
"""

import threading
import time
import urllib.parse

from src.mirai.core import entry
from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.dm_responses import dm_response
from tests.stubs.uno_stubs import make_job, make_jwt, seed_user_config

DM = "https://dm-a.example"
CONFIG = "/config/config.json"
PROXY = DM + "/llm/v1"
TOKEN = "https://sso.example/realms/mirai/protocol/openid-connect/token"
LIST = {"data": [{"id": "modele"}]}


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


class _HeldAnswer(threading.Event):
    """Retient en vol la réponse d'une requête jusqu'à `set()`. `timed_out` dit
    si le faux réseau a dû la lâcher seul, faute d'un `set()` à temps : celui
    qui l'attendait n'a pas rendu la main avant."""

    timed_out = False

    def wait(self, timeout=None):
        released = super().wait(timeout)
        self.timed_out = self.timed_out or not released
        return released


def _job(tmp_path, **settings):
    """Un poste rattaché au Device Management `DM`, sans télémétrie, dont le
    rafraîchissement de fond de la configuration part comme dans LibreOffice."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False, **settings})
    return make_job(config_dir=str(tmp_path), background_refresh=True)


def _warm(job):
    """Une première lecture : la réponse /config est ensuite en cache."""
    MainJobShell(job).get_config("llm_base_urls")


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
    models = _HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer())
    network.on("GET", "/models", LIST, hold=models)
    job = _job(tmp_path)
    _warm(job)
    assert _opening(job, network, models) == [("GET", "/llm/v1/models", 10, False)]
    assert not models.timed_out, "l'ouverture a attendu la liste des modèles"


def test_without_a_configuration_the_opening_fetches_it_in_the_background(
        tmp_path, network, palette_module):
    """La liste des modèles part sans attendre la configuration, encore en vol."""
    config = _HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer(), hold=config)
    network.on("GET", "/models", LIST)
    job = _job(tmp_path, llm_base_urls=PROXY)
    assert sorted(_opening(job, network, config)) == [
        ("GET", CONFIG, 4, False), ("GET", "/llm/v1/models", 10, False)]
    assert not config.timed_out, "l'ouverture a attendu la configuration"


def test_an_expired_token_of_the_device_management_is_renewed_in_the_background(
        tmp_path, network, palette_module):
    """La liste des modèles part sans jeton, sans attendre le renouvellement."""
    renewal = _HeldAnswer()
    network.on("GET", CONFIG, _proxy_answer(llmTokenExpiresAt=1))
    network.on("GET", CONFIG, _proxy_answer(), hold=renewal)
    network.on("GET", "/models", LIST)
    job = _job(tmp_path)
    _warm(job)
    assert sorted(_opening(job, network, renewal)) == [
        ("GET", CONFIG, 4, False), ("GET", "/llm/v1/models", 10, False)]
    assert not renewal.timed_out, "l'ouverture a attendu le renouvellement"
    assert network.requests("GET", "/models")[0].header("Authorization") is None


def test_outside_the_proxy_an_expired_session_is_renewed_in_the_background(
        tmp_path, network, palette_module):
    """Hors proxy, la liste des modèles demande une session : le renouvellement
    Keycloak part avant elle, en arrière-plan comme elle."""
    renewal = _HeldAnswer()
    network.on("GET", CONFIG, dm_response("keycloak"))
    network.on("POST", TOKEN, {"access_token": "acces-renouvele"}, hold=renewal)
    network.on("GET", "/models", LIST)
    session = make_jwt({"email": "agent@ministere.example", "exp": int(time.time()) - 60})
    job = _job(tmp_path, llm_base_urls="https://ia.example/v1", access_token=session,
               refresh_token="renouvellement-1")
    _warm(job)
    assert _opening(job, network, renewal) == [
        ("POST", "/realms/mirai/protocol/openid-connect/token", 20, False),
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
    answer = _HeldAnswer()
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

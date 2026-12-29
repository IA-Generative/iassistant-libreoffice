"""En mode DM, le champ « Token OWUI » reste vide ; les requêtes utilisent le
llmToken minté par le DM. Hors DM, le champ affiche la clé de l'utilisateur.
« Login SSO » ouvre une session neuve."""

import http.client
import socket
import sys
import threading
import time
import urllib.parse
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.mirai import credentials, entrypoint
from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.fake_network import HeldAnswer
from tests.stubs.uno_stubs import install, make_job, make_jwt, seed_user_config

install()


def _job(tmp_path, dm_enabled, token):
    job = make_job(config_dir=str(tmp_path))
    job._device_management_enabled = lambda: dm_enabled
    job.get_config = MagicMock(
        side_effect=lambda key, default=None: token if key == "llm_api_tokens" else default)
    return job


def test_dm_mode_keeps_field_empty_but_requests_use_token(tmp_path):
    job = _job(tmp_path, True, "dm-token-123456")
    assert job._settings_token_values() == ("", "dm-token-123456")


def test_offline_mode_shows_the_user_key(tmp_path):
    job = _job(tmp_path, False, "user-key-123456")
    assert job._settings_token_values() == ("user-key-123456", "user-key-123456")


class _Control:
    def __init__(self, model):
        self.model, self.listeners = model, []

    def getModel(self):
        return self.model

    def addActionListener(self, listener):
        self.listeners.append(listener)

    def __getattr__(self, name):
        return lambda *args: 0


class _Dialog:
    """Une boîte de dialogue UNO : `script` y joue l'utilisateur quand elle s'ouvre."""

    def __init__(self, script):
        self.controls, self.script = {}, script

    def setModel(self, model):
        model.dialog = self

    def getControl(self, name):
        return self.controls.get(name)

    def getPosSize(self):
        return SimpleNamespace(Width=1, Height=1)

    def convertSizeToPixel(self, *args):
        return SimpleNamespace(Width=1, Height=1)

    def execute(self):
        self.script(self)
        return 0

    def __getattr__(self, name):
        return lambda *args: None


class _DialogModel:
    def createInstance(self, _name):
        return SimpleNamespace(Text="")

    def insertByName(self, name, model):
        self.dialog.controls[name] = _Control(model)


def _click_test(monkeypatch, job, address=None, before=None, key=None,
                button=("btn_test_token", "test_token")):
    """Ouvre Paramètres, saisit `address` et `key` à la place de ce qui est affiché
    et clique sur « Tester le jeton », ou sur `button` (nom, commande) ; `before`
    joue ce qui arrive pendant que la boîte est ouverte."""
    name, command = button
    clicks = []

    def script(dialog):
        if before:
            before()
        if address:
            dialog.getControl("edit_endpoint").getModel().Text = address
        if key:
            dialog.getControl("edit_api_key").getModel().Text = key
        control = dialog.getControl(name)
        for listener in control.listeners:
            listener.actionPerformed(SimpleNamespace(Source=control, ActionCommand=command))
            clicks.append(control)

    made = {"com.sun.star.awt.UnoControlDialog": lambda: _Dialog(script),
            "com.sun.star.awt.UnoControlDialogModel": _DialogModel}
    ctx = MagicMock()
    ctx.getServiceManager.return_value.createInstanceWithContext.side_effect = (
        lambda name, _ctx: made.get(name, MagicMock)())
    monkeypatch.setattr(entrypoint, "uno", MagicMock(getComponentContext=lambda: ctx))
    for module in ("awt.PosSize", "awt.PushButtonType", "util.MeasureUnit"):
        monkeypatch.setitem(sys.modules, "com.sun.star." + module, MagicMock())
    monkeypatch.setattr(entrypoint, "pump_events", lambda *args: None)
    monkeypatch.setattr(entrypoint.time, "sleep", lambda seconds: None)
    job.trigger("settings")
    # L'action retient ses erreurs : sans clic, le test ne montrerait rien.
    assert len(clicks) == 1


def _under_a_dm(tmp_path, network, served, then=None, held=None, **settings):
    """Un poste enrôlé qui vient de recevoir `served` du Device Management ; la
    réponse suivante, `then`, reste en vol jusqu'à `held.set()`."""
    network.on("GET", "/config/config.json", {"config": served})
    if held:
        network.on("GET", "/config/config.json", {"config": then}, hold=held)
    network.on("GET", "/health", {})
    network.on("GET", "/models", {"data": [{"id": "modele"}]})
    seed_user_config(str(tmp_path), {
        "enabled": True, "bootstrap_urls": ["https://dm.example"], "telemetryEnabled": False,
        "enrolled": True, "relay_client_id": "poste-1", "relay_client_key": "cle-1",
        "relay_dm_base": "https://dm.example", "relay_key_expires_at": 4102444800, **settings})
    job = make_job(config_dir=str(tmp_path))
    MainJobShell(job).recover_llm_auth()
    return job


def _presented(network, host):
    """Les en-têtes `Authorization` que `host` a reçus."""
    network.settle()
    return {sent.header("Authorization") for sent in network.sent if sent.url.split("/")[2] == host}


DM_LLM = "https://ia-du-dm.example/v1"
KEYCLOAK = {"keycloakIssuerUrl": "https://sso.example", "keycloakRealm": "mirai"}
TOKEN = "/protocol/openid-connect/token"
FRESH = {"access_token": make_jwt({"email": "agent@ministere.example", "exp": 4102444800}),
         "refresh_token": "renouvellement-neuf"}


@pytest.mark.parametrize("served", [KEYCLOAK, {"llmToken": "", "llm_api_tokens": ""}],
                         ids=["keycloak", "proxy"])
@pytest.mark.usefixtures("developer_version")
def test_testing_ones_own_service_under_a_dm_uses_the_saved_key(
        tmp_path, network, monkeypatch, served):
    """Le champ du jeton reste vide sous un Device Management : la clé enregistrée
    accompagne l'adresse du service de l'utilisateur, jamais celle du DM."""
    job = _under_a_dm(tmp_path, network, {"llm_base_urls": DM_LLM, **served},
                      llm_api_tokens="cle-utilisateur")
    _click_test(monkeypatch, job, "https://ia.utilisateur/v1")
    assert "Bearer cle-utilisateur" in _presented(network, "ia.utilisateur")
    assert "Bearer cle-utilisateur" not in _presented(network, "ia-du-dm.example")


@pytest.mark.parametrize("saved", ["cle-utilisateur", ""], ids=["saved-key", "no-key"])
@pytest.mark.usefixtures("developer_version")
def test_the_key_typed_in_settings_is_the_one_tested(tmp_path, network, monkeypatch, saved):
    job = _under_a_dm(tmp_path, network, {"llm_base_urls": DM_LLM, **KEYCLOAK},
                      llm_api_tokens=saved)
    _click_test(monkeypatch, job, "https://ia.utilisateur/v1", key="cle-saisie")
    assert _presented(network, "ia.utilisateur") == {None, "Bearer cle-saisie"}


@pytest.mark.parametrize("served", [{"llm_base_urls": DM_LLM, **KEYCLOAK}, {}],
                         ids=["service-of-the-dm", "no-service-of-the-dm"])
@pytest.mark.usefixtures("developer_version")
def test_testing_a_blank_token_presents_none_and_keeps_the_saved_key(
        tmp_path, network, monkeypatch, served):
    job = _under_a_dm(tmp_path, network, served, llm_api_tokens="cle-utilisateur")
    _click_test(monkeypatch, job, "https://ia.utilisateur/v1", key=" ")
    assert _presented(network, "ia.utilisateur") == {None}
    network.sent.clear()
    _click_test(monkeypatch, job, "https://ia.utilisateur/v1")
    assert _presented(network, "ia.utilisateur") == {None, "Bearer cle-utilisateur"}


@pytest.mark.parametrize("served", [KEYCLOAK, {"llm_api_tokens": "cle-du-dm"}],
                         ids=["keycloak", "direct-with-a-dm-key"])
def test_testing_another_service_without_a_saved_key_presents_no_token(
        tmp_path, network, monkeypatch, served):
    job = _under_a_dm(tmp_path, network, {"llm_base_urls": DM_LLM, **served},
                      access_token=make_jwt({"exp": 4102444800}))
    _click_test(monkeypatch, job, "https://ia.autre/v1")
    assert _presented(network, "ia.autre") == {None}


@pytest.mark.usefixtures("developer_version")
def test_testing_the_service_of_the_dm_presents_the_session(tmp_path, network, monkeypatch):
    session = make_jwt({"exp": 4102444800})
    job = _under_a_dm(tmp_path, network, {"llm_base_urls": DM_LLM, **KEYCLOAK},
                      llm_api_tokens="cle-utilisateur", access_token=session)
    _click_test(monkeypatch, job, before=network.sent.clear)
    assert _presented(network, "ia-du-dm.example") == {None, "Bearer " + session}


@pytest.mark.parametrize("next_answer", [
    {"llmToken": "", "llm_base_urls": "https://nouvelle-ia-du-dm.example/v1"}, {"llmToken": ""}],
    ids=["moved", "withdrawn"])
@pytest.mark.usefixtures("developer_version")
def test_the_address_the_dm_changes_while_settings_is_open_gets_no_saved_key(
        tmp_path, network, monkeypatch, next_answer):
    held = HeldAnswer()
    _under_a_dm(tmp_path, network, {"llmToken": "", "llm_base_urls": DM_LLM},
                then=next_answer, held=held, llm_api_tokens="cle-utilisateur")
    job = make_job(config_dir=str(tmp_path), background_refresh=True)

    def the_answer_lands():
        assert job.get_config("llm_base_urls", "") == DM_LLM
        held.set()
        network.settle()
        assert job.get_config("llm_base_urls", "") != DM_LLM

    _click_test(monkeypatch, job, before=the_answer_lands)
    assert _presented(network, "ia-du-dm.example") == {None}


def _signs_in(url):
    """Le navigateur d'un utilisateur déjà connecté à Keycloak : il revient
    aussitôt avec un code, par la boucle locale et non par le faux réseau."""
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    back = urllib.parse.urlsplit(query["redirect_uri"])
    connection = http.client.HTTPConnection("127.0.0.1", back.port, timeout=2)
    connection.request("GET", f"{back.path}?code=code-neuf&state={query['state']}")
    assert connection.getresponse().status == 200
    connection.close()
    return True


def _sign_in_during_a_renewal(tmp_path, network, monkeypatch, held, late, confirms=True,
                              written=None):
    """Une autre action renouvelle la session expirée, et Keycloak retient sa réponse,
    `late`, jusqu'à `held.set()` (sans `held`, elle arrive aussitôt) ; pendant ce temps
    l'utilisateur clique sur « Login SSO » puis confirme, ou annule. Avec `written`,
    le clic attend que le renouvellement écrive ses jetons. Rend l'action et ce que
    l'autre présente."""
    network.on("POST", TOKEN, hold=held, **late)
    network.on("POST", TOKEN, FRESH)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        callback = f"http://localhost:{probe.getsockname()[1]}/callback"
    job = _under_a_dm(tmp_path, network, {
        "llm_base_urls": DM_LLM, **KEYCLOAK, "keycloakClientId": "bureautique",
        "keycloak_redirect_uri": callback, "keycloak_allowed_redirect_uri": callback},
        access_token=make_jwt({"exp": 4102444800}), refresh_token="renouvellement-1")
    toolkit = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
    toolkit.createMessageBox.return_value.execute.return_value = 1 if confirms else 0
    waiting = []

    def the_session_expires():
        job.set_config("access_token", make_jwt({"exp": 1}))
        other = MainJobShell(make_job(config_dir=str(tmp_path)))
        thread = threading.Thread(target=lambda: waiting.append(
            other.build_chat_request([]).get_header("Authorization")), daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        while not network.requests("POST", TOKEN) and time.monotonic() < deadline:
            thread.join(0.01)
        if written:
            assert written.wait(2)

    with patch("webbrowser.open", side_effect=_signs_in):
        _click_test(monkeypatch, job, before=the_session_expires,
                    button=("btn_keycloak", "keycloak_login"))
    if held:
        held.set()
    network.settle()
    return job, waiting


@pytest.mark.parametrize("late", [
    {"body": {"access_token": "acces-ancien", "refresh_token": "renouvellement-ancien"}},
    {"status": 400, "body": {"error": "invalid_grant"}},
    {"status": 503}], ids=["renewed", "refused", "unavailable"])
def test_a_sign_in_wins_over_the_renewal_that_ends_after_it(tmp_path, network, monkeypatch, late):
    """Une autre action renouvelle l'ancienne session pendant que l'utilisateur en
    ouvre une neuve : la neuve reste, et cette action s'en sert."""
    held = HeldAnswer()
    job, waiting = _sign_in_during_a_renewal(tmp_path, network, monkeypatch, held, late)
    assert not held.timed_out, "la connexion a attendu le renouvellement"
    assert len(network.requests("POST", TOKEN)) == 2
    assert job.get_config("access_token", "") == FRESH["access_token"]
    assert job.get_config("refresh_token", "") == "renouvellement-neuf"
    assert waiting == ["Bearer " + FRESH["access_token"]]


def test_a_sign_in_made_while_the_old_session_is_written_keeps_the_new_one(
        tmp_path, network, monkeypatch):
    """L'utilisateur se connecte pendant que le renouvellement écrit ses jetons :
    ceux qui restent sont ceux de la session neuve."""
    written = threading.Event()

    class _SlowStore(credentials.MemoryStore):
        def set(self, name, value):
            if "renouvellement-ancien" in str(value):
                written.set()
                # Event.wait et non time.sleep : _click_test remplace time.sleep.
                threading.Event().wait(0.3)
            return super().set(name, value)

    credentials.use_store(_SlowStore())
    job, _ = _sign_in_during_a_renewal(
        tmp_path, network, monkeypatch, None,
        {"body": {"access_token": "acces-ancien", "refresh_token": "renouvellement-ancien"}},
        written=written)
    assert job.get_config("access_token", "") == FRESH["access_token"]
    assert job.get_config("refresh_token", "") == "renouvellement-neuf"


def test_a_sign_in_cancelled_during_a_renewal_gives_settings_back_at_once(
        tmp_path, network, monkeypatch):
    held = HeldAnswer()
    _sign_in_during_a_renewal(
        tmp_path, network, monkeypatch, held, {"status": 503}, confirms=False)
    assert not held.timed_out, "Paramètres a attendu le renouvellement"
    assert len(network.requests("POST", TOKEN)) == 1

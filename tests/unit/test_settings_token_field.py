"""La fenêtre Paramètres. Dans une version normale, elle montre l'état de la connexion,
celui qu'aurait l'assistant, et le modèle. Dans une version développeur ou sans DM,
elle montre aussi les champs du service d'IA : en mode DM, le champ « Token OWUI »
reste vide et les requêtes utilisent le llmToken minté par le DM ; hors DM, il affiche
la clé de l'utilisateur. « Login SSO » y ouvre une session neuve."""

import http.client
import json
import socket
import sys
import threading
import time
import urllib.parse
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.mirai import config_store, credentials, entrypoint
from src.mirai.core.shell_facade import MainJobShell
from src.mirai.i18n import t
from tests.stubs.fake_async_callback import FakeAsyncCallback
from tests.stubs.fake_network import HeldAnswer
from tests.stubs.fake_uno_window import FakeOffice
from tests.stubs.uno_stubs import (
    install,
    make_job,
    make_jwt,
    read_user_config,
    seed_user_config,
)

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


def _open_settings(monkeypatch, job, script):
    """Ouvre Paramètres dans une version où l'utilisateur règle son service d'IA ;
    `script(dialogue)` le joue jusqu'à la fermeture."""
    made = {"com.sun.star.awt.UnoControlDialog": lambda: _Dialog(script),
            "com.sun.star.awt.UnoControlDialogModel": _DialogModel}
    ctx = MagicMock()
    ctx.getServiceManager.return_value.createInstanceWithContext.side_effect = (
        lambda name, _ctx: made.get(name, MagicMock)())
    monkeypatch.setattr(entrypoint, "uno", MagicMock(getComponentContext=lambda: ctx))
    for module in ("awt.PosSize", "awt.PushButtonType", "util.MeasureUnit"):
        monkeypatch.setitem(sys.modules, "com.sun.star." + module, MagicMock())
    monkeypatch.setattr(entrypoint, "pump_events", lambda *args: None)
    # Une attente brève, pas nulle : les tâches de fond ont besoin du processeur.
    monkeypatch.setattr(entrypoint.time, "sleep", lambda seconds: threading.Event().wait(0.001))
    job.trigger("settings")


def _click(dialog, name, command):
    control = dialog.getControl(name)
    [listener] = control.listeners
    listener.actionPerformed(SimpleNamespace(Source=control, ActionCommand=command))


def _click_test(monkeypatch, job, address=None, before=None, key=None,
                button=("btn_test_token", "test_token")):
    """Ouvre Paramètres, saisit `address` et `key` à la place de ce qui est affiché
    et clique sur « Tester le jeton », ou sur `button` (nom, commande) ; `before`
    joue ce qui arrive pendant que la boîte est ouverte."""
    clicks = []

    def script(dialog):
        if before:
            before()
        if address:
            dialog.getControl("edit_endpoint").getModel().Text = address
        if key:
            dialog.getControl("edit_api_key").getModel().Text = key
        _click(dialog, *button)
        clicks.append(button)

    _open_settings(monkeypatch, job, script)
    # L'action retient ses erreurs : sans clic, le test ne montrerait rien.
    assert len(clicks) == 1


def _under_a_dm(tmp_path, network, served, then=(), held=None, **settings):
    """Un poste enrôlé qui vient de recevoir `served` du Device Management ; les
    réponses suivantes sont `then`, en vol jusqu'à `held.set()` s'il est donné. Une
    réponse `None` est une panne du DM."""
    network.on("GET", "/config/config.json", {"config": served})
    for answer in then:
        if answer is None:
            network.on("GET", "/config/config.json", status=503, hold=held)
        else:
            network.on("GET", "/config/config.json", {"config": answer}, hold=held)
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
SIGN_IN = ("btn_keycloak", "keycloak_login")
SESSION = make_jwt({"exp": 4102444800})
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
@pytest.mark.usefixtures("developer_version")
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
                then=[next_answer], held=held, llm_api_tokens="cle-utilisateur")
    job = make_job(config_dir=str(tmp_path), background_refresh=True)

    def the_answer_lands():
        assert job.get_config("llm_base_urls", "") == DM_LLM
        held.set()
        network.settle()
        assert job.get_config("llm_base_urls", "") != DM_LLM

    _click_test(monkeypatch, job, before=the_answer_lands)
    assert _presented(network, "ia-du-dm.example") == {None}


def _comes_back_with(answer):
    """Un navigateur que Keycloak renvoie aussitôt avec `answer`, par la boucle
    locale et non par le faux réseau."""
    def browser(url):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        back = urllib.parse.urlsplit(query["redirect_uri"])
        connection = http.client.HTTPConnection("127.0.0.1", back.port, timeout=2)
        connection.request("GET", f"{back.path}?{answer}&state={query['state']}")
        assert connection.getresponse().status == 200
        connection.close()
        return True
    return browser


_signs_in = _comes_back_with("code=code-neuf")


def _enrolled_with_a_session(tmp_path, network, confirms=True, then=(), held=None, **served):
    """Un poste enrôlé, connecté à Keycloak ; l'utilisateur confirme, ou non,
    l'ouverture du navigateur quand Paramètres la lui propose."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        callback = f"http://localhost:{probe.getsockname()[1]}/callback"
    served = {
        "llm_base_urls": DM_LLM, **KEYCLOAK, "keycloakClientId": "bureautique",
        "keycloak_redirect_uri": callback, "keycloak_allowed_redirect_uri": callback, **served}
    job = _under_a_dm(tmp_path, network, served, then=[{**served, **answer} for answer in then],
                      held=held, access_token=SESSION, refresh_token="renouvellement-1")
    toolkit = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
    toolkit.createMessageBox.return_value.execute.return_value = 1 if confirms else 0
    return job


def _session_kept(job):
    return job.get_config("access_token", ""), job.get_config("refresh_token", "")


def _message_boxes(job):
    """(titre, texte) des boîtes de dialogue que LibreOffice a ouvertes pour `job`."""
    toolkit = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
    return [(args[-2], args[-1]) for args, _ in toolkit.createMessageBox.call_args_list]


def _sign_in_during_a_renewal(tmp_path, network, monkeypatch, held, late, confirms=True,
                              written=None):
    """Une autre action renouvelle la session expirée, et Keycloak retient sa réponse,
    `late`, jusqu'à `held.set()` (sans `held`, elle arrive aussitôt) ; pendant ce temps
    l'utilisateur clique sur « Login SSO » puis confirme, ou annule. Avec `written`,
    le clic attend que le renouvellement écrive ses jetons. Rend l'action et ce que
    l'autre présente."""
    network.on("POST", TOKEN, hold=held, **late)
    network.on("POST", TOKEN, FRESH)
    job = _enrolled_with_a_session(tmp_path, network, confirms)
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
        _click_test(monkeypatch, job, before=the_session_expires, button=SIGN_IN)
    if held:
        held.set()
    network.settle()
    return job, waiting


@pytest.mark.parametrize("late", [
    {"body": {"access_token": "acces-ancien", "refresh_token": "renouvellement-ancien"}},
    {"status": 400, "body": {"error": "invalid_grant"}},
    {"status": 503}], ids=["renewed", "refused", "unavailable"])
@pytest.mark.usefixtures("developer_version")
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


@pytest.mark.usefixtures("developer_version")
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


@pytest.mark.usefixtures("developer_version")
def test_a_sign_in_cancelled_during_a_renewal_gives_settings_back_at_once(
        tmp_path, network, monkeypatch):
    held = HeldAnswer()
    _sign_in_during_a_renewal(
        tmp_path, network, monkeypatch, held, {"status": 503}, confirms=False)
    assert not held.timed_out, "Paramètres a attendu le renouvellement"
    assert len(network.requests("POST", TOKEN)) == 1


def _no_browser(job, later):
    shell = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
    shell.execute.side_effect = RuntimeError("no https handler")
    return lambda url: False


def _another_sign_in_waits(job, later):
    port = urllib.parse.urlsplit(job.get_config("keycloak_redirect_uri", "")).port
    # Gardé par le poste, donc ouvert jusqu'à la fin du test.
    job.other_sign_in = socket.create_server(("127.0.0.1", port))
    return lambda url: pytest.fail("aucune page ne s'ouvre")


def _user_never_comes_back(job, later):
    # Le délai court à partir de l'ouverture de la page.
    return lambda url: threading.Timer(0.1, later, [200]).start() or True


@pytest.mark.parametrize("browser, exchange", [
    (_user_never_comes_back, None),
    (_no_browser, None),
    (lambda *_: _comes_back_with("error=access_denied"), None),
    (lambda *_: _signs_in, {"status": 400, "body": {"error": "invalid_grant"}}),
    (lambda *_: _signs_in, {"error": OSError("réseau coupé")}),
], ids=["timed-out", "no-browser", "denied", "refused-code", "keycloak-silent"])
@pytest.mark.usefixtures("developer_version")
def test_a_sign_in_that_does_not_succeed_leaves_the_user_signed_in(
        tmp_path, network, monkeypatch, later, browser, exchange):
    if exchange:
        network.on("POST", TOKEN, **exchange)
    job = _enrolled_with_a_session(tmp_path, network)
    with patch("webbrowser.open", side_effect=browser(job, later)) as page:
        _click_test(monkeypatch, job, button=SIGN_IN)
    assert page.called
    assert _session_kept(job) == (SESSION, "renouvellement-1")


@pytest.mark.usefixtures("developer_version")
def test_a_user_who_declines_the_browser_stays_signed_in(tmp_path, network, monkeypatch):
    job = _enrolled_with_a_session(tmp_path, network, confirms=False)
    with patch("webbrowser.open") as page:
        _click_test(monkeypatch, job, button=SIGN_IN)
    assert not page.called
    assert _session_kept(job) == (SESSION, "renouvellement-1")


@pytest.mark.parametrize("answer, kept", [
    (FRESH, (FRESH["access_token"], "renouvellement-neuf")),
    ({"access_token": FRESH["access_token"]}, (FRESH["access_token"], "")),
], ids=["renewable", "without-renewal"])
def test_a_sign_in_replaces_the_whole_session(tmp_path, network, answer, kept):
    """Le jeton de renouvellement de l'ancienne session, peut-être celle d'un autre
    compte, ne survit pas à la nouvelle."""
    job = _with_an_ended_session(tmp_path, network, answer)
    with patch("webbrowser.open", side_effect=_signs_in):
        assert _situations(job, _signs_in_again) == [EXPIRED, CONNECTED]
    network.settle()
    assert _session_kept(job) == kept


CONNECTED = ("Connecté", "agent@ministere.example")
UNREACHABLE = ("Service IA injoignable", "Réessayez plus tard.")
REFUSED = ("Accès refusé par le service IA", "Contactez votre support.")
NO_SERVICE = ("Aucun service IA", "Aucun service IA n'est configuré pour ce poste.")
EXPIRED = ("Connexion expirée", "Reconnectez-vous pour utiliser l'assistant.")
SIGNED_IN = {"access_token": FRESH["access_token"], "refresh_token": "renouvellement-1"}
ENDED = {"access_token": make_jwt({"exp": 1}), "refresh_token": "renouvellement-1"}
REFUSED_BY_KEYCLOAK = {"status": 400, "body": {"error": "invalid_grant"}}


def _until(happened):
    # Event.wait et non time.sleep, que _open_settings remplace.
    deadline = time.monotonic() + 2
    while not happened() and time.monotonic() < deadline:
        threading.Event().wait(0.01)
    assert happened()


class _Status:
    """L'état de la connexion dans la fenêtre qui a des champs. `read()` joue la boucle
    d'événements de LibreOffice jusqu'à ce que la vérification ait conclu."""

    def __init__(self, job):
        self.loop, services = FakeAsyncCallback(), job.ctx.getServiceManager.return_value
        others = services.createInstanceWithContext.return_value
        services.createInstanceWithContext.side_effect = lambda name, *args: (
            self.loop if name == "com.sun.star.awt.AsyncCallback" else others)

    def now(self, dialog):
        return dialog.getControl("label_status_text").getModel().Label

    def read(self, dialog):
        deadline = time.monotonic() + 5
        while self.now(dialog) == "Vérification…" and time.monotonic() < deadline:
            threading.Event().wait(0.01)
            self.loop.drain()
        return self.now(dialog)


def _other_tasks_start_late(monkeypatch):
    """Un poste chargé : la vérification commence avant les tâches de fond lancées
    juste avant elle."""
    run = threading.Thread.run

    def late(thread):
        if thread.name != "mirai-connection":
            threading.Event().wait(0.1)
        run(thread)

    monkeypatch.setattr(threading.Thread, "run", late)


def _states(monkeypatch, job, *actions):
    """Les états qu'affiche la fenêtre qui a des champs, à son ouverture puis après
    chaque action."""
    status, seen = _Status(job), []

    def script(dialog):
        seen.append(status.read(dialog))
        for action in actions:
            action(dialog)
            seen.append(status.read(dialog))

    _open_settings(monkeypatch, job, script)
    assert len(seen) == 1 + len(actions)
    return seen


class _Window:
    """La fenêtre d'une version normale, ouverte sur LibreOffice. `read()` rend le badge
    et la phrase de la situation, une fois la boucle d'événements jouée jusqu'à ce
    qu'elle soit établie."""

    def __init__(self, job, document=None):
        self._job, self.office = job, FakeOffice(document_window=document)
        services = job.ctx.getServiceManager.return_value
        others = services.createInstanceWithContext.return_value
        self.office.toolkit.createMessageBox = others.createMessageBox
        services.createInstanceWithContext.side_effect = lambda name, ctx: (
            self.office.createInstanceWithContext(name, ctx)
            if self.office.offers(name) else others)
        services.createInstanceWithArgumentsAndContext.side_effect = (
            self.office.createInstanceWithArgumentsAndContext)

    def open(self, user):
        """Ouvre Paramètres ; `user(dialogue)` joue l'utilisateur jusqu'à la fermeture."""
        played = []
        self.office.user = lambda dialog: (user(dialog), played.append(dialog))
        self._job.trigger("settings")
        # L'action retient ses erreurs : une fenêtre absente passerait inaperçue.
        assert len(played) == 1

    def now(self, dialog):
        return self.says(dialog, "state"), self.says(dialog, "sentence")

    def says(self, dialog, name):
        control = dialog.getControl(name)
        return control.model.Label if control.visible else ""

    def read(self, dialog):
        deadline = time.monotonic() + 5
        while (self.now(dialog)[0] in ("Vérification…", "Connexion en cours…")
               and time.monotonic() < deadline):
            threading.Event().wait(0.01)
            self.office.loop.drain()
        return self.now(dialog)


def _situations(job, *actions):
    """Les situations que montre la fenêtre d'une version normale, à son ouverture puis
    après chaque action."""
    window, seen = _Window(job), []

    def user(dialog):
        seen.append(window.read(dialog))
        for action in actions:
            action(dialog)
            seen.append(window.read(dialog))

    window.open(user)
    return seen


def _signs_in_again(dialog):
    dialog.click("Se reconnecter")


def _reloads(dialog):
    dialog.click("Recharger la configuration")


def _with_an_ended_session(tmp_path, network, *answers, **served):
    """Un poste enrôlé dont Keycloak refuse de renouveler la session, puis répond
    `answers` à l'échange d'un code de connexion."""
    network.on("POST", TOKEN, **REFUSED_BY_KEYCLOAK)
    for answer in answers:
        network.on("POST", TOKEN, answer)
    job = _enrolled_with_a_session(tmp_path, network, **served)
    job.set_config("access_token", ENDED["access_token"])
    return job


def _poste(tmp_path, network, models=None, token=None, served=None, then=(), **settings):
    """Un poste dont le service d'IA répond `models`, ou publie ses modèles, et dont
    Keycloak répond `token` à un renouvellement. `then` sont les réponses suivantes du
    DM, comme pour `_under_a_dm`."""
    network.on("GET", "ia-du-dm.example/v1/models",
               **(models or {"body": {"data": [{"id": "modele"}]}}))
    if token:
        network.on("POST", TOKEN, **token)
    return _under_a_dm(tmp_path, network, {
        "llm_base_urls": DM_LLM, **KEYCLOAK} if served is None else served,
        then=then, **{**SIGNED_IN, **settings})


@pytest.mark.parametrize("answers, state", [
    ({}, CONNECTED),
    ({"models": {"status": 404}}, CONNECTED),
    ({"models": {"status": 500}}, UNREACHABLE),
    ({"models": {"error": OSError("réseau coupé")}}, UNREACHABLE),
    ({"models": {"status": 403}, "token": {"body": FRESH}}, REFUSED),
    ({"token": REFUSED_BY_KEYCLOAK, **ENDED}, EXPIRED),
    ({"token": REFUSED_BY_KEYCLOAK, **ENDED, "enrolled": False},
     ("Poste non connecté", "Connectez-vous pour utiliser l'assistant.")),
    ({"token": {"status": 503}, **ENDED},
     ("Service de connexion injoignable", "Réessayez plus tard.")),
    ({"token": {"body": FRESH}, **ENDED}, CONNECTED),
    ({"served": KEYCLOAK}, NO_SERVICE),
    ({"served": KEYCLOAK, "then": [None]}, UNREACHABLE),
], ids=["accepted", "no-list-of-models", "error-500", "no-answer", "refused", "session-ended",
        "never-enrolled", "keycloak-in-error", "session-renewed", "no-service",
        "dm-down-without-service"])
def test_settings_shows_what_the_assistant_would_get(tmp_path, network, answers, state):
    job = _poste(tmp_path, network, **answers)
    with patch("webbrowser.open") as page:
        assert _situations(job) == [state]
    assert not page.called


def test_a_normal_version_shows_no_setting_of_the_ai_service(tmp_path, network):
    """Ni champ, ni adresse, ni clé : seulement l'état, le modèle et les boutons."""
    job = _poste(tmp_path, network)
    window, seen = _Window(job), []

    def user(dialog):
        window.read(dialog)
        seen.extend(dialog.read())

    window.open(user)
    assert {kind for kind, _ in seen} == {"FixedText", "Button"}
    assert [text for _, text in seen] == [
        "État de la connexion", "Connecté", "agent@ministere.example", "Modèle", "modele",
        "Recharger la configuration", "Fermer"]


def test_the_window_stores_no_setting_of_the_ai_service(tmp_path, network):
    """Ouverte, rechargée puis fermée, elle laisse les réglages de l'utilisateur tels
    quels."""
    job = _poste(tmp_path, network)
    before = read_user_config(str(tmp_path))
    assert _situations(job, _reloads) == [CONNECTED, CONNECTED]
    network.settle()
    after = read_user_config(str(tmp_path))
    assert {key: after.get(key) for key in config_store.USER_SERVICE_KEYS} == {
        key: before.get(key) for key in config_store.USER_SERVICE_KEYS}


def test_settings_opens_centred_on_the_document(tmp_path, network):
    job = _poste(tmp_path, network)
    document = SimpleNamespace(
        getPosSize=lambda: SimpleNamespace(X=100, Y=50, Width=1520, Height=922))
    window = _Window(job, document=document)
    window.open(lambda dialog: window.read(dialog))
    assert window.office.dialog.position == (600, 250)


PUBLISHED = {"body": {"data": [
    {"id": "premier", "name": "Premier", "owned_by": "openai"},
    {"id": "second", "info": {"meta": {"description": "Pour la rédaction"}}}]}}


@pytest.mark.parametrize("served, name, described", [
    ("second", "second", "Pour la rédaction"),
    ("premier", "premier", ""),
    ("retire", "retire", ""),
    ("", "premier", ""),
], ids=["described", "without-a-description", "not-published", "first-of-the-list"])
def test_the_model_shown_is_the_one_the_assistant_uses(
        tmp_path, network, served, name, described):
    job = _poste(tmp_path, network, models=PUBLISHED, served={
        "llm_base_urls": DM_LLM, **KEYCLOAK, "llm_default_models": served})
    window, seen = _Window(job), []

    def user(dialog):
        window.read(dialog)
        seen.append((window.says(dialog, "model"), window.says(dialog, "description")))

    window.open(user)
    assert seen == [(name, described)]
    request = MainJobShell(job).build_chat_request([])
    assert json.loads(request.data)["model"] == name


@pytest.mark.parametrize("published", [
    ["premier", "second"], {"data": ["premier", "second"]}, {"models": ["premier", "second"]}],
    ids=["bare-list", "data", "models"])
def test_a_service_that_only_names_its_models_shows_the_one_the_assistant_uses(
        tmp_path, network, published):
    job = _poste(tmp_path, network, models={"body": published}, served={
        "llm_base_urls": DM_LLM, **KEYCLOAK, "llm_default_models": ""})
    window, seen = _Window(job), []

    def user(dialog):
        window.read(dialog)
        seen.append((window.says(dialog, "model"), window.says(dialog, "description")))

    window.open(user)
    assert seen == [("premier", "")]
    request = MainJobShell(job).build_chat_request([])
    assert json.loads(request.data)["model"] == "premier"


def _shell(job):
    """Le service par lequel LibreOffice ouvre une page."""
    return job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value


def test_the_window_answers_while_the_browser_starts(tmp_path, network):
    """Python attend parfois plusieurs secondes un navigateur qui démarre."""
    job, started = _with_an_ended_session(tmp_path, network, FRESH), threading.Event()
    window, waited = _Window(job), []

    def browser(url):
        waited.append(started.wait(2))
        return _signs_in(url)

    def user(dialog):
        window.read(dialog)
        _signs_in_again(dialog)
        _until(lambda: page.called)
        window.office.loop.drain()
        started.set()
        assert window.read(dialog) == CONNECTED

    with patch("webbrowser.open", side_effect=browser) as page:
        window.open(user)
    assert waited == [True]
    assert _message_boxes(job) == []


def test_libreoffice_opens_the_page_from_the_main_thread(tmp_path, network):
    job, threads = _with_an_ended_session(tmp_path, network, FRESH), []

    def opens(url, *_):
        threads.append(threading.current_thread())
        _signs_in(url)

    _shell(job).execute.side_effect = opens
    with patch("webbrowser.open", return_value=False):
        assert _situations(job, _signs_in_again) == [EXPIRED, CONNECTED]
    assert threads == [threading.main_thread()]


@pytest.mark.parametrize("browser, exchange, error", [
    (_user_never_comes_back, None, "settings.error_sign_in_timeout"),
    (_no_browser, None, "msg.no_browser"),
    (lambda *_: _comes_back_with("error=access_denied"), None, "settings.error_sign_in"),
    (lambda *_: _signs_in, {"status": 400, "body": {"error": "invalid_grant"}},
     "settings.error_sign_in"),
    (lambda *_: _signs_in, {"error": OSError("réseau coupé")}, "settings.error_sign_in"),
    (_another_sign_in_waits, None, "settings.error_sign_in_busy"),
], ids=["timed-out", "no-browser", "denied", "refused-code", "keycloak-silent",
        "already-under-way"])
def test_a_sign_in_that_fails_is_told_in_the_window_and_keeps_the_session(
        tmp_path, network, later, browser, exchange, error):
    job = _with_an_ended_session(tmp_path, network)
    if exchange:
        network.on("POST", TOKEN, **exchange)
    window, seen, before = _Window(job), [], []

    def user(dialog):
        window.read(dialog)
        before.extend(_session_kept(job))
        _signs_in_again(dialog)
        seen.extend([window.read(dialog), window.says(dialog, "error")])

    with patch("webbrowser.open", side_effect=browser(job, later)):
        window.open(user)
    assert seen == [EXPIRED, t(error)]
    assert _message_boxes(job) == []
    assert list(_session_kept(job)) == before


@pytest.mark.parametrize("served", [
    {"keycloakClientId": ""}, {"keycloak_allowed_redirect_uri": "http://localhost:1/autre"}],
    ids=["no-client-id", "other-redirect-uri"])
def test_a_keycloak_client_the_dm_describes_incompletely_opens_no_page(
        tmp_path, network, served):
    """Sans client complet, la fenêtre le dit : aucune page ne s'ouvre."""
    job = _with_an_ended_session(tmp_path, network, **served)
    window, seen = _Window(job), []

    def user(dialog):
        seen.append(window.read(dialog))
        _signs_in_again(dialog)
        seen.extend([window.read(dialog), window.says(dialog, "error")])

    with patch("webbrowser.open") as page:
        window.open(user)
    assert seen == [EXPIRED, EXPIRED, t("settings.error_sign_in")]
    assert not page.called
    assert _message_boxes(job) == []


def test_a_sign_in_cancelled_while_the_configuration_is_read_opens_no_page(
        tmp_path, network, later):
    """Une configuration reçue il y a longtemps est redemandée avant la connexion."""
    held = HeldAnswer()
    held.set()
    job = _with_an_ended_session(tmp_path, network, then=[{}], held=held)
    window = _Window(job)

    def user(dialog):
        window.read(dialog)
        later(3600)
        held.clear()
        network.sent.clear()
        _signs_in_again(dialog)
        _until(lambda: network.requests("GET", "/config"))
        dialog.click("Annuler")
        held.set()
        network.settle()
        window.office.loop.drain()
        assert window.now(dialog) == EXPIRED

    with patch("webbrowser.open") as page:
        window.open(user)
    assert not page.called
    assert not _shell(job).execute.called


def test_a_sign_in_cancelled_before_libreoffice_opens_the_page_opens_none(tmp_path, network):
    job = _with_an_ended_session(tmp_path, network)
    window = _Window(job)

    def user(dialog):
        window.read(dialog)
        _signs_in_again(dialog)
        _until(lambda: window.office.loop.queued)
        dialog.click("Annuler")
        window.office.loop.drain()
        network.settle()
        assert window.now(dialog) == EXPIRED

    with patch("webbrowser.open", return_value=False):
        window.open(user)
    assert not _shell(job).execute.called


@pytest.mark.parametrize("gives_up", [
    lambda dialog: dialog.click("Annuler"), lambda dialog: dialog.escape()],
    ids=["cancel", "close"])
def test_a_sign_in_given_up_keeps_the_session_and_frees_the_browser_port(
        tmp_path, network, gives_up):
    job, pages, before = _with_an_ended_session(tmp_path, network), [], []
    window = _Window(job)

    def user(dialog):
        window.read(dialog)
        before.extend(_session_kept(job))
        _signs_in_again(dialog)
        assert window.now(dialog) == ("Connexion en cours…", "Terminez-la dans votre navigateur.")
        _until(lambda: window.office.loop.drain() or pages)
        gives_up(dialog)

    with patch("webbrowser.open", side_effect=lambda url: pages.append(url) or True):
        window.open(user)
    network.settle()
    assert list(_session_kept(job)) == before
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(pages[0]).query))
    with socket.socket() as probe:
        assert probe.connect_ex(
            ("127.0.0.1", urllib.parse.urlsplit(query["redirect_uri"]).port)) != 0


@pytest.mark.parametrize("gives_up", [
    lambda dialog: dialog.click("Annuler"), lambda dialog: dialog.escape()],
    ids=["cancel", "close"])
def test_a_sign_in_given_up_while_keycloak_answers_keeps_the_session(
        tmp_path, network, gives_up):
    """L'utilisateur est revenu du navigateur, et Keycloak tarde à donner les jetons."""
    held, before = HeldAnswer(), []
    job = _with_an_ended_session(tmp_path, network)
    network.on("POST", TOKEN, FRESH, hold=held)
    window = _Window(job)

    def user(dialog):
        window.read(dialog)
        before.extend(_session_kept(job))
        asked = len(network.requests("POST", TOKEN))
        _signs_in_again(dialog)
        _until(lambda: window.office.loop.drain()
               or len(network.requests("POST", TOKEN)) > asked)
        gives_up(dialog)
        if not dialog.closed:
            held.set()
            network.settle()
            window.office.loop.drain()
            assert window.now(dialog) == EXPIRED

    with patch("webbrowser.open", side_effect=_signs_in):
        window.open(user)
    held.set()
    network.settle()
    assert list(_session_kept(job)) == before
    assert not network.requests("POST", "/enroll")


def test_a_sign_in_waits_for_the_one_given_up_by_closing_settings(tmp_path, network):
    """Un navigateur qui démarre retient Python, et avec lui le port du retour."""
    job, started = _with_an_ended_session(tmp_path, network, FRESH), threading.Event()
    window, pages = _Window(job), []

    def browser(url):
        pages.append(url)
        return _signs_in(url) if len(pages) > 1 else started.wait(2)

    def gives_up(dialog):
        window.read(dialog)
        _signs_in_again(dialog)
        _until(lambda: window.office.loop.drain() or pages)
        dialog.escape()

    def comes_back(dialog):
        assert window.read(dialog) == EXPIRED
        _signs_in_again(dialog)
        threading.Timer(0.1, started.set).start()
        assert window.read(dialog) == CONNECTED
        assert not window.says(dialog, "error")

    with patch("webbrowser.open", side_effect=browser):
        window.open(gives_up)
        window.open(comes_back)
    network.settle()
    assert len(pages) == 2


def test_settings_opens_before_the_services_answer(tmp_path, network):
    held = HeldAnswer()
    job = _poste(tmp_path, network, models={"body": {"data": []}, "hold": held})
    network.sent.clear()
    window, seen = _Window(job), []

    def user(dialog):
        seen.append(window.now(dialog))
        held.set()
        seen.append(window.read(dialog))

    window.open(user)
    assert seen == [("Vérification…", ""), CONNECTED]
    assert not held.timed_out
    assert not [sent for sent in network.sent if sent.on_main_thread]


def test_closing_settings_ends_the_check(tmp_path, network):
    """Le résultat d'une fenêtre fermée n'intéresse plus personne : rien n'est réparé
    ni redemandé pour elle."""
    held = HeldAnswer()
    job = _poste(tmp_path, network, models={"status": 500, "hold": held})
    window = _Window(job)
    window.open(lambda dialog: _until(lambda: len(network.requests("GET", "/models")) == 1))
    sent = len(network.sent)
    held.set()
    network.settle()
    window.office.loop.drain()
    assert window.now(window.office.dialog) == ("Vérification…", "")
    assert len(network.sent) == sent


def test_a_session_the_service_no_longer_accepts_is_renewed(tmp_path, network):
    renewed = make_jwt({"email": "agent@ministere.example", "exp": 4102444801})
    job = _poste(tmp_path, network, models={"status": 401},
                 token={"body": {"access_token": renewed}})
    network.on("GET", "ia-du-dm.example/v1/models", {"data": []})
    assert _situations(job) == [CONNECTED]
    assert network.requests("GET", "/models")[-1].header("Authorization") == "Bearer " + renewed
    assert _session_kept(job) == (renewed, "renouvellement-1")


def test_a_session_ended_by_keycloak_asks_to_sign_in_at_every_opening(tmp_path, network):
    """Le jeton d'accès paraît encore valable par sa date : seul le service d'IA dit
    qu'il ne l'est plus, et se reconnecter est le remède."""
    job = _poste(tmp_path, network, models={"status": 401}, token=REFUSED_BY_KEYCLOAK)
    assert _situations(job) == [EXPIRED]
    assert _situations(job) == [EXPIRED]


@pytest.mark.parametrize("next_served", [
    {"llm_base_urls": DM_LLM, **KEYCLOAK, "keycloakIssuerUrl": "https://nouveau-sso.example"},
    {"llm_base_urls": DM_LLM, **dict.fromkeys(KEYCLOAK, "")}], ids=["moved", "withdrawn"])
def test_a_change_of_keycloak_is_learnt_before_an_error_is_shown(
        tmp_path, network, next_served):
    network.on("POST", "nouveau-sso.example", FRESH)
    network.on("GET", "/models", {"data": []})
    network.on("POST", "https://sso.example", status=503)
    job = _under_a_dm(tmp_path, network, {"llm_base_urls": DM_LLM, **KEYCLOAK},
                      then=[next_served], **ENDED)
    [(badge, _)] = _situations(job)
    assert badge == "Connecté"


@pytest.mark.parametrize("change", [
    {"keycloakClientId": "nouveau"}, {"keycloak_client_secret": "secret-corrige"}],
    ids=["client", "secret"])
def test_a_change_of_keycloak_client_is_learnt_before_an_error_is_shown(
        tmp_path, network, change):
    network.on("POST", TOKEN, status=401, body={"error": "invalid_client"})
    network.on("POST", TOKEN, FRESH)
    served = {"llm_base_urls": DM_LLM, **KEYCLOAK, "keycloakClientId": "ancien"}
    job = _under_a_dm(tmp_path, network, served, then=[{**served, **change}], **ENDED)
    assert _situations(job) == [CONNECTED]
    [new_value] = change.values()
    assert new_value in network.requests("POST", TOKEN)[-1].body.decode()


def test_reloading_the_configuration_checks_the_connection_again(tmp_path, network):
    job = _poste(tmp_path, network, served=KEYCLOAK)

    def the_dm_gets_a_service(dialog):
        network.on("GET", "/config/config.json", {"config": {"llm_base_urls": DM_LLM, **KEYCLOAK}})
        _reloads(dialog)

    assert _situations(job, the_dm_gets_a_service) == [NO_SERVICE, CONNECTED]


def test_a_reload_the_dm_cannot_answer_keeps_the_view_and_says_so(tmp_path, network):
    job = _poste(tmp_path, network, then=[None])
    window, seen = _Window(job), []

    def user(dialog):
        seen.append(window.read(dialog))
        _reloads(dialog)
        seen.extend([window.read(dialog), window.says(dialog, "error")])

    window.open(user)
    assert seen == [CONNECTED, CONNECTED, t("settings.error_reload")]


def test_the_check_waits_for_the_configuration_on_its_way(tmp_path, network):
    held = HeldAnswer()
    network.on("GET", "/config/config.json", {
        "config": {"llm_base_urls": DM_LLM, **KEYCLOAK}}, hold=held)
    network.on("GET", "/models", {"data": []})
    seed_user_config(str(tmp_path), {
        "enabled": True, "bootstrap_urls": ["https://dm.example"], "telemetryEnabled": False,
        "enrolled": True, **SIGNED_IN})
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    window, seen = _Window(job), []

    def user(dialog):
        held.set()
        seen.append(window.read(dialog))

    window.open(user)
    assert seen == [CONNECTED]
    assert len(network.requests("GET", "/config/config.json")) == 1


@pytest.mark.usefixtures("developer_version")
def test_a_sign_in_that_fails_leaves_settings_connected(tmp_path, network, monkeypatch):
    network.on("GET", "/models", {"data": [{"id": "modele"}]})
    job = _enrolled_with_a_session(tmp_path, network)
    with patch("webbrowser.open", side_effect=_comes_back_with("error=access_denied")):
        assert _states(monkeypatch, job, lambda dialog: _click(dialog, *SIGN_IN)) == [
            "Connecté", "Connecté"]


@pytest.mark.parametrize("answer", [FRESH, {"access_token": FRESH["access_token"]}],
                         ids=["renewable", "without-renewal"])
def test_a_user_the_service_refuses_right_after_signing_in_is_sent_to_support(
        tmp_path, network, answer):
    network.on("GET", "ia-du-dm.example/v1/models", status=403)
    job = _with_an_ended_session(tmp_path, network, answer)
    with patch("webbrowser.open", side_effect=_signs_in):
        assert _situations(job, _signs_in_again) == [EXPIRED, REFUSED]


def _types(address, key=""):
    def action(dialog):
        dialog.getControl("edit_endpoint").getModel().Text = address
        dialog.getControl("edit_api_key").getModel().Text = key
        _click(dialog, "btn_test_token", "test_token")
    return action


@pytest.mark.usefixtures("developer_version")
def test_a_developer_version_checks_the_address_and_key_typed(tmp_path, network, monkeypatch):
    """Son propre service ne demande pas de session Keycloak."""
    network.on("GET", "ia.utilisateur", status=401)
    job = _poste(tmp_path, network, **ENDED,
                 token=REFUSED_BY_KEYCLOAK)
    assert _states(monkeypatch, job, _types("https://ia.utilisateur/v1", "cle-saisie"),
                   _types(DM_LLM, "cle-saisie")) == [
        "Connexion expirée", "Accès refusé par le service IA. Contactez votre support.",
        "Connexion expirée"]
    assert "Bearer cle-saisie" in _presented(network, "ia.utilisateur")


@pytest.mark.usefixtures("developer_version")
def test_reloading_the_configuration_checks_the_connection_again_in_a_developer_version(
        tmp_path, network, monkeypatch):
    network.on("GET", "127.0.0.1:5000", error=OSError("aucun service"))
    job = _poste(tmp_path, network, served=KEYCLOAK,
                 then=[{"llm_base_urls": DM_LLM, **KEYCLOAK}])

    def reload(dialog):
        _click(dialog, "btn_reload_config", "reload_config")

    assert _states(monkeypatch, job, reload) == [
        "Service IA injoignable. Réessayez plus tard.",
        "Connecté (agent@ministere.example)"]


@pytest.mark.parametrize("models", [
    {"status": 401}, {"status": 403}, {"error": OSError("réseau coupé")}],
    ids=["refused", "forbidden", "no-answer"])
@pytest.mark.usefixtures("developer_version")
def test_refreshing_a_key_the_service_does_not_accept_keeps_the_saved_settings(
        tmp_path, network, monkeypatch, models):
    network.on("GET", "ia.enregistre/v1/models", {"data": [{"id": "modele"}]})
    network.on("GET", "ia.utilisateur/v1/health", {})
    network.on("GET", "ia.utilisateur/v1/models", **models)
    seed_user_config(str(tmp_path), {
        "enabled": False, "telemetryEnabled": False,
        "llm_base_urls": "https://ia.enregistre/v1", "llm_api_tokens": "ancienne"})
    job = make_job(config_dir=str(tmp_path))
    _click_test(monkeypatch, job, "https://ia.utilisateur/v1", key="cle-saisie")
    assert _message_boxes(job) == [(t("settings.models_failed_title"), t("settings.token_invalid"))]
    assert job.get_config("llm_api_tokens", "") == "ancienne"
    assert job.get_config("llm_base_urls", "") == "https://ia.enregistre/v1"


def test_a_version_without_device_management_checks_the_users_service(
        tmp_path, network, monkeypatch):
    network.on("GET", "/health", {})
    network.on("GET", "/models", {"data": [{"id": "modele"}]})
    seed_user_config(str(tmp_path), {
        "enabled": False, "llm_base_urls": "https://ia.utilisateur/v1",
        "llm_api_tokens": "cle-utilisateur", "telemetryEnabled": False})
    assert _states(monkeypatch, make_job(config_dir=str(tmp_path))) == ["Connecté"]
    assert _presented(network, "ia.utilisateur") == {"Bearer cle-utilisateur"}


def test_a_version_without_device_management_checks_the_address_and_key_typed(
        tmp_path, network, monkeypatch):
    network.on("GET", "ia.enregistre/v1/models", {"data": [{"id": "modele"}]})
    network.on("GET", "ia.utilisateur/v1/health", {})
    network.on("GET", "ia.utilisateur/v1/models", status=500)
    seed_user_config(str(tmp_path), {
        "enabled": False, "llm_base_urls": "https://ia.enregistre/v1",
        "llm_api_tokens": "cle-enregistree", "telemetryEnabled": False})
    job = make_job(config_dir=str(tmp_path))
    assert _states(monkeypatch, job, _types("https://ia.utilisateur/v1", "cle-saisie")) == [
        "Connecté", "Service IA injoignable. Réessayez plus tard."]
    assert [sent.header("Authorization") for sent in network.requests("GET", "ia.utilisateur/v1/models")
            if not sent.on_main_thread] == ["Bearer cle-saisie"]


def test_a_version_without_device_management_forgets_the_session_of_the_former_one(
        tmp_path, network, monkeypatch):
    """L'instantané d'un ancien DM reste sur le poste : son Keycloak ne compte plus."""
    _poste(tmp_path, network, **ENDED)
    before = len(network.requests("GET", "/config/config.json"))
    seed_user_config(str(tmp_path), {"enabled": False, "telemetryEnabled": False})
    assert _states(monkeypatch, make_job(config_dir=str(tmp_path))) == ["Connecté"]
    assert len(network.requests("GET", "/config/config.json")) == before
    assert network.requests("POST", TOKEN) == []


PROXY = {"llm_base_urls": "https://dm.example/llm/v1", **KEYCLOAK}


def _behind_the_proxy_of_the_dm(tmp_path, network, *tokens, held=None, **pair):
    """Un poste connecté à Keycloak dont le DM émet le jeton du service d'IA : un de
    `tokens` par réponse, None pour une panne du DM. La deuxième reste en vol jusqu'à
    `held.set()`. `pair` remplace des réglages de la paire d'enrôlement du poste."""
    return _served_by_the_dm(tmp_path, network, *(
        None if token is None else {**PROXY, "llmToken": token} for token in tokens),
        held=held, **pair)


def _served_by_the_dm(tmp_path, network, *answers, held=None, **pair):
    for position, answer in enumerate(answers):
        answer = {"status": 503} if answer is None else {"body": {"config": answer}}
        network.on("GET", "/config/config.json", **answer, hold=held if position == 1 else None)
    network.on("POST", "/enroll", {"relayClientId": "poste-2", "relayClientKey": "cle-2",
                                   "relayKeyExpiresAt": 4102444800})
    seed_user_config(str(tmp_path), {
        "enabled": True, "bootstrap_urls": ["https://dm.example"], "telemetryEnabled": False,
        "enrolled": True, "relay_client_id": "poste-1", "relay_client_key": "cle-1",
        "relay_dm_base": "https://dm.example", "relay_key_expires_at": 4102444800,
        **SIGNED_IN, **pair})
    job = make_job(config_dir=str(tmp_path))
    MainJobShell(job).build_chat_request([])
    return job


def _presented_to_the_proxy(network):
    return {sent.header("Authorization") for sent in network.requests("GET", "/llm/v1/models")}


def test_an_expired_token_of_the_dm_is_renewed_before_an_error_is_shown(tmp_path, network):
    network.on("GET", "/llm/v1/models", status=401)
    network.on("GET", "/llm/v1/models", {"data": []})
    job = _behind_the_proxy_of_the_dm(tmp_path, network, "jeton-un", "jeton-deux")
    assert _situations(job) == [CONNECTED]
    assert network.requests("GET", "/llm/v1/models")[-1].header("Authorization") == (
        "Bearer jeton-deux")
    assert network.requests("POST", "/enroll") == []


def test_a_workstation_whose_pair_was_revoked_enrolls_again_once(tmp_path, network):
    """Le DM n'émet plus de jeton pour la paire du poste : l'enrôlement que la
    réponse déclenche et la vérification n'en font qu'un."""
    network.on("GET", "/llm/v1/models", {"data": []})
    job = _behind_the_proxy_of_the_dm(tmp_path, network, "", "", "jeton-de-la-paire-2")
    assert _situations(job) == [CONNECTED]
    network.settle()
    assert len(network.requests("POST", "/enroll")) == 1
    assert job.get_config("relay_client_id", "") == "poste-2"
    # Sans jeton, le refus serait certain : le service n'est demandé qu'une fois le
    # poste enrôlé.
    assert _presented_to_the_proxy(network) == {"Bearer jeton-de-la-paire-2"}


@pytest.mark.parametrize("pair", [{}, {"relay_key_expires_at": 1}], ids=["revoked", "expired"])
def test_a_pair_the_dm_no_longer_honours_is_replaced_after_a_failed_enrollment(
        tmp_path, network, pair):
    """Le premier enrôlement échoue et la paire du poste n'a plus de jeton : la
    vérification en lance un second, et ne demande le service qu'avec le jeton de la
    paire neuve."""
    network.on("POST", "/enroll", status=503)
    network.on("GET", "/llm/v1/models", {"data": []})
    job = _behind_the_proxy_of_the_dm(tmp_path, network, "", "", "jeton-de-la-paire-2", **pair)
    network.settle()
    assert _situations(job) == [CONNECTED]
    network.settle()
    assert len(network.requests("POST", "/enroll")) == 2
    assert job.get_config("relay_client_id", "") == "poste-2"
    assert _presented_to_the_proxy(network) == {"Bearer jeton-de-la-paire-2"}


def test_a_failed_enrollment_is_not_a_refused_access(tmp_path, network):
    """Sans jeton, le refus du service ne dit rien des droits de l'utilisateur."""
    network.on("POST", "/enroll", status=503)
    network.on("GET", "/llm/v1/models", status=401)
    job = _behind_the_proxy_of_the_dm(tmp_path, network, "")
    assert _situations(job) == [UNREACHABLE]


def test_a_token_the_dm_could_not_renew_is_not_a_refused_access(tmp_path, network):
    network.on("GET", "/llm/v1/models", status=401)
    job = _behind_the_proxy_of_the_dm(tmp_path, network, "jeton-un", None)
    assert _situations(job) == [UNREACHABLE]


# Un DM qui donne la clé du service d'IA au lieu de relayer les demandes : il la retire
# de sa réponse, et le dit, à un poste dont il n'honore pas la paire d'enrôlement.
FIXED_KEY = {"llm_base_urls": DM_LLM, **KEYCLOAK, "llm_api_tokens": "cle-du-dm"}
KEY_WITHHELD = {**FIXED_KEY, "llm_api_tokens": "", "_auth_notice": "authentification requise"}


def test_a_workstation_whose_fixed_key_is_withheld_is_enrolled_again(tmp_path, network):
    network.on("POST", "/enroll", status=503)
    network.on("POST", TOKEN, FRESH)
    network.on("GET", "ia-du-dm.example/v1/models", status=401)
    network.on("GET", "ia-du-dm.example/v1/models", {"data": []})
    job = _served_by_the_dm(tmp_path, network, KEY_WITHHELD, KEY_WITHHELD, FIXED_KEY)
    network.settle()
    assert _situations(job) == [CONNECTED]
    assert len(network.requests("POST", "/enroll")) == 2
    assert network.requests("GET", "/models")[-1].header("Authorization") == "Bearer cle-du-dm"


def test_a_session_the_service_accepts_needs_no_enrollment(tmp_path, network):
    """Le DM retient un autre secret, la clé de télémétrie par exemple : l'assistant
    marche avec la session, l'état ne touche pas à l'enrôlement."""
    network.on("POST", "/enroll", status=503)
    network.on("GET", "/models", {"data": []})
    job = _served_by_the_dm(tmp_path, network, KEY_WITHHELD)
    network.settle()
    assert _situations(job) == [CONNECTED]
    network.settle()
    assert len(network.requests("POST", "/enroll")) == 1


def test_a_fixed_key_forgotten_while_the_dm_is_down_is_not_a_refused_access(tmp_path, network):
    """LibreOffice redémarré pendant une panne du DM : la clé, gardée en mémoire
    seulement, est perdue, et la session présentée à sa place est refusée."""
    network.on("GET", "/models", status=401)
    network.on("POST", TOKEN, FRESH)
    _served_by_the_dm(tmp_path, network, FIXED_KEY, None)
    credentials.forget(credentials.DM_LLM_TOKEN)
    assert _situations(make_job(config_dir=str(tmp_path))) == [UNREACHABLE]


def test_a_fixed_key_refused_while_the_dm_is_down_is_not_a_refused_access(tmp_path, network):
    """Le DM en panne a pu changer la clé."""
    network.on("GET", "/models", status=401)
    network.on("POST", TOKEN, FRESH)
    job = _served_by_the_dm(tmp_path, network, FIXED_KEY, None)
    assert _situations(job) == [UNREACHABLE]
    assert network.requests("GET", "/models")[-1].header("Authorization") == "Bearer cle-du-dm"


def test_a_fixed_key_the_dm_confirms_and_the_service_refuses_is_a_refused_access(tmp_path, network):
    network.on("GET", "/models", status=401)
    network.on("POST", TOKEN, FRESH)
    job = _served_by_the_dm(tmp_path, network, FIXED_KEY)
    assert _situations(job) == [REFUSED]


def test_a_repair_waits_for_the_configuration_already_asked_for(tmp_path, network, monkeypatch):
    held = HeldAnswer()
    network.on("GET", "/llm/v1/models", status=401)
    network.on("GET", "/llm/v1/models", {"data": []})
    _behind_the_proxy_of_the_dm(
        tmp_path, network, "jeton-un", "jeton-un", "jeton-deux", held=held)
    _other_tasks_start_late(monkeypatch)
    job = make_job(config_dir=str(tmp_path), background_refresh=True)
    window, seen = _Window(job), []

    def user(dialog):
        _until(lambda: len(network.requests("GET", "/llm/v1/models")) == 1)
        threading.Event().wait(0.1)
        held.set()
        seen.append(window.read(dialog))

    window.open(user)
    assert seen == [CONNECTED]
    assert not held.timed_out
    assert network.requests("GET", "/llm/v1/models")[-1].header("Authorization") == (
        "Bearer jeton-deux")


def test_the_configuration_can_be_reloaded_while_the_state_is_checked(tmp_path, network):
    """La vérification redemande elle aussi la configuration après une erreur."""
    held = HeldAnswer()
    network.on("GET", "/llm/v1/models", status=500)
    network.on("GET", "/llm/v1/models", {"data": [{"id": "modele"}]})
    job = _behind_the_proxy_of_the_dm(
        tmp_path, network, "jeton-un", "jeton-deux", "jeton-trois", held=held)
    window, seen = _Window(job), []

    def user(dialog):
        _until(lambda: len(network.requests("GET", "/config/config.json")) == 2)
        seen.append(window.now(dialog))
        threading.Timer(0.1, held.set).start()
        _reloads(dialog)
        seen.append(window.read(dialog))
        seen.append(window.says(dialog, "error"))

    window.open(user)
    assert seen == [("Vérification…", ""), CONNECTED, ""]


def test_after_a_sign_in_the_check_waits_for_the_enrollment_it_starts(
        tmp_path, network, monkeypatch):
    held = HeldAnswer()
    network.on("POST", "/enroll", {"relayClientId": "poste-2", "relayClientKey": "cle-2",
                                   "relayKeyExpiresAt": 4102444800}, hold=held)
    job = _with_an_ended_session(
        tmp_path, network, FRESH, **PROXY, llmToken="", then=[{}, {"llmToken": "jeton-deux"}])
    network.settle()
    job.set_config("relay_client_key", "")
    _other_tasks_start_late(monkeypatch)
    window, seen, before = _Window(job), [], []

    def user(dialog):
        seen.append(window.read(dialog))
        before.extend(network.requests("GET", "/config/config.json"))
        _signs_in_again(dialog)
        threading.Timer(0.3, held.set).start()
        seen.append(window.read(dialog))

    with patch("webbrowser.open", side_effect=_signs_in):
        window.open(user)
    network.settle()
    assert seen == [EXPIRED, CONNECTED]
    assert len(network.requests("POST", "/enroll")) == 1
    assert len(network.requests("GET", "/config/config.json")) == len(before) + 1

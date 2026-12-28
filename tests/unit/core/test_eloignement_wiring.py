"""Câblage Éloignement : interrupteur, transport du relais, présentation des dossiers."""

import http.server
import io
import json
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from src.mirai.core import entry
from src.mirai.core.shell_facade import (
    MainJobShell,
    build_tools_request,
    feature_from,
    refused_redirect,
)
from src.mirai.ui import eloignement as ui
from tests.stubs.fake_eloignement import FakeEloignementShell


@pytest.mark.parametrize("features,config,expected", [
    ({"eloignement": True}, None, True),
    ({"eloignement": "true"}, True, False),     # strictement True côté DM
    ({"eloignement": False}, True, False),      # le DM l'emporte
    ({"autre": True}, None, False),             # le DM a répondu, sans la clé
    ({"autre": True}, True, True),              # repli sur la configuration
    ({}, None, None),                           # pas encore de réponse du DM
    (None, "on", True),
])
def test_feature_switch(features, config, expected):
    assert feature_from(features, "eloignement", config) is expected


def test_relay_request_carries_the_pair_and_the_agent_token_only():
    request = build_tools_request(
        "https://dm.exemple/tools/v1/", "post", "eloignement/v1/dossiers/12/actes", b"{}",
        {"Content-Type": "application/json"},
        {"X-Relay-Client": "c", "X-Relay-Key": "k"}, "jeton")
    assert request.full_url == "https://dm.exemple/tools/v1/eloignement/v1/dossiers/12/actes"
    assert request.get_method() == "POST"
    headers = {k.lower(): v for k, v in request.header_items()}
    assert headers["x-user-authorization"] == "Bearer jeton"
    assert headers["x-relay-client"] == "c"
    assert "authorization" not in headers


def test_discovery_url_is_the_endpoint_itself():
    request = build_tools_request("https://dm.exemple/tools/v1", "GET", "", None, {}, {}, "t")
    assert request.full_url == "https://dm.exemple/tools/v1"


@pytest.mark.parametrize("endpoint,error", [
    ("", RuntimeError),
    ("http://dm.exemple/tools/v1", RuntimeError),
])
def test_relay_request_refusals(endpoint, error):
    with pytest.raises(error):
        build_tools_request(endpoint, "GET", "", None, {}, {}, "t")


def test_relay_request_without_session_is_refused():
    with pytest.raises(PermissionError):
        build_tools_request("https://dm.exemple/tools/v1", "GET", "", None, {}, {}, "")


def test_local_relay_may_use_http():
    request = build_tools_request("http://localhost:8089/tools/v1", "GET", "x", None, {}, {}, "t")
    assert request.full_url == "http://localhost:8089/tools/v1/x"


def test_job_event_model_is_read_from_the_environment():
    model = object()
    args = (SimpleNamespace(Name="Config", Value=()),
            SimpleNamespace(Name="Environment", Value=(
                SimpleNamespace(Name="EventName", Value="onLoad"),
                SimpleNamespace(Name="Model", Value=model))))
    assert entry._job_model(args) is model
    assert entry._job_model(()) is None


def test_switch_off_means_no_effect_at_document_load():
    config = {"eloignement_enabled": False}
    job = SimpleNamespace(get_config=lambda key, default=None: config.get(key, default),
                          _log=lambda _m: None)
    model = SimpleNamespace()   # aucune méthode : la moindre lecture échouerait
    args = (SimpleNamespace(Name="Environment",
                            Value=(SimpleNamespace(Name="Model", Value=model),)),)
    assert entry.eloignement_on_load(job, args) is False


def test_command_with_switch_off_does_nothing():
    job = SimpleNamespace(get_config=lambda key, default=None: default, _log=lambda _m: None)
    assert entry.open_eloignement(job, None) is None


def _unaware_job():
    """Le MainJob d'une action, avant que sa configuration soit arrivée."""
    return SimpleNamespace(get_config=lambda key, default=None: default,
                           _features_cache={}, _log=lambda _m: None)


@pytest.mark.parametrize("known, opens", [(True, True), (False, False), (None, False)])
def test_a_command_follows_the_switch_the_process_already_knows(monkeypatch, known, opens):
    """L'action n'attend pas le Device Management : la session du processus
    sait déjà si Éloignement est allumé."""
    opened = []
    monkeypatch.setattr(ui, "known_switch", lambda: known)
    monkeypatch.setattr(ui, "open_eloignement",
                        lambda _shell, _model, action: opened.append(action))
    entry.open_eloignement(_unaware_job(), None)
    assert opened == (["Eloignement"] if opens else [])


def test_the_process_knows_the_switch_from_the_shell_that_watches_documents(monkeypatch):
    """Sans écoute des documents, le processus ne sait rien ; ensuite il lit
    ce que lit le menu, y compris après une bascule à chaud."""
    monkeypatch.setattr(ui, "_watching", [None])
    assert ui.known_switch() is None
    shell = FakeEloignementShell()
    ui._watching[0] = SimpleNamespace(shell=shell)
    assert ui.known_switch() is True
    shell.enabled = False
    assert ui.known_switch() is False


DOSSIER = {
    "id": 12, "statut": "actif", "statut_detaille": "en_instruction",
    "mesure_envisagee": "OQTF",
    "identite": {"nom": "Koffi", "prenom": "Marc", "date_naissance": "1992-04-17",
                 "numero_etranger": "0123456789", "nationalite": "ivoirienne"},
}


def test_result_line_matches_the_mail_plugin_wording():
    assert ui.resume_line(DOSSIER) == ("KOFFI Marc · né(e) le 17/04/1992 · n° étranger 0123456789"
                                       " · OQTF · en instruction · dossier n° 12")


def test_header_lets_the_agent_check_it_is_the_right_dossier():
    text = ui.header_text(DOSSIER)
    assert "Dossier n° 12 — en instruction" in text
    assert "Né(e) le 17/04/1992" in text and "Nationalité : ivoirienne" in text
    assert "Mesure envisagée : OQTF" in text


@pytest.mark.parametrize("change,reason", [
    ({"statut_detaille": "archive"}, ui.ARCHIVED),
    ({"statut": "brouillon", "statut_detaille": "brouillon"}, ui.DRAFT),
    ({}, ""),
])
def test_drafts_and_archived_dossiers_cannot_receive_an_act(change, reason):
    assert ui.blocked_reason({**DOSSIER, **change}) == reason


def test_unknown_identity_is_said():
    assert ui.resume_line({"id": 3, "statut": "actif"}).startswith("identité non renseignée")


def test_a_hand_edited_passage_is_shown_but_never_offered_for_replacement():
    labels = {"etranger.prenom": "Prénom", "etranger.nationalite": "Nationalité"}
    by_dossier = {"balise": "etranger.prenom", "bookmark": "m1", "current": "Karim",
                  "new": "Karima", "modified_by_hand": False}
    by_hand = {"balise": "etranger.nationalite", "bookmark": "m2", "current": "J",
               "new": "marocain", "modified_by_hand": True}
    assert ui.change_line(by_dossier, labels) == "Prénom : « Karim » → « Karima »"
    line = ui.change_line(by_hand, labels)
    assert "non remplacé" in line and "« J »" not in line   # l'étendue retouchée n'est pas sûre


def test_a_value_empty_at_generation_is_reported_with_its_own_wording():
    appeared = {"balise": "etranger.accord_sexe", "bookmark": "", "current": "", "new": "e",
                "modified_by_hand": True}
    line = ui.change_line(appeared, {"etranger.accord_sexe": "Accord"})
    assert line == "Accord : vide à la génération, à reporter à la main (dossier : « e »)"
    in_place = {**appeared, "balise": "etranger.civilite", "new": "Madame",
                "modified_by_hand": False}
    assert ui.change_line(in_place, {}) == "etranger.civilite : (vide) → « Madame »"
    emptied_by_hand = {**appeared, "bookmark": "m3"}
    assert "modifié à la main" in ui.change_line(emptied_by_hand, {})


@pytest.mark.parametrize("current,new,line", [
    ("e", "", "Accord : valeur trop courte pour être remplacée sans risque, à reporter à la "
              "main (« e » → (vide))"),
    ("M", "Mme", "Accord : valeur trop courte pour être remplacée sans risque, à reporter à la "
                 "main (« M » → « Mme »)"),
    ("", "e", "Accord : vide à la génération, à reporter à la main (dossier : « e »)"),
])
def test_a_very_short_value_is_reported_for_the_agent_to_carry_over(current, new, line):
    change = {"balise": "etranger.accord_sexe", "bookmark": "", "current": current, "new": new,
              "modified_by_hand": True}
    assert ui.change_line(change, {"etranger.accord_sexe": "Accord"}) == line


def test_the_panel_says_that_ctrl_s_saves_into_the_dossier():
    assert ui.save_hint("13") == "Ctrl+S enregistre dans le dossier n° 13 d'Éloignement."


class _ToolbarManager:
    """Configuration des barres de Writer : une barre enregistrée par nom."""

    def __init__(self, stored_style=None):
        self.saved = {}
        if stored_style is not None:
            self.saved[ui.TOOLBAR] = [[SimpleNamespace(Name="Style", Value=stored_style)]]

    def hasSettings(self, name):
        return name in self.saved

    def createSettings(self):
        return SimpleNamespace(items=[])

    def getSettings(self, name, _writable):
        return SimpleNamespace(getByIndex=lambda i: self.saved[name][i])

    def insertSettings(self, name, settings):
        self.saved[name] = settings.items

    replaceSettings = insertSettings

    def removeSettings(self, name):
        del self.saved[name]

    def store(self):
        pass


def _sync(monkeypatch, manager, enabled=True):
    monkeypatch.setattr(ui, "PropertyValue", lambda: SimpleNamespace(Name="", Value=None))
    monkeypatch.setattr(ui.uno, "Any", lambda _type, value: value, raising=False)
    monkeypatch.setattr(ui.uno, "invoke", lambda obj, _m, args: obj.items.insert(args[0], args[1]),
                        raising=False)
    supplier = SimpleNamespace(getUIConfigurationManager=lambda _module: manager)
    ctx = SimpleNamespace(getServiceManager=lambda: SimpleNamespace(
        createInstanceWithContext=lambda _name, _ctx: supplier))
    shell = SimpleNamespace(uno_ctx=ctx, set_config=lambda *_a: None)
    ui.sync_toolbar(shell, enabled)


def _button(manager):
    return {p.Name: p.Value for p in manager.saved[ui.TOOLBAR][0]}


def test_the_toolbar_button_is_an_icon_with_its_label_as_tooltip(monkeypatch):
    manager = _ToolbarManager()
    _sync(monkeypatch, manager)
    button = _button(manager)
    assert button["CommandURL"] == ui.TOOLBAR_COMMAND
    assert (button["Style"], button["Tooltip"]) == (128, "Éloignement")


def test_a_toolbar_saved_with_another_style_is_rebuilt(monkeypatch):
    manager = _ToolbarManager(stored_style=256 | 32)
    _sync(monkeypatch, manager)
    assert _button(manager)["Style"] == 128


def test_the_toolbar_icon_is_declared_for_the_toolbar_command():
    import os
    root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
    with open(os.path.join(root, "oxt", "Addons.xcu"), encoding="utf-8") as fh:
        addons = fh.read()
    assert ui.TOOLBAR_COMMAND.replace("&", "&amp;") in addons
    for size in (16, 26):
        assert os.path.isfile(os.path.join(root, "oxt", "assets", f"eloignement{size}.png"))


# -- une redirection n'emporte ni la paire relais ni le jeton de l'agent --

class _Redirecting(http.server.BaseHTTPRequestHandler):
    """Un relais qui renvoie ailleurs, et un ailleurs qui note qui frappe."""

    def do_GET(self):
        if self.path.startswith("/tools"):
            self.send_response(self.server.status)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/ailleurs")
            self.end_headers()
            return
        self.server.elsewhere.append(dict(self.headers))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        pass


@pytest.fixture
def relay():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Redirecting)
    server.elsewhere, server.status = [], 302
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirection_answered_by_the_relay_is_not_followed(relay, status):
    relay.status = status
    request = build_tools_request(f"http://127.0.0.1:{relay.server_port}/tools/v1", "GET",
                                  "eloignement/v1/modeles", None, {},
                                  {"X-Relay-Client": "poste", "X-Relay-Key": "clef"}, "jeton")
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.build_opener().open(request, timeout=5)
    assert refused.value.code == status
    assert relay.elsewhere == []


def test_a_refused_redirection_reads_as_a_relay_that_did_not_serve_the_request():
    status, _headers, body = refused_redirect(302)
    assert status == 502
    assert json.loads(body)["error"]["code"] == "redirect_refused"


def test_a_tool_that_redirects_is_reported_as_unserved_to_its_caller():
    def redirecting(request, context=None, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 302, "", {"Location": "https://x.invalid"},
                                     io.BytesIO())

    job = SimpleNamespace(
        get_config=lambda key, default=None: "https://dm.exemple/tools/v1",
        _relay_headers=lambda: {}, _get_openwebui_access_token=lambda: "jeton",
        get_ssl_context=lambda _url=None: None, _urlopen=redirecting)
    status, _headers, body = MainJobShell(job).tools_request("GET", "eloignement/v1/modeles")
    assert status == 502 and b"redirect_refused" in body

"""Lire Astro avec la connexion MIrAI de l'agent : il n'a aucun jeton à saisir,
et ses lectures passent par le relais d'outils du Device Management."""

import json

from src.mirai.core import astro_agent as agent
from src.mirai.vendor import astro_synchro as vendor

ASTRO = "https://astro.invalid"
RELAY = "https://dm.invalid/tools"
HEAD = {"generation": "g", "tete": 3, "en_attente": 0,
        "organisation": {"code": "93", "nom": "Préfecture fictive"}}
LINES = {"generation": "g", "colonnes": [], "lignes": [], "curseur": 0}


class Shell:
    """Un poste et son relais : note chaque lecture demandée, répond d'après le
    chemin, ou par les refus qu'on lui a préparés (statut, corps, en-têtes)."""

    def __init__(self, answers=None, refuse=(), signed_in=True, renewed=True, relay=RELAY,
                 address=ASTRO):
        self.answers, self.refuse = answers or {}, list(refuse)
        self.signed_in, self.renewed, self.relay, self.address = signed_in, renewed, relay, address
        self.calls, self.renewals = [], 0

    def get_config(self, key, default=None):
        return {"astro_url": self.address, "toolsEndpoint": self.relay}.get(key, default)

    def renew_session(self):
        self.renewals += 1
        return "jeton-neuf" if self.renewed else ""

    def tools_request(self, method, path, body=None, headers=None, timeout=20):
        if not self.relay:
            raise RuntimeError("relais d'outils non configuré")
        if not self.signed_in:
            raise PermissionError("non connecté")
        self.calls.append((method, path, body, dict(headers or {})))
        if self.refuse:
            status, answer, sent = (*self.refuse.pop(0), {})[:3]
            return status, sent, json.dumps(answer).encode()
        return 200, {}, json.dumps(self.answers[path.split("?")[0]]).encode()

    def paths(self):
        return [path for _method, path, _body, _headers in self.calls]


RELAY_SAYS = {"error": {"code": "upstream", "message": "…"}}
ASTRO_SAYS = {"detail": "…"}


def organisations(*codes):
    return {"organisations": [{"code": code, "nom": f"Préfecture {code}"} for code in codes]}


def connection(shell, organisation=""):
    return agent.Connection(shell, organisation)


def test_a_workbook_without_a_typed_token_is_read_with_the_session_of_the_agent():
    assert agent.offered(Shell(), "")
    assert agent.offered(Shell(), agent.MARK)


def test_a_token_typed_by_the_agent_keeps_being_used():
    assert not agent.offered(Shell(), "jeton-d-organisation")


def test_without_an_astro_named_by_the_device_management_the_session_is_not_used():
    assert not agent.offered(Shell(address=""), "")


def test_without_the_relay_of_the_device_management_the_session_is_not_used():
    assert not agent.offered(Shell(relay=""), "")


def test_a_read_is_asked_to_the_relay_whatever_the_workbook_says():
    """Ni l'adresse ni le jeton du classeur ne servent, et le poste ne joint
    pas Astro lui-même : il ne porte aucun jeton dans sa demande."""
    shell = Shell({"astro/api/v1/suivi/tete": HEAD})
    connection(shell, "93").client("https://ailleurs.invalid", "peu importe").tete()
    (method, path, body, headers), = shell.calls
    assert (method, path, body) == ("GET", "astro/api/v1/suivi/tete?organisation=93", None)
    assert "Authorization" not in headers


def test_each_read_names_the_organisation_of_the_workbook_next_to_its_own_parameters():
    shell = Shell({"astro/api/v1/suivi/lignes": LINES})
    connection(shell, "93").client().delta(0, "g")
    (path,) = shell.paths()
    assert path.startswith("astro/api/v1/suivi/lignes?apres=0") and path.endswith("&organisation=93")


def test_a_session_refused_once_is_renewed_and_the_read_is_played_again():
    shell = Shell({"astro/api/v1/suivi/tete": HEAD}, refuse=[(401, ASTRO_SAYS)])
    assert connection(shell, "93").client().tete() == HEAD
    assert shell.renewals == 1 and len(shell.calls) == 2


def test_a_lost_session_reaches_nobody():
    shell = Shell(signed_in=False)
    status, *_rest = agent.check(connection(shell))
    assert status == agent.SIGNED_OUT and shell.calls == []


def test_a_session_that_cannot_be_renewed_asks_the_agent_to_sign_in_again():
    shell = Shell(refuse=[(401, ASTRO_SAYS)], renewed=False)
    assert agent.check(connection(shell, "93"))[0] == agent.SIGNED_OUT
    assert len(shell.calls) == 1


def test_a_session_astro_keeps_refusing_asks_the_agent_to_sign_in_again():
    shell = Shell(refuse=[(401, ASTRO_SAYS), (401, ASTRO_SAYS)])
    assert agent.check(connection(shell, "93"))[0] == agent.SIGNED_OUT


def test_a_relay_that_cannot_reach_astro_reads_as_astro_not_answering():
    for status in (502, 504):
        shell = Shell(refuse=[(status, RELAY_SAYS)])
        assert agent.check(connection(shell, "93"))[0] == "INJOIGNABLE"


def test_a_relay_that_does_not_know_astro_is_told_apart_from_astro_itself():
    shell = Shell(refuse=[(404, RELAY_SAYS)])
    assert agent.check(connection(shell, "93"))[0] == agent.RELAY


def test_a_wait_asked_by_astro_or_by_the_relay_reaches_the_agent_with_its_delay():
    for answer in (ASTRO_SAYS, RELAY_SAYS):
        shell = Shell(refuse=[(429, answer, {"Retry-After": "30"})])
        try:
            connection(shell, "93").client().tete()
        except vendor.ErreurAstro as error:
            assert (error.code, error.attendre) == ("TROP_DE_LECTURES", "30")
        else:
            raise AssertionError("la lecture aurait dû être refusée")


def test_an_expired_cursor_said_by_astro_crosses_the_relay_unchanged():
    shell = Shell(refuse=[(409, {"detail": {"code": "CURSEUR_PERIME"}})])
    try:
        connection(shell, "93").client().delta(0, "g")
    except vendor.ErreurAstro as error:
        assert error.code == "CURSEUR_PERIME"
    else:
        raise AssertionError("la lecture aurait dû être refusée")


def test_an_agent_with_a_single_organisation_has_nothing_to_choose():
    shell = Shell({"astro/api/v1/suivi/organisations": organisations("93"),
                   "astro/api/v1/suivi/tete": HEAD})
    reader = connection(shell)
    status, waiting, head, _choices = agent.check(reader)
    assert (status, waiting, head) == ("ok", 0, HEAD)
    assert reader.organisation == "93"
    assert shell.paths()[0] == "astro/api/v1/suivi/organisations"


def test_an_agent_with_several_organisations_is_asked_which_one_this_workbook_reads():
    shell = Shell({"astro/api/v1/suivi/organisations": organisations("93", "13")})
    status, _waiting, _head, choices = agent.check(connection(shell))
    assert status == agent.CHOOSE
    assert choices == [("93", "Préfecture 93"), ("13", "Préfecture 13")]
    assert len(shell.calls) == 1


def test_an_agent_without_any_organisation_is_told_so():
    shell = Shell({"astro/api/v1/suivi/organisations": organisations()})
    assert agent.check(connection(shell))[0] == agent.NONE


def test_an_organisation_the_agent_may_no_longer_read_is_told_apart_from_a_failure():
    shell = Shell(refuse=[(403, ASTRO_SAYS)])
    assert agent.check(connection(shell, "13"))[0] == agent.FORBIDDEN


class Properties:
    def __init__(self):
        self.values = {}

    def addProperty(self, name, _attributes, value):
        if name in self.values:
            raise ValueError(name)
        self.values[name] = value

    def setPropertyValue(self, name, value):
        self.values[name] = value

    def getPropertyValue(self, name):
        return self.values[name]


class Document:
    def __init__(self):
        self.properties = Properties()

    def getDocumentProperties(self):
        return self

    def getUserDefinedProperties(self):
        return self.properties


def test_the_workbook_remembers_the_organisation_it_reads():
    document = Document()
    assert agent.stored_organisation(document) == ""
    agent.store_organisation(document, "93")
    agent.store_organisation(document, "13")
    assert agent.stored_organisation(document) == "13"

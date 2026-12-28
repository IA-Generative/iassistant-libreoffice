"""Lire Astro avec la connexion MIrAI de l'agent : il n'a aucun jeton à saisir,
et sa session ne part que vers l'Astro que le Device Management désigne."""

import io
import json
import urllib.error

from src.mirai.core import astro_agent as agent

ASTRO = "https://astro.invalid"
HEAD = {"generation": "g", "tete": 3, "en_attente": 0,
        "organisation": {"code": "93", "nom": "Préfecture fictive"}}


class Shell:
    def __init__(self, token="jeton-1", renewed="jeton-2", address=ASTRO):
        self.token, self.renewed, self.address, self.renewals = token, renewed, address, 0

    def get_config(self, key, default=None):
        return self.address if key == "astro_url" else default

    def access_token(self):
        return self.token

    def renew_session(self):
        self.renewals += 1
        return self.renewed


class Astro:
    """Un Astro qui note chaque appel et répond d'après le chemin demandé."""

    def __init__(self, answers, refuse=()):
        self.answers, self.refuse, self.calls = answers, list(refuse), []

    def __call__(self, request, timeout):
        self.calls.append((request.full_url, request.get_header("Authorization")))
        if self.refuse:
            raise urllib.error.HTTPError(request.full_url, self.refuse.pop(0), "", {}, io.BytesIO())
        path = request.full_url[len(ASTRO):].split("?")[0]
        return io.BytesIO(json.dumps(self.answers[path]).encode())


def organisations(*codes):
    return {"organisations": [{"code": code, "nom": f"Préfecture {code}"} for code in codes]}


def connection(astro, shell=None, organisation=""):
    return agent.Connection(shell or Shell(), organisation, open_=astro)


def test_a_workbook_without_a_typed_token_is_read_with_the_session_of_the_agent():
    assert agent.offered(Shell(), "")
    assert agent.offered(Shell(), agent.MARK)


def test_a_token_typed_by_the_agent_keeps_being_used():
    assert not agent.offered(Shell(), "jeton-d-organisation")


def test_without_an_astro_named_by_the_device_management_the_session_is_not_used():
    assert not agent.offered(Shell(address=""), "")


def test_the_session_goes_to_the_astro_of_the_device_management_whatever_the_workbook_says():
    astro = Astro({"/api/v1/suivi/tete": HEAD})
    client = connection(astro, organisation="93").client("https://ailleurs.invalid", "peu importe")
    client.tete()
    assert astro.calls == [(ASTRO + "/api/v1/suivi/tete?organisation=93", "Bearer jeton-1")]


def test_each_read_names_the_organisation_of_the_workbook_next_to_its_own_parameters():
    astro = Astro({"/api/v1/suivi/lignes": {"generation": "g", "colonnes": [], "lignes": [],
                                            "curseur": 0}})
    connection(astro, organisation="93").client().delta(0, "g")
    (url, _authorization), = astro.calls
    assert "apres=0" in url and url.endswith("&organisation=93")


def test_a_session_refused_once_is_renewed_and_the_read_is_played_again():
    astro = Astro({"/api/v1/suivi/tete": HEAD}, refuse=[401])
    shell = Shell()
    assert connection(astro, shell, "93").client().tete() == HEAD
    assert [authorization for _url, authorization in astro.calls] == ["Bearer jeton-1",
                                                                     "Bearer jeton-2"]
    assert shell.renewals == 1


def test_a_lost_session_reaches_nobody():
    astro = Astro({})
    status, *_rest = agent.check(connection(astro, Shell(token="", renewed="")))
    assert status == agent.SIGNED_OUT and astro.calls == []


def test_a_session_astro_keeps_refusing_asks_the_agent_to_sign_in_again():
    astro = Astro({}, refuse=[401, 401])
    assert agent.check(connection(astro, organisation="93"))[0] == agent.SIGNED_OUT


def test_an_agent_with_a_single_organisation_has_nothing_to_choose():
    astro = Astro({"/api/v1/suivi/organisations": organisations("93"), "/api/v1/suivi/tete": HEAD})
    reader = connection(astro)
    status, waiting, head, _choices = agent.check(reader)
    assert (status, waiting, head) == ("ok", 0, HEAD)
    assert reader.organisation == "93"
    assert astro.calls[0][0] == ASTRO + "/api/v1/suivi/organisations"


def test_an_agent_with_several_organisations_is_asked_which_one_this_workbook_reads():
    astro = Astro({"/api/v1/suivi/organisations": organisations("93", "13")})
    status, _waiting, _head, choices = agent.check(connection(astro))
    assert status == agent.CHOOSE
    assert choices == [("93", "Préfecture 93"), ("13", "Préfecture 13")]
    assert len(astro.calls) == 1


def test_an_agent_without_any_organisation_is_told_so():
    astro = Astro({"/api/v1/suivi/organisations": organisations()})
    assert agent.check(connection(astro))[0] == agent.NONE


def test_an_organisation_the_agent_may_no_longer_read_is_told_apart_from_a_failure():
    astro = Astro({}, refuse=[403])
    assert agent.check(connection(astro, organisation="13"))[0] == agent.FORBIDDEN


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

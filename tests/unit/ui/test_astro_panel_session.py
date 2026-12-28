"""L'onglet « Astro » d'un agent connecté à MIrAI : il n'a ni jeton ni adresse à
saisir, et ne choisit sa préfecture que s'il en a plusieurs."""

from tests.stubs.uno_stubs import install

install()

from src.mirai.core import astro_agent  # install() doit précéder l'import
from src.mirai.ui import astro

HEAD = {"generation": "g", "tete": 3, "en_attente": 0,
        "organisation": {"code": "93", "nom": "Préfecture fictive"}}


class Shell:
    def __init__(self):
        self.spans = []

    def get_config(self, key, default=None):
        return {"astro_url": "https://astro.invalid",
                "toolsEndpoint": "https://dm.invalid/tools"}.get(key, default)

    def telemetry(self, name, attributes=None):
        self.spans.append((name, attributes))


class Session:
    def __init__(self):
        self.shell, self.lines = Shell(), []

    def log(self, line):
        self.lines.append(line)


class Form:
    def __init__(self):
        self.labels = {}

    def set_label(self, name, text, tone=None):
        self.labels[name] = (text, tone)


class Properties:
    def __init__(self):
        self.values = {}

    def addProperty(self, name, _attributes, value):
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


def panel_answering(monkeypatch, *answers, picked=None):
    """Un onglet dont chaque vérification rend la réponse suivante d'Astro."""
    panel = astro.Panel.__new__(astro.Panel)
    panel.session, panel.form, panel.doc = Session(), Form(), Document()
    panel.check, panel.asked, panel.rendered = None, [], 0
    panel.render = lambda: setattr(panel, "rendered", panel.rendered + 1)
    queue = list(answers)

    def check(connection):
        answer = queue.pop(0)
        if answer[0] == "ok" and not connection.organisation:
            connection.organisation = "93"
        return answer

    class Dialog:
        def __init__(self, _session, choices):
            panel.asked.append(choices)

        def run(self):
            return picked

    monkeypatch.setattr(astro.astro_agent, "check", check)
    monkeypatch.setattr(astro, "OrganisationDialog", Dialog)
    monkeypatch.setattr(astro, "background",
                        lambda _session, work, done: done(work(), None))
    return panel


def test_an_agent_of_one_prefecture_checks_astro_without_being_asked_anything(monkeypatch):
    panel = panel_answering(monkeypatch, ("ok", 0, HEAD, [("93", "Préfecture fictive")]))
    panel._check_with_session()
    assert panel.asked == []
    assert astro_agent.stored_organisation(panel.doc) == "93"
    assert panel.check[1] == "success" and "Préfecture fictive" in panel.check[0]


def test_an_agent_of_several_prefectures_chooses_once_and_the_workbook_keeps_it(monkeypatch):
    choices = [("93", "Préfecture fictive"), ("13", "Autre préfecture")]
    panel = panel_answering(monkeypatch, (astro_agent.CHOOSE, None, None, choices),
                            ("ok", 0, HEAD, []), picked="93")
    panel._check_with_session()
    assert panel.asked == [choices]
    assert astro_agent.stored_organisation(panel.doc) == "93"
    assert panel.check[1] == "success"


def test_an_agent_who_does_not_choose_is_told_what_remains_to_do(monkeypatch):
    choices = [("93", "Préfecture fictive"), ("13", "Autre préfecture")]
    panel = panel_answering(monkeypatch, (astro_agent.CHOOSE, None, None, choices), picked=None)
    panel._check_with_session()
    assert astro_agent.stored_organisation(panel.doc) == ""
    assert panel.check == (astro.CHOOSE, "warning")


def test_what_was_asked_goes_on_once_astro_is_checked(monkeypatch):
    """Une mise à jour demandée avant que le classeur connaisse sa préfecture
    part d'elle-même après la vérification."""
    panel = panel_answering(monkeypatch, ("ok", 0, HEAD, [("93", "Préfecture fictive")]))
    went_on = []
    panel._check_with_session(then=lambda: went_on.append(True))
    assert went_on == [True]


def test_nothing_goes_on_when_astro_refuses_the_session(monkeypatch):
    panel = panel_answering(monkeypatch, (astro_agent.SIGNED_OUT, None, None, []))
    went_on = []
    panel._check_with_session(then=lambda: went_on.append(True))
    assert went_on == []
    assert panel.check[1] == "error" and "Me connecter à MIrAI" in panel.check[0]


def test_the_telemetry_of_a_check_carries_its_status_only(monkeypatch):
    panel = panel_answering(monkeypatch, ("ok", 0, HEAD, [("93", "Préfecture fictive")]))
    panel._check_with_session()
    assert panel.session.shell.spans == [("AstroCheck", {"astro.status": "ok"})]

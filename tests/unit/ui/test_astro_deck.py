"""Onglet « Astro » du volet latéral de Calc : sa présence suit l'interrupteur,
et le menu l'ouvre dans la fenêtre du classeur quand elle l'a."""

from types import SimpleNamespace

import pytest

from tests.stubs import uno_stubs

uno_stubs.install()

from src.mirai.ui import astro_deck as deck


class _Access:
    def __init__(self, store, path):
        self.store, self.path = store, path

    def getPropertyValue(self, _name):
        return self.store.get(self.path, ())

    def commitChanges(self):
        self.store["commits"] = self.store.get("commits", 0) + 1


@pytest.fixture
def config(monkeypatch):
    """Une configuration LibreOffice en mémoire, où l'onglet n'a aucun contexte."""
    store = {}

    class Provider:
        def createInstanceWithArguments(self, _service, args):
            return _Access(store, args[0].Value)

    def invoke(access, _method, args):
        access.store[access.path] = tuple(args[1].value)

    monkeypatch.setattr(deck, "PropertyValue", lambda: SimpleNamespace(Name="", Value=""))
    monkeypatch.setattr(deck.uno, "invoke", invoke, raising=False)
    monkeypatch.setattr(deck.uno, "Any", lambda _t, value: SimpleNamespace(value=value),
                        raising=False)
    deck.reset_for_tests()
    manager = SimpleNamespace(createInstanceWithContext=lambda _s, _c: Provider())
    shell = SimpleNamespace(uno_ctx=SimpleNamespace(getServiceManager=lambda: manager))
    yield shell, store
    deck.reset_for_tests()


def _contexts(store):
    return {path.rsplit("/", 1)[-1]: value for path, value in store.items() if "/" in path}


def test_the_tab_appears_in_calc_when_astro_is_switched_on(config):
    shell, store = config
    assert deck.sync(shell, True) is True
    assert _contexts(store) == {deck.DECK: deck.VISIBLE, deck.PANEL: deck.VISIBLE}
    assert all(context.startswith("Calc,") for context in deck.VISIBLE)


def test_the_tab_goes_away_when_astro_is_switched_off(config):
    shell, store = config
    deck.sync(shell, True)
    deck.sync(shell, False)
    assert _contexts(store) == {deck.DECK: (), deck.PANEL: ()}


def test_nothing_moves_while_the_switch_is_unknown(config):
    shell, store = config
    assert deck.sync(shell, None) is False
    assert store == {} and deck.shell() is None


def test_the_configuration_is_written_once_per_switch(config):
    shell, store = config
    deck.sync(shell, True)
    assert deck.sync(shell, True) is False
    assert store["commits"] == 2                      # l'onglet et son panneau, une fois


def test_a_tab_created_before_the_switch_was_known_is_filled_when_it_turns_on(config):
    shell, _ = config
    rebuilt = []
    deck.volets.append(SimpleNamespace(rebuild=lambda: rebuilt.append(deck.shell())))
    deck.sync(shell, True)
    assert rebuilt == [shell]


class _Decks:
    def __init__(self, names, active=False):
        self.names, self.active, self.activated = names, active, []

    def hasByName(self, name):
        return name in self.names

    def getByName(self, name):
        return SimpleNamespace(isActive=lambda: self.active,
                               activate=lambda _b: self.activated.append(name))


def _window(names, active=False):
    decks = _Decks(names, active)
    shown = []
    sidebar = SimpleNamespace(getDecks=lambda: decks, setVisible=shown.append)
    model = SimpleNamespace(
        getCurrentController=lambda: SimpleNamespace(getSidebar=lambda: sidebar))
    return model, decks, shown


def test_opening_shows_the_tab_and_brings_its_content_up_to_date(config):
    model, decks, shown = _window([deck.DECK])
    rebuilt = []
    volet = SimpleNamespace(doc=model, rebuild=lambda: rebuilt.append(True))
    deck.volets.append(volet)
    assert deck.show(model) is volet
    assert (shown, decks.activated, rebuilt) == ([True], [deck.DECK], [True])


def test_a_tab_already_open_stays_open(config):
    """LibreOffice referme un onglet qu'on active alors qu'il est ouvert."""
    model, decks, _ = _window([deck.DECK], active=True)
    deck.show(model)
    assert decks.activated == []


def test_a_window_without_the_tab_keeps_the_floating_window(config):
    model, decks, shown = _window([])
    assert deck.show(model) is None
    assert (shown, decks.activated) == ([], [])
    assert deck.show(SimpleNamespace()) is None       # ni contrôleur ni volet latéral


class _LateShell:
    """Un poste dont le DM répond après l'ouverture du premier document."""

    def __init__(self, answers):
        self.answers, self.lines = list(answers), []

    def feature_state(self, _name):
        return self.answers[0] if len(self.answers) == 1 else self.answers.pop(0)

    def log(self, line):
        self.lines.append(line)


def _posed(monkeypatch):
    from src.mirai.ui import astro
    posed = []
    astro.reset_for_tests()
    monkeypatch.setattr(astro.astro_synchro, "sync_menu", lambda shell: posed.append("menu"))
    monkeypatch.setattr(astro.deck, "sync", lambda shell, state: posed.append(("onglet", state)))
    monkeypatch.setattr(astro, "get_session", lambda shell: shell)
    monkeypatch.setattr(astro, "background", lambda _session, work, done: done(work(), None))
    return astro, posed


def test_a_switch_already_known_poses_the_menu_and_the_tab_at_once(monkeypatch):
    astro, posed = _posed(monkeypatch)
    astro.sync_when_known(_LateShell([True]))
    assert posed == ["menu", ("onglet", True)]


def test_the_menu_and_the_tab_come_once_the_device_management_has_answered(monkeypatch):
    """Le premier document s'ouvre avant la réponse du DM : sans rattrapage,
    l'agent ne verrait l'entrée de menu qu'au document suivant."""
    astro, posed = _posed(monkeypatch)
    astro.sync_when_known(_LateShell([None, None, None, True]), sleep=lambda _s: None)
    assert posed == ["menu", ("onglet", True)]


def test_a_device_management_that_never_answers_poses_nothing(monkeypatch):
    astro, posed = _posed(monkeypatch)
    astro.sync_when_known(_LateShell([None]), wait_s=0, sleep=lambda _s: None)
    assert posed == []

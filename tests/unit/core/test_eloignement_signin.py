"""Session MirAI dans Éloignement : état visible, « Se reconnecter », connexion
proposée sur un geste de l'agent (jamais en fond), menu posé selon l'interrupteur."""

import threading
from types import SimpleNamespace

import pytest

from src.mirai.core import shell_facade
from src.mirai.core.eloignement import api, link, outbox
from src.mirai.core.eloignement import session as session_mod
from src.mirai.core.shell_facade import MainJobShell
from src.mirai.ui import eloignement as ui
from tests.stubs.fake_eloignement import FakeEloignementShell, FakeLinkedDoc, ScriptedRelay

# -- façade -------------------------------------------------------------------------------

@pytest.mark.parametrize("config,expired,state", [
    ({"access_token": "a", "refresh_token": "r"}, False, "connected"),
    ({"access_token": "a", "refresh_token": "r"}, True, "renewable"),
    ({"refresh_token": "r"}, False, "renewable"),
    ({"access_token": "a"}, True, "signed_out"),
    ({}, False, "signed_out"),
])
def test_the_session_state_is_read_without_network(config, expired, state):
    job = SimpleNamespace(_get_config_from_file=lambda key, default="": config.get(key, default),
                          _token_is_expired=lambda _t: expired)
    assert MainJobShell(job).session_state() == state


def test_signing_in_on_a_gesture_may_open_the_browser():
    calls = []
    job = SimpleNamespace(
        _local_config=lambda: SimpleNamespace(snapshot=lambda: {"config_data": {"k": 1}}),
        _ensure_access_token=lambda config, interactive=True: calls.append(
            (config, interactive)) or "jeton")
    assert MainJobShell(job).sign_in() == "jeton"
    assert calls == [({"k": 1}, True)]


# -- session ------------------------------------------------------------------------------

class FakeUI:
    def __init__(self):
        self.offers = []

    def offer_sign_in(self, model):
        self.offers.append(model)

    def confirm_unknown_link(self, *_a):
        return True

    def refresh(self, _model):
        pass

    def show_panel(self, _model):
        pass


@pytest.fixture
def env(tmp_path):
    session_mod.reset_for_tests()
    shell = FakeEloignementShell(ScriptedRelay(), data_dir=str(tmp_path / "data"))
    sess = session_mod.Session(shell)
    sess.kicks = 0

    def kick():
        sess.kicks += 1
    sess.kick = kick
    sess.ui = FakeUI()
    path = tmp_path / "acte.odt"
    path.write_bytes(b"PK-odt")
    doc = FakeLinkedDoc(location=session_mod.file_url(str(path)))
    lnk = link.Link(dossier="12", modele="m1", document="a-1", version="3")
    link.write_link(doc, lnk)
    sess.known.add("12", sess.key_for(doc, lnk))
    return sess, shell, doc


def test_saving_a_linked_act_without_session_offers_to_sign_in(env):
    sess, shell, doc = env
    shell.session = "signed_out"
    assert sess.on_saved(doc) is not None          # l'acte reste en file
    assert sess.ui.offers == [doc]


def test_saving_with_a_session_sends_without_asking(env):
    sess, shell, doc = env
    sess.on_saved(doc)
    assert sess.ui.offers == [] and sess.kicks == 1


def test_a_send_refused_for_lack_of_session_never_signs_in_but_shows_it(env):
    sess, shell, doc = env
    sess.on_saved(doc)
    shell.relay.responses.append(PermissionError("non connecté"))
    list(outbox.send_due(sess.outbox, sess.client))
    assert shell.relay.responses == []
    shell.session = "renewable"        # un jeton de renouvellement que le SSO a refusé
    assert shell.sign_ins == 0
    assert sess.session_line(doc)[2] is True


@pytest.mark.parametrize("state,offer", [
    ("connected", False), ("renewable", False), ("signed_out", True)])
def test_the_panel_says_whether_the_session_is_alive(env, state, offer):
    sess, shell, doc = env
    shell.session = state
    text, tone, proposed = sess.session_line(doc)
    assert proposed is offer
    assert ("expirée" in text) is offer and (tone == "error") is offer


def test_signing_in_restarts_the_queue(env):
    sess, shell, _doc = env
    shell.session = "signed_out"
    assert sess.sign_in() is True
    assert sess.kicks == 1 and shell.sign_ins == 1


def test_a_declined_sign_in_leaves_the_queue_waiting(env):
    sess, shell, _doc = env
    shell.session, shell.sign_in_answer = "signed_out", ""
    assert sess.sign_in() is False
    assert sess.kicks == 0


@pytest.mark.parametrize("text,lost", [
    (api.NO_SESSION, True), (session_mod.NOT_SIGNED_IN, True),
    ("Session MirAI expirée", True), ("dossier introuvable", False), ("", False)])
def test_session_errors_are_recognised(text, lost):
    assert session_mod.session_lost(text) is lost


# -- interface ----------------------------------------------------------------------------

def _ui_session(state="signed_out", answer="jeton", enabled=True):
    shell = FakeEloignementShell(enabled=enabled)
    shell.session, shell.sign_in_answer = state, answer
    sess = SimpleNamespace(shell=shell, sign_ins=0,
                           sign_in_state=lambda: shell.session, enabled=lambda: enabled)

    def sign_in():
        sess.sign_ins += 1
        return bool(shell.sign_in())
    sess.sign_in = sign_in
    return sess


def test_a_session_error_offers_to_sign_in_and_others_do_not():
    sess = _ui_session()
    assert ui.offer_reconnect(sess, "dossier introuvable") is False
    assert ui.offer_reconnect(sess, "Catalogue indisponible : " + api.NO_SESSION) is True
    assert sess.sign_ins == 1


@pytest.mark.parametrize("state", ["connected", "renewable"])
def test_a_session_error_opens_nothing_while_a_token_remains(state):
    """Jeton valide : le relais refuse pour une autre raison. Jeton à
    renouveler : le fil de travail vient d'échouer à le faire. Dans les deux
    cas, rien ne se joue sur le thread principal."""
    sess = _ui_session(state=state)
    assert ui.offer_reconnect(sess, api.NO_SESSION) is False
    assert sess.sign_ins == 0


def _reconnecting(env, monkeypatch, state, renewal):
    """« Se reconnecter » sur un acte lié ; rend (shell, fils du travail de fond)."""
    sess, shell, doc = env
    shell.session, shell.renewal_answer = state, renewal
    threads = []

    def background(_session, work, done):
        worker = threading.Thread(target=lambda: threads.append(work()), name="fond")
        worker.start()
        worker.join()
        done(threads[-1], None)

    monkeypatch.setattr(ui, "background", background)
    screen = SimpleNamespace(session=sess, refreshed=[], loaded=[], _renewing=False)
    screen.refresh = screen.refreshed.append
    screen.load_context = screen.loaded.append
    ui.EloignementUI.reconnect(screen, doc)
    return shell, screen, doc


def test_reconnecting_renews_the_session_off_the_main_thread(env, monkeypatch):
    shell, screen, doc = _reconnecting(env, monkeypatch, "renewable", "jeton")
    assert shell.renewals == ["fond"]
    assert shell.sign_ins == 0
    assert screen.refreshed == [doc] and screen.loaded == [doc]


def test_impatient_clicks_start_a_single_renewal(env, monkeypatch):
    sess, shell, doc = env
    shell.session = "renewable"
    started = []
    monkeypatch.setattr(ui, "background", lambda _s, work, done: started.append(done))
    screen = SimpleNamespace(session=sess, refresh=lambda _m: None,
                             load_context=lambda _m: None, _renewing=False)
    for _ in range(3):
        ui.EloignementUI.reconnect(screen, doc)
    assert len(started) == 1
    started[0](True, None)
    ui.EloignementUI.reconnect(screen, doc)
    assert len(started) == 2


@pytest.mark.parametrize("agrees, sign_ins", [(False, 0), (True, 1)])
def test_a_renewal_that_fails_with_its_token_kept_opens_the_browser_only_on_request(
        env, monkeypatch, agrees, sign_ins):
    """Le SSO n'a pas répondu, ou pas par un refus : l'agent décide, pour ne
    jamais rester sans issue."""
    asked = []
    monkeypatch.setattr(ui, "ask", lambda _s, _title, text: asked.append(text) or agrees)
    shell, screen, doc = _reconnecting(env, monkeypatch, "renewable", "")
    assert asked == [ui.RENEWAL_FAILED]
    assert shell.sign_ins == sign_ins
    assert screen.refreshed == [doc]


def test_reconnecting_with_a_refused_token_opens_the_browser(env, monkeypatch):
    sess, shell, _doc = env
    original = shell.renew_session

    def refused():
        original()
        shell.session = "signed_out"       # le SSO a refusé : jeton effacé
        return ""
    shell.renew_session = refused
    shell, screen, doc = _reconnecting(env, monkeypatch, "renewable", "")
    assert shell.sign_ins == 1 and screen.loaded == [doc]


def test_reconnecting_with_nothing_to_renew_opens_the_browser_at_once(env, monkeypatch):
    shell, screen, doc = _reconnecting(env, monkeypatch, "signed_out", "jeton")
    assert shell.renewals == [] and shell.sign_ins == 1
    assert screen.loaded == [doc]


def test_a_renewal_asks_the_sso_without_any_dialog():
    calls = []
    job = SimpleNamespace(
        _local_config=lambda: SimpleNamespace(snapshot=lambda: {"config_data": {"k": 1}}),
        _ensure_access_token=lambda config, interactive=True, force=False: calls.append(
            (config, interactive, force)) or "jeton")
    assert MainJobShell(job).renew_session() == "jeton"
    assert calls == [({"k": 1}, False, True)]



@pytest.mark.parametrize("state,asked,go", [
    ("connected", 0, True), ("renewable", 0, True), ("signed_out", 1, True)])
def test_a_gesture_signs_in_only_when_the_session_is_lost(state, asked, go):
    sess = _ui_session(state)
    assert ui.ensure_signed_in(sess) is go
    assert sess.sign_ins == asked


def test_a_declined_sign_in_stops_the_new_act():
    sess = _ui_session(answer="")
    assert ui.ensure_signed_in(sess) is False


class _Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a: self.calls.append(name)


@pytest.fixture
def routed(monkeypatch):
    shell = FakeEloignementShell()
    session_mod.reset_for_tests()
    sess = session_mod.get_session(shell)
    recorder = _Recorder()
    sess.ui = recorder
    monkeypatch.setattr(ui, "sync_toolbar", lambda *a: False)
    monkeypatch.setattr(ui, "sync_menu", lambda *a: False)
    monkeypatch.setattr(ui, "message", lambda *_a: recorder.calls.append("message"))
    yield shell, recorder
    session_mod.reset_for_tests()


@pytest.mark.parametrize("action,expected", [
    ("Eloignement", "start"), (ui.MENU_NEW, "new_act"), (ui.MENU_FILL, "fill_flow_for"),
    (ui.MENU_SESSION, "show_session")])
def test_each_command_reaches_its_screen(routed, action, expected):
    shell, recorder = routed
    ui.open_eloignement(shell, None, action)
    assert recorder.calls == [expected]


def test_the_new_act_menu_signs_in_first_when_the_session_is_lost(routed):
    shell, recorder = routed
    shell.session = "signed_out"
    ui.open_eloignement(shell, None, ui.MENU_NEW)
    assert shell.sign_ins == 1 and recorder.calls == ["new_act"]


def test_a_declined_sign_in_opens_no_catalogue(routed):
    shell, recorder = routed
    shell.session, shell.sign_in_answer = "signed_out", ""
    ui.open_eloignement(shell, None, ui.MENU_NEW)
    assert recorder.calls == []


# -- menu -----------------------------------------------------------------------------------

class _Container:
    def __init__(self, items=()):
        self.items = list(items)

    def getCount(self):
        return len(self.items)

    def getByIndex(self, index):
        return self.items[index]

    def removeByIndex(self, index):
        del self.items[index]

    def createInstanceWithContext(self, _ctx):
        return _Container()


def _entry(command):
    return (SimpleNamespace(Name="CommandURL", Value=command),)


class _MenuElement:
    def __init__(self, items):
        self.container = _Container(items)
        self.applied = None
        self.props = {}

    def getSettings(self, _writable):
        return self.container

    def setSettings(self, settings):
        self.applied = settings

    def setPropertyValue(self, name, value):
        self.props[name] = value


def _frame(monkeypatch, items):
    monkeypatch.setattr(ui, "PropertyValue", lambda: SimpleNamespace(Name="", Value=None))
    monkeypatch.setattr(ui.uno, "Any", lambda _type, value: value, raising=False)
    monkeypatch.setattr(ui.uno, "invoke", lambda obj, _m, args: obj.items.insert(args[0], args[1]),
                        raising=False)
    element = _MenuElement(items)
    frame = SimpleNamespace(LayoutManager=SimpleNamespace(getElement=lambda _url: element))
    return frame, element


def _commands(container):
    return [ui._item_value(item, "CommandURL") for item in container.items]


def test_the_menu_appears_next_to_the_extension_menus_and_is_not_saved(monkeypatch):
    frame, element = _frame(monkeypatch, [_entry(".uno:ToolsMenu"), _entry(".uno:WindowList"),
                                          _entry(".uno:HelpMenu")])
    assert ui.sync_menu(SimpleNamespace(uno_ctx=None), True, frame) is True
    assert _commands(element.applied) == [".uno:ToolsMenu", ui.MENU_COMMAND,
                                          ".uno:WindowList", ".uno:HelpMenu"]
    assert element.props == {"Persistent": False}
    assert ui._item_value(element.applied.items[1], "Label") == "🏛️ Éloignement"
    popup = ui._item_value(element.applied.items[1], "ItemDescriptorContainer")
    assert _commands(popup) == [ui.menu_command(ui.MENU_NEW), ui.menu_command(ui.MENU_FILL),
                                None, ui.menu_command(ui.MENU_SESSION)]
    labels = [ui._item_value(item, "Label") for item in popup.items]
    assert labels[0] == "Nouvel acte…" and "Se reconnecter" in labels[3]


def test_the_menu_is_removed_when_eloignement_is_switched_off(monkeypatch):
    frame, element = _frame(monkeypatch, [_entry(ui.MENU_COMMAND), _entry(".uno:HelpMenu")])
    assert ui.sync_menu(SimpleNamespace(uno_ctx=None), False, frame) is True
    assert _commands(element.applied) == [".uno:HelpMenu"]


@pytest.mark.parametrize("enabled,items", [
    (True, [_entry(ui.MENU_COMMAND)]), (False, [_entry(".uno:HelpMenu")])])
def test_the_menu_is_left_alone_when_already_in_step(monkeypatch, enabled, items):
    frame, element = _frame(monkeypatch, items)
    assert ui.sync_menu(SimpleNamespace(uno_ctx=None), enabled, frame) is False
    assert element.applied is None


def test_menu_commands_reach_the_eloignement_route():
    for action in (ui.MENU_NEW, ui.MENU_FILL, ui.MENU_SESSION):
        assert action.startswith("Eloignement")
    assert shell_facade.SESSION_SIGNED_OUT == "signed_out"


# -- documents du processus ----------------------------------------------------------------

class _Shell:
    def __init__(self, state):
        self.state = state
        self.logs = []

    def feature_state(self, _name):
        return self.state

    def log(self, message):
        self.logs.append(message)


def _event(name, model):
    return SimpleNamespace(EventName=name, Source=model)


@pytest.fixture
def watch(monkeypatch):
    synced = []
    monkeypatch.setattr(ui, "sync_menu", lambda shell, enabled, frame: synced.append(enabled))
    monkeypatch.setattr(ui, "_frame_of", lambda model: "frame")
    monkeypatch.setattr(ui, "_menu_shown", [False])
    return synced


@pytest.mark.parametrize("name", ["OnNew", "OnLoad"])
def test_an_opened_document_is_handed_over(watch, name):
    opened = []
    ui._DocumentWatch(_Shell(True), opened.append).documentEventOccured(_event(name, "doc"))
    assert opened == ["doc"]


@pytest.mark.parametrize("state,model,expected", [
    (True, SimpleNamespace(Text=1), [True]),        # Writer, Éloignement actif
    (None, SimpleNamespace(Text=1), []),            # le DM n'a pas encore répondu
    (False, SimpleNamespace(Text=1), []),           # éteint, aucun menu jamais posé
    (True, SimpleNamespace(Sheets=1), []),          # Calc
])
def test_a_focused_window_gets_the_menu_only_when_it_applies(watch, state, model, expected):
    ui._DocumentWatch(_Shell(state), lambda _m: None).documentEventOccured(
        _event("OnFocus", model))
    assert watch == expected


def test_a_menu_shown_earlier_is_removed_when_switched_off(watch):
    ui._menu_shown[0] = True
    ui._DocumentWatch(_Shell(False), lambda _m: None).documentEventOccured(
        _event("OnFocus", SimpleNamespace(Text=1)))
    assert watch == [False]


def test_documents_are_watched_once(monkeypatch):
    listeners = []
    broadcaster = SimpleNamespace(addDocumentEventListener=listeners.append)
    shell = _Shell(True)
    shell.uno_ctx = SimpleNamespace(getValueByName=lambda _name: broadcaster)
    monkeypatch.setattr(ui, "_watching", [None])
    assert ui.watch_documents(shell, lambda _m: None) is True
    assert ui.watch_documents(shell, lambda _m: None) is False
    assert len(listeners) == 1


def test_the_open_document_is_caught_up_once_the_dm_has_answered(monkeypatch):
    shell = _Shell(None)
    doc = SimpleNamespace(Text=1)
    desktop = SimpleNamespace(getCurrentComponent=lambda: doc)
    shell.uno_ctx = SimpleNamespace(getServiceManager=lambda: SimpleNamespace(
        createInstanceWithContext=lambda _name, _ctx: desktop))
    monkeypatch.setattr(ui, "get_session", lambda _shell: None)
    monkeypatch.setattr(ui, "background", lambda _s, work, done: done(work(), None))
    opened = []
    states = iter([None, None, True, True])
    shell.feature_state = lambda _name: next(states)
    ui._catch_up_when_known(shell, opened.append, wait_s=5, step=0)
    assert opened == [doc]

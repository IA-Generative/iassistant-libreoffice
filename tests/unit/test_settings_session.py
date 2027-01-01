"""Ce que montre la fenêtre Paramètres d'une version normale, et ce que font ses
boutons : se connecter, annuler, recharger la configuration, fermer."""

import threading
import time

import pytest

from src.mirai import i18n
from src.mirai.shell.connection_state import Connection, State
from src.mirai.shell.settings_session import Model, Services, SettingsSession
from tests.stubs.fake_async_callback import FakeAsyncCallback, FakeUnoContext

MAIL = "agent@ministere.example"
CONNECTED, EXPIRED = Connection(State.CONNECTED, MAIL), Connection(State.EXPIRED)


class _Poste:
    """Un poste et sa fenêtre Paramètres. `states` sont les états que trouvent les
    vérifications successives, `user(poste)` les gestes jusqu'à la fermeture."""

    def __init__(self, *states, model=("modele", "")):
        self.states, self.model = list(states), model
        self.reloads, self.browser = lambda: True, lambda cancel: None
        self.views, self.logged, self.asked = [], [], []
        self.disposed = False
        self.loop = FakeAsyncCallback()
        self.session = SettingsSession(
            FakeUnoContext(self.loop),
            Services(self._check, self._model, self._reload, self._sign_in), self.logged.append,
            browser=threading.Lock())

    def open_settings(self, user):
        self.user = user
        before = set(threading.enumerate())
        self.session.run(self, parent=None)
        for thread in set(threading.enumerate()) - before:
            thread.join(2)
        self.loop.drain()

    # Le poste

    def _check(self, wanted):
        self._asked("check")
        state = self.states.pop(0)
        if callable(state):
            state = state()
        if isinstance(state, Exception):
            raise state
        return state

    def _model(self, connected):
        self._asked("model" if connected else "model, disconnected")
        return Model(*self.model)

    def _reload(self):
        self._asked("reload")
        return self.reloads()

    def _sign_in(self, cancel, on_main_thread):
        self._asked("sign in")
        return self.browser(cancel)

    def _asked(self, what):
        assert threading.current_thread() is not threading.main_thread()
        self.asked.append(what)

    # La fenêtre

    def open(self, parent):
        pass

    def show(self, view):
        assert threading.current_thread() is threading.main_thread()
        assert not self.disposed
        self.views.append(view)

    def execute(self):
        self.user(self)

    def dispose(self):
        self.disposed = True

    @property
    def view(self):
        return self.views[-1]

    def until(self, badge, **fields):
        """Joue la boucle d'événements jusqu'à ce que la fenêtre montre `badge`."""
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            self.loop.drain()
            if self.view.badge == badge and all(
                    getattr(self.view, name) == value for name, value in fields.items()):
                return self.view
            time.sleep(0.005)
        raise AssertionError(f"{badge} {fields} attendu, la fenêtre montre {self.view}")


def _shown(poste):
    """Ce que montre la fenêtre une fois la première vérification conclue."""
    poste.open_settings(lambda poste: _until_checked(poste))
    return poste.view


def _until_checked(poste):
    deadline = time.monotonic() + 2
    while len(poste.views) < 2 and time.monotonic() < deadline:
        poste.loop.drain()
        time.sleep(0.005)


@pytest.mark.parametrize("connection, badge, level, sentence, action", [
    (CONNECTED, "Connecté", "success", MAIL, ""),
    (Connection(State.CONNECTED), "Connecté", "success", "", ""),
    (Connection(State.SIGNED_OUT), "Poste non connecté", "warning",
     "Connectez-vous pour utiliser l'assistant.", "Se connecter"),
    (EXPIRED, "Connexion expirée", "warning",
     "Reconnectez-vous pour utiliser l'assistant.", "Se reconnecter"),
    (Connection(State.SIGN_IN_UNREACHABLE), "Service de connexion injoignable", "error",
     "Réessayez plus tard.", ""),
    (Connection(State.REFUSED), "Accès refusé par le service IA", "error",
     "Contactez votre support.", ""),
    (Connection(State.UNREACHABLE), "Service IA injoignable", "error",
     "Réessayez plus tard.", ""),
    (Connection(State.NO_SERVICE), "Aucun service IA", "error",
     "Aucun service IA n'est configuré pour ce poste.", ""),
], ids=lambda value: value.state.name.lower() if isinstance(value, Connection) else "")
def test_each_situation_has_its_badge_sentence_and_button(
        connection, badge, level, sentence, action):
    view = _shown(_Poste(connection))
    assert (view.badge, view.level, view.sentence, view.action) == (
        badge, level, sentence, action)
    assert view.reloads and not view.error


@pytest.mark.parametrize("code", i18n.SUPPORTED)
def test_the_situations_can_be_told_apart_in_every_language(code):
    i18n.set_locale(code)
    views = [_shown(_Poste(Connection(state))) for state in State]
    assert len({view.badge for view in views}) == len(State)
    assert not [text for view in views for text in (view.badge, view.sentence, view.action)
                if text.startswith("settings.")]


def test_the_window_opens_before_the_check_ends():
    released = threading.Event()
    poste = _Poste(lambda: released.wait(2) and CONNECTED)

    def user(poste):
        [opening] = poste.views
        assert (opening.badge, opening.level, opening.action) == ("Vérification…", "info", "")
        assert (opening.model, opening.model_known) == ("Vérification…", False)
        released.set()
        poste.until("Connecté")

    poste.open_settings(user)


def test_the_model_comes_with_its_description():
    view = _shown(_Poste(CONNECTED, model=("mistral", "Pour la rédaction")))
    assert (view.model, view.model_known, view.described) == (
        "mistral", True, "Pour la rédaction")


def test_without_a_model_the_window_says_so():
    view = _shown(_Poste(CONNECTED, model=("", "")))
    assert (view.model, view.model_known, view.described) == ("Non disponible", False, "")


def test_a_check_that_breaks_never_leaves_the_window_waiting():
    poste = _Poste(RuntimeError("panne"))
    assert _shown(poste).badge == "Service IA injoignable"
    assert any("panne" in line for line in poste.logged)


def test_a_closed_window_shows_nothing_more():
    released = threading.Event()
    poste = _Poste(lambda: released.wait(2) and CONNECTED)
    poste.open_settings(lambda poste: threading.Timer(0.05, released.set).start())
    assert [view.badge for view in poste.views] == ["Vérification…"]
    assert poste.disposed


def _waits_for_the_user(cancel):
    assert cancel.wait(2)
    return "cancelled_by_user"


def test_a_sign_in_is_shown_then_checked():
    poste, back = _Poste(EXPIRED, CONNECTED), threading.Event()
    poste.browser = lambda cancel: None if back.wait(2) else "timeout"

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        view = poste.view
        assert (view.badge, view.level, view.sentence) == (
            "Connexion en cours…", "info", "Terminez-la dans votre navigateur.")
        assert (view.action, view.cancels, view.reloads) == ("Annuler", True, False)
        assert view.model == "modele"
        back.set()
        poste.until("Connecté")

    poste.open_settings(user)
    assert [view.badge for view in poste.views] == [
        "Vérification…", "Connexion expirée", "Connexion en cours…", "Vérification…", "Connecté"]


def test_cancelling_a_sign_in_brings_the_former_situation_back_at_once():
    poste = _Poste(EXPIRED)
    poste.browser = _waits_for_the_user

    def user(poste):
        before = poste.until("Connexion expirée")
        poste.session.act()
        poste.session.act()
        assert poste.view == before
        _wait_for(lambda: poste.loop.queued)
        poste.loop.drain()
        assert poste.view == before

    poste.open_settings(user)
    assert poste.asked.count("check") == 1


def test_a_session_opened_as_the_user_cancels_is_checked():
    """Le navigateur est revenu juste avant l'annulation : la session est ouverte."""
    poste, cancelled = _Poste(EXPIRED, CONNECTED), threading.Event()
    poste.browser = lambda cancel: None if cancelled.wait(2) else "timeout"

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        _wait_for(lambda: "sign in" in poste.asked)
        poste.session.act()
        cancelled.set()
        poste.until("Connecté")

    poste.open_settings(user)


def test_a_sign_in_waits_for_the_one_just_cancelled_to_end():
    """Le retour du navigateur n'a qu'un port, que la première tient encore."""
    poste, ended, running = _Poste(EXPIRED, CONNECTED), threading.Event(), []

    def browser(cancel):
        running.append(threading.current_thread())
        assert len(running) == 1
        if cancel.is_set() or cancel.wait(0.2):
            ended.wait(2)
        running.pop()
        return "cancelled_by_user" if cancel.is_set() else None

    poste.browser = browser

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        _wait_for(lambda: running)
        poste.session.act()
        poste.session.act()
        time.sleep(0.05)
        ended.set()
        poste.until("Connecté")

    poste.open_settings(user)
    assert poste.asked.count("sign in") == 2


def test_a_reload_waits_for_the_sign_in_just_cancelled_to_end():
    """La session qu'elle a peut-être ouverte compte dans ce que le poste redemande."""
    poste, cancelled = _Poste(EXPIRED, CONNECTED), threading.Event()

    def browser(cancel):
        cancelled.wait(2)
        poste.asked.append("signed in")

    poste.browser = browser

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        _wait_for(lambda: "sign in" in poste.asked)
        poste.session.act()
        poste.session.reload()
        threading.Timer(0.05, cancelled.set).start()
        poste.until("Connecté")

    poste.open_settings(user)
    assert poste.asked[2:] == ["sign in", "signed in", "reload", "check", "model"]


def test_a_reload_still_waiting_when_the_window_closes_asks_nothing():
    poste, ended = _Poste(EXPIRED), threading.Event()
    poste.browser = lambda cancel: ended.wait(2) and "cancelled_by_user"

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        _wait_for(lambda: "sign in" in poste.asked)
        poste.session.act()
        poste.session.reload()
        threading.Timer(0.05, ended.set).start()

    poste.open_settings(user)
    assert "reload" not in poste.asked


def _wait_for(happened):
    deadline = time.monotonic() + 2
    while not happened() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert happened()


def test_a_sign_in_cancelled_before_it_starts_opens_no_browser():
    poste, ended = _Poste(EXPIRED), threading.Event()
    poste.browser = lambda cancel: cancel.wait(2) and ended.wait(2) and "cancelled_by_user"

    def user(poste):
        poste.until("Connexion expirée")
        for _ in range(2):
            poste.session.act()
            _wait_for(lambda: "sign in" in poste.asked)
            poste.session.act()
        ended.set()

    poste.open_settings(user)
    assert poste.asked.count("sign in") == 1


@pytest.mark.parametrize("reason, text", [
    ("timeout", "La connexion n'a pas abouti à temps. Réessayez."),
    ("browser_unavailable", "Aucun navigateur n'a pu être ouvert sur ce poste.\n\n"
                            "Définissez un navigateur par défaut, puis réessayez."),
    ("callback_server_error",
     "Une autre connexion est peut-être déjà en cours. Terminez-la ou annulez-la, puis "
     "réessayez. Si le problème persiste, contactez votre support."),
    ("access_denied", "La connexion a échoué. Contactez votre support."),
    (RuntimeError("motif technique"), "La connexion a échoué. Contactez votre support."),
], ids=["timeout", "no-browser", "already-under-way", "denied", "broken"])
def test_a_failed_sign_in_is_told_beside_the_former_situation(reason, text):
    poste = _Poste(EXPIRED)

    def browser(cancel):
        if isinstance(reason, Exception):
            raise reason
        return reason

    poste.browser = browser

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        view = poste.until("Connexion expirée", error=text)
        assert (view.action, view.reloads) == ("Se reconnecter", True)

    poste.open_settings(user)
    technical = str(reason)
    assert any(technical in line for line in poste.logged)
    assert not any(technical in str(view) for view in poste.views)


def test_the_next_action_takes_the_error_away():
    poste = _Poste(EXPIRED, EXPIRED)
    poste.browser = lambda cancel: "access_denied"

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        poste.until("Connexion expirée", error="La connexion a échoué. Contactez votre support.")
        poste.browser = _waits_for_the_user
        poste.session.act()
        assert poste.view.error == ""
        poste.session.act()
        assert poste.view.error == ""
        poste.session.reload()
        poste.until("Connexion expirée")
        assert poste.view.error == ""

    poste.open_settings(user)


def test_a_reload_asks_the_configuration_then_checks_again():
    poste = _Poste(Connection(State.NO_SERVICE), CONNECTED)

    def user(poste):
        poste.until("Aucun service IA")
        poste.session.reload()
        assert (poste.view.badge, poste.view.sentence) == ("Vérification…", "")
        poste.until("Connecté", error="")

    poste.open_settings(user)
    assert poste.asked == ["check", "model, disconnected", "reload", "check", "model"]


@pytest.mark.parametrize("answer, badge", [
    (lambda: False, "Connecté"), (lambda: 1 / 0, "Service IA injoignable")],
    ids=["no-answer", "broken"])
def test_a_reload_that_fails_is_told_beside_the_state(answer, badge):
    poste = _Poste(CONNECTED, CONNECTED)
    poste.reloads = answer

    def user(poste):
        poste.until("Connecté")
        poste.session.reload()
        poste.until(badge, error="Impossible de recharger la configuration. "
                                 "Réessayez plus tard.")

    poste.open_settings(user)


def test_a_second_click_on_reload_waits_for_the_first_to_end():
    poste, answered = _Poste(CONNECTED, CONNECTED, CONNECTED), threading.Event()
    poste.reloads = lambda: answered.wait(2)

    def user(poste):
        poste.until("Connecté")
        poste.session.reload()
        poste.session.reload()
        answered.set()
        poste.until("Connecté")
        poste.session.reload()
        poste.until("Connecté")

    poste.open_settings(user)
    assert poste.asked.count("reload") == 2


def test_the_configuration_is_not_reloaded_during_a_sign_in():
    poste = _Poste(EXPIRED)
    poste.browser = _waits_for_the_user

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        poste.session.reload()
        assert poste.view.badge == "Connexion en cours…"

    poste.open_settings(user)
    assert "reload" not in poste.asked


def test_closing_the_window_cancels_the_sign_in():
    poste, cancelled = _Poste(EXPIRED), []

    def browser(cancel):
        cancelled.append(cancel.wait(2))
        return "cancelled_by_user"

    poste.browser = browser

    def user(poste):
        poste.until("Connexion expirée")
        poste.session.act()
        _wait_for(lambda: "sign in" in poste.asked)

    poste.open_settings(user)
    assert cancelled == [True]
    assert poste.view.badge == "Connexion en cours…"


def test_a_window_that_breaks_is_taken_away():
    poste = _Poste(CONNECTED)
    with pytest.raises(ZeroDivisionError):
        poste.open_settings(lambda poste: 1 / 0)
    assert poste.disposed

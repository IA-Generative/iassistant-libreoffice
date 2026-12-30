"""La ligne « État de la connexion » d'une fenêtre ouverte."""

import threading

import pytest

from src.mirai import i18n
from src.mirai.shell import status_line
from src.mirai.shell.connection_state import Connection, Service, State, Workstation
from tests.stubs.fake_async_callback import FakeAsyncCallback, FakeUnoContext


class _Window:
    """Une fenêtre ouverte, sa ligne d'état et la boucle d'événements de LibreOffice,
    que joue `events()`."""

    def __init__(self):
        self.shown, self.logged = [], []
        self.loop = FakeAsyncCallback()
        self.line = status_line.StatusLine(
            FakeUnoContext(self.loop), self._show, self.logged.append)

    def _show(self, text, level):
        assert threading.current_thread() is threading.main_thread()
        self.shown.append((text, level))

    def check(self, status=200):
        """Demande une vérification ; le service d'IA ne répond `status` qu'à l'appel
        de la fonction rendue, qui attend la fin de la vérification."""
        released = threading.Event()

        def ask(address, token):
            assert threading.current_thread() is not threading.main_thread()
            assert released.wait(2)
            if isinstance(status, Exception):
                raise status
            return status

        station = Workstation(**{**dict.fromkeys(Workstation._fields, lambda *args: None),
                                 "ask": ask})
        before = set(threading.enumerate())
        self.line.check(station, Service(lambda: "https://ia.example", str, lambda: False))
        [thread] = set(threading.enumerate()) - before

        def answer():
            released.set()
            thread.join(2)
        return answer

    def events(self):
        self.loop.drain()


CHECKING = ("Vérification…", "neutral")


def test_the_line_says_it_checks_then_gives_the_state():
    window = _Window()
    answer = window.check()
    assert window.shown == [CHECKING]
    answer()
    window.events()
    assert window.shown == [CHECKING, ("Connecté", "ok")]


def test_only_the_last_check_asked_for_is_shown():
    window = _Window()
    first, second = window.check(status=500), window.check()
    for answer in (second, first):
        answer()
        window.events()
    assert window.shown == [CHECKING, CHECKING, ("Connecté", "ok")]


def test_a_closed_window_shows_nothing_more():
    window = _Window()
    answer = window.check()
    window.line.close()
    answer()
    window.events()
    assert window.shown == [CHECKING]


def test_a_result_waiting_for_the_main_thread_dies_with_the_window():
    window = _Window()
    window.check()()
    window.line.close()
    window.events()
    assert window.shown == [CHECKING]


def test_a_check_that_breaks_never_leaves_the_line_waiting():
    window = _Window()
    window.check(status=RuntimeError("panne"))()
    window.events()
    assert window.shown[-1] == ("Service IA injoignable. Réessayez plus tard.", "fail")
    assert any("RuntimeError" in line for line in window.logged)


@pytest.mark.parametrize("state, text, level", [
    (State.CONNECTED, "Connecté", "ok"),
    (State.SIGNED_OUT, "Poste non connecté", "warn"),
    (State.EXPIRED, "Connexion expirée", "warn"),
    (State.REFUSED, "Accès refusé par le service IA. Contactez votre support.", "fail"),
    (State.UNREACHABLE, "Service IA injoignable. Réessayez plus tard.", "fail"),
    (State.NO_SERVICE, "Aucun service IA n'est configuré pour ce poste.", "fail"),
    (State.SIGN_IN_UNREACHABLE,
     "Service de connexion injoignable. Réessayez plus tard.", "fail"),
])
def test_each_state_has_its_text(state, text, level):
    assert status_line.described(Connection(state)) == (text, level)


@pytest.mark.parametrize("code", i18n.SUPPORTED)
def test_the_states_can_be_told_apart_in_every_language(code):
    i18n.set_locale(code)
    texts = {status_line.described(Connection(state))[0] for state in State}
    assert len(texts) == len(State)
    assert not any(text.startswith("settings.") for text in texts)


def test_the_mail_address_follows_the_state():
    assert status_line.described(Connection(State.CONNECTED, "agent@ministere.example")) == (
        "Connecté (agent@ministere.example)", "ok")

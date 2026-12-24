"""Renouvellement de la session : un seul à la fois dans le processus, et ceux
qui le trouvent en cours en partagent l'issue."""

import threading

import pytest

from src.mirai.shell import token_refresh


def _renewable():
    return "renouvellement-1"


class _Renewal:
    """Un renouvellement en vol dans son thread, jusqu'à `end(issue)`."""

    def __init__(self, session):
        self._session = session
        self._started = threading.Event()
        self._released = threading.Event()
        self._outcome = None
        self.asked = 0
        self._first = self._caller(self._answer)
        assert self._started.wait(2)

    def _answer(self, _refresh_token):
        self.asked += 1
        self._started.set()
        self._released.wait(2)
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome

    def _ask_again(self, _refresh_token):
        self.asked += 1
        return "autre-jeton"

    def _caller(self, refresh, noticed=None):
        got = []

        def expired():
            if noticed:
                noticed.set()
            return ""

        def call():
            try:
                got.append(self._session.once(expired, _renewable, refresh))
            except ConnectionError as error:
                got.append(error)

        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        return thread, got

    def end(self, outcome, waiting=1):
        """Finit le renouvellement alors que `waiting` appelants l'attendent ;
        rend ce qu'obtiennent le premier appelant, puis les autres."""
        callers = [self._first]
        for _ in range(waiting):
            noticed = threading.Event()
            callers.append(self._caller(self._ask_again, noticed))
            assert noticed.wait(2)
        self._outcome = outcome
        self._released.set()
        for thread, _ in callers:
            thread.join(2)
        return [got[0] for _, got in callers]


def test_a_valid_token_is_given_without_a_renewal():
    assert token_refresh.SessionRefresh().once(
        lambda: "valide", _renewable, pytest.fail) == "valide"


def test_the_token_kept_is_the_one_renewed():
    assert token_refresh.SessionRefresh().once(
        lambda: "", _renewable, "session de {}".format) == "session de renouvellement-1"


def test_without_a_refresh_token_nobody_waits_for_the_renewal_of_another_session():
    """L'utilisateur vient de fermer la session que l'autre appelant renouvelle."""
    session = token_refresh.SessionRefresh()
    renewal = _Renewal(session)
    assert session.once(lambda: "", lambda: "", pytest.fail) is None
    assert renewal.end("neuf", waiting=0) == ["neuf"]


def test_the_callers_that_waited_take_the_token_obtained():
    renewal = _Renewal(token_refresh.SessionRefresh())
    assert renewal.end("neuf", waiting=2) == ["neuf", "neuf", "neuf"]
    assert renewal.asked == 1


def test_the_callers_that_waited_take_the_failure_and_the_next_caller_asks_again():
    """Redemander à tour de rôle additionnerait les attentes."""
    session = token_refresh.SessionRefresh()
    renewal = _Renewal(session)
    assert renewal.end(None, waiting=2) == [None, None, None]
    assert renewal.asked == 1
    assert session.once(lambda: "", _renewable, lambda _: "neuf") == "neuf"


def test_a_renewal_that_raises_gives_no_token_to_those_that_waited_and_blocks_nobody():
    session = token_refresh.SessionRefresh()
    session.once(lambda: "", _renewable, lambda _: "jeton-precedent")
    error = ConnectionError("coupure")
    renewal = _Renewal(session)
    assert renewal.end(error) == [error, None]
    assert renewal.asked == 1
    assert session.once(lambda: "", _renewable, lambda _: "neuf") == "neuf"


@pytest.mark.parametrize("kept, given", [("connexion-recente", "connexion-recente"), ("", None)],
                         ids=["signed-in-meanwhile", "still-expired"])
def test_the_wait_for_a_renewal_is_bounded(monkeypatch, kept, given):
    """Passé le délai, l'appelant prend le jeton gardé entre-temps s'il y en a un,
    et ne demande rien de plus."""
    monkeypatch.setattr(token_refresh, "TOKEN_TIMEOUT_SECONDS", 0.05)
    session = token_refresh.SessionRefresh()
    renewal = _Renewal(session)
    tokens = iter(["", kept])
    assert session.once(lambda: next(tokens), _renewable, pytest.fail) == given
    renewal.end(None, waiting=0)

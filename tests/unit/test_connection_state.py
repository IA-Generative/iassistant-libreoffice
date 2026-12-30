"""L'état de la connexion que montre l'extension : ce que l'assistant obtiendrait
maintenant, une fois réparé ce qui se répare sans l'utilisateur."""

import pytest

from src.mirai.shell import connection_state
from src.mirai.shell.connection_state import Connection, Service, State, Workstation

MAIL = "agent@ministere.example"


class _Poste:
    """Un poste sous Device Management, connecté à Keycloak et enrôlé, dont tout
    marche. Un test le dérègle ; `calls` retient ce que la vérification a demandé."""

    def __init__(self, **state):
        self.calls = []
        self.under_a_dm = True
        self.keycloak = "sso"         # adresse de Keycloak que donne le DM, "" sans Keycloak
        self.session = "session"      # jeton d'accès valide, "" sans session
        self.renewed = ""             # jeton qu'obtient un renouvellement
        self.renewable = True         # jeton de renouvellement encore gardé
        self.enrolled = True
        self.proxy = True             # le DM émet lui-même le jeton du service d'IA
        self.address = "https://dm.example/llm/v1"
        self.dm_token = "jeton-du-dm"
        self.reloaded = {}            # ce que change une réponse de /config, None : silence
        self.pair_accepted = True     # l'enrôlement rend un jeton
        self.statuses = {"jeton-du-dm": 200, "session": 200, "jeton-neuf": 200}
        self.otherwise = 401
        for name, value in state.items():
            assert hasattr(self, name), name
            setattr(self, name, value)

    def _session(self, refused):
        if self.session and self.session != refused:
            return self.session
        if not self.renewable:
            return None
        self.calls.append("renouveler")
        self.session = self.renewed
        return self.session or None

    def _reload(self):
        self.calls.append("recharger")
        for name, value in (self.reloaded or {}).items():
            setattr(self, name, value)
        return self.reloaded is not None

    def _enroll(self):
        self.calls.append("enrôler")
        if self.pair_accepted:
            self.dm_token = "jeton-neuf"

    def _ask(self, address, token):
        self.calls.append(("demander", address, token))
        return self.statuses.get(token, self.otherwise)

    def workstation(self):
        return Workstation(
            under_a_dm=lambda: self.under_a_dm,
            config_ready=lambda: self.calls.append("attendre"), keycloak=lambda: self.keycloak,
            session=self._session, renewable=lambda: self.renewable,
            enrolled=lambda: self.enrolled, reload=self._reload,
            mints_token=lambda: self.proxy, enroll=self._enroll, ask=self._ask,
            email=lambda: MAIL if self.session else None)

    def token(self):
        return self.dm_token or ("" if self.proxy else self.session)

    def check(self, address=None, token=None, of_the_dm=True):
        return connection_state.check(self.workstation(), Service(
            (lambda: self.address) if address is None else lambda: address,
            self.token if token is None else lambda: token, lambda: of_the_dm))

    @property
    def asked(self):
        return [call[1:] for call in self.calls if call[0] == "demander"]


def _keycloak_mode(**state):
    """Un DM qui n'émet pas de jeton : la session sert elle-même au service d'IA."""
    return _Poste(proxy=False, dm_token="", address="https://ia.example/api", **state)


@pytest.mark.parametrize("poste, token", [(_Poste(), "jeton-du-dm"), (_keycloak_mode(), "session")],
                         ids=["dm-proxy", "keycloak"])
def test_connected_once_the_service_accepts_the_token_of_the_assistant(poste, token):
    assert poste.check() == Connection(State.CONNECTED, MAIL)
    assert poste.asked == [(poste.address, token)]
    assert "recharger" not in poste.calls


@pytest.mark.parametrize("status", [200, 204, 404, 405])
def test_a_service_without_a_list_of_models_has_accepted_the_request(status):
    poste = _Poste(statuses={"jeton-du-dm": status})
    assert poste.check().state is State.CONNECTED
    assert len(poste.asked) == 1


@pytest.mark.parametrize("make", [_Poste, _keycloak_mode], ids=["dm-proxy", "keycloak"])
@pytest.mark.parametrize("lacking, state", [
    ({"renewable": False, "enrolled": False}, State.SIGNED_OUT),
    ({"renewable": False}, State.EXPIRED),
    ({"renewable": True}, State.SIGN_IN_UNREACHABLE),
], ids=["never-enrolled", "keycloak-refused", "keycloak-silent"])
def test_without_a_session_the_service_is_not_even_asked(make, lacking, state):
    poste = make(session="", **lacking)
    assert poste.check() == Connection(state)
    assert poste.asked == []


def test_a_device_management_without_keycloak_needs_no_session():
    poste = _Poste(keycloak="", session="", proxy=False)
    assert poste.check() == Connection(State.CONNECTED)


@pytest.mark.parametrize("status", [None, 500, 502, 429, 302])
def test_a_service_that_does_not_answer_the_request_is_unreachable(status):
    poste = _Poste(statuses={}, otherwise=status)
    assert poste.check() == Connection(State.UNREACHABLE)
    assert len(poste.asked) == 2


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("make", [_Poste, _keycloak_mode], ids=["dm-proxy", "keycloak"])
def test_a_fresh_token_still_refused_is_a_refused_access(make, status):
    poste = make(statuses={}, otherwise=status, renewed="session-neuve")
    assert poste.check() == Connection(State.REFUSED)


def test_a_renewed_session_still_refused_is_a_refused_access_even_with_a_silent_dm():
    poste = _keycloak_mode(statuses={}, renewed="session-neuve", reloaded=None)
    assert poste.check() == Connection(State.REFUSED)


@pytest.mark.parametrize("answered, state", [({}, State.NO_SERVICE), (None, State.UNREACHABLE)],
                         ids=["dm-answers", "dm-silent"])
def test_no_address_means_no_service_only_when_the_dm_says_so(answered, state):
    poste = _Poste(address="", reloaded=answered)
    assert poste.check() == Connection(state)
    assert poste.asked == []


@pytest.mark.parametrize("poste, repaired_by", [
    (_Poste(address="", reloaded={"address": "https://dm.example/llm/v1"}), ["recharger"]),
    (_Poste(statuses={"jeton-neuf": 200}, reloaded={"dm_token": "jeton-neuf"}), ["recharger"]),
    (_Poste(dm_token="", reloaded={"dm_token": "jeton-du-dm"}), ["recharger"]),
    (_Poste(dm_token=""), ["recharger", "enrôler"]),
    (_Poste(statuses={"jeton-neuf": 200}, reloaded={"dm_token": ""}), ["recharger", "enrôler"]),
    (_keycloak_mode(statuses={"session-neuve": 200}, renewed="session-neuve"),
     ["recharger", "renouveler"]),
    (_Poste(session="", renewed="session"), ["renouveler"]),
    (_Poste(session="", reloaded={"keycloak": "nouveau-sso", "renewed": "session"}),
     ["renouveler", "recharger", "renouveler"]),
], ids=["address-learnt", "token-renewed", "token-missing", "pair-expired", "pair-revoked",
        "session-refused-by-the-service", "session-expired", "keycloak-moved"])
def test_what_repairs_itself_is_repaired_before_an_error_is_shown(poste, repaired_by):
    assert poste.check() == Connection(State.CONNECTED, MAIL)
    assert [call for call in poste.calls if isinstance(call, str)] == ["attendre", *repaired_by]


def test_each_repair_is_tried_only_once():
    poste = _Poste(dm_token="", pair_accepted=False)
    assert poste.check().state is State.UNREACHABLE
    assert poste.calls.count("recharger") == poste.calls.count("enrôler") == 1


@pytest.mark.parametrize("dm_token", ["", "jeton-du-dm"], ids=["no-token", "old-token"])
def test_a_refusal_the_silent_device_management_could_not_repair_is_unreachable(dm_token):
    """Sans jeton neuf, le refus du service ne dit rien des droits de l'utilisateur."""
    poste = _Poste(dm_token=dm_token, reloaded=None, statuses={})
    assert poste.check().state is State.UNREACHABLE
    assert "enrôler" not in poste.calls


def test_a_session_is_no_longer_required_once_the_dm_gives_up_keycloak():
    poste = _Poste(session="", renewable=False, reloaded={"keycloak": ""})
    assert poste.check() == Connection(State.CONNECTED)


@pytest.mark.parametrize("answered", [{}, None], ids=["dm-answers", "dm-silent"])
def test_a_silent_keycloak_is_waited_for_only_once(answered):
    poste = _Poste(session="", reloaded=answered)
    assert poste.check() == Connection(State.SIGN_IN_UNREACHABLE)
    assert poste.calls == ["attendre", "renouveler", "recharger"]


def test_a_service_open_to_all_needs_no_token_from_the_device_management():
    poste = _Poste(dm_token="", pair_accepted=False, statuses={"": 200})
    assert poste.check() == Connection(State.CONNECTED, MAIL)


def test_a_session_ended_by_keycloak_shows_once_the_service_refuses_it():
    poste = _keycloak_mode(statuses={})

    def refused_by_keycloak(refused):
        if refused:
            poste.renewable = False
            return None
        return poste.session

    poste._session = refused_by_keycloak
    assert poste.check() == Connection(State.EXPIRED)


def test_a_refused_session_that_cannot_be_renewed_has_expired():
    poste = _keycloak_mode(statuses={}, renewable=False)
    assert poste.check() == Connection(State.EXPIRED)


def test_keycloak_learnt_from_the_reloaded_configuration_asks_for_a_session():
    poste = _Poste(keycloak="", session="", renewable=False, enrolled=False, address="",
                   reloaded={"keycloak": "sso", "address": "https://dm.example/llm/v1"})
    assert poste.check() == Connection(State.SIGNED_OUT)


@pytest.mark.parametrize("status, state", [
    (200, State.CONNECTED), (404, State.CONNECTED), (401, State.REFUSED),
    (500, State.UNREACHABLE), (None, State.UNREACHABLE)])
def test_a_service_of_the_user_needs_neither_session_nor_repair(status, state):
    poste = _Poste(session="", renewable=False, statuses={"cle": status})
    assert poste.check("https://ia.utilisateur/v1", "cle", of_the_dm=False) == Connection(state)
    assert poste.calls == ["attendre", ("demander", "https://ia.utilisateur/v1", "cle")]


def test_a_version_without_device_management_never_asks_the_one_it_used_to_have():
    poste = _Poste(under_a_dm=False, session="", statuses={}, otherwise=401)
    assert poste.check(token="cle") == Connection(State.REFUSED)
    assert poste.calls == ["attendre", ("demander", poste.address, "cle")]


def test_no_address_typed_is_no_service():
    assert _Poste().check("", "", of_the_dm=False) == Connection(State.NO_SERVICE)


def test_a_key_typed_for_the_service_of_the_dm_needs_no_token_from_it():
    poste = _Poste(dm_token="", statuses={"cle-saisie": 200})
    assert poste.check(token="cle-saisie").state is State.CONNECTED
    assert "enrôler" not in poste.calls


def test_a_check_no_longer_wanted_stops_at_its_next_step():
    poste = _Poste()
    wanted = iter([True] * 4)
    station = connection_state.while_wanted(poste.workstation(), lambda: next(wanted, False))
    with pytest.raises(connection_state.NoLongerWanted):
        connection_state.check(station, Service(
            lambda: poste.address, poste.token, lambda: True))
    assert poste.asked == []

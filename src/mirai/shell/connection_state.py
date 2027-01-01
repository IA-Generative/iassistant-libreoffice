"""État de la connexion : ce que l'assistant obtiendrait du service d'IA maintenant.

La session d'abord, quand le Device Management utilise Keycloak, puis une demande au
service d'IA avec le jeton de l'assistant. Une erreur n'est rendue qu'après une
tentative de réparer ce qui se répare sans l'utilisateur. La vérification attend le
réseau et n'ouvre jamais le navigateur : elle se lance d'une tâche de fond.
"""

import time
from collections.abc import Callable
from enum import Enum, auto
from typing import Any, NamedTuple

from .. import local_config
from . import token_refresh

# Une récupération de configuration ou un enrôlement déjà lancés par une autre tâche.
RUNNING_TASK_WAIT_SECONDS = 60


class State(Enum):
    CONNECTED = auto()
    SIGNED_OUT = auto()
    EXPIRED = auto()
    SIGN_IN_UNREACHABLE = auto()
    REFUSED = auto()
    UNREACHABLE = auto()
    NO_SERVICE = auto()


class Connection(NamedTuple):
    state: State
    email: str | None = None


class Service(NamedTuple):
    """Le service d'IA à vérifier, relu à chaque demande : une réparation change son
    adresse et son jeton."""

    address: Callable[[], str]
    token: Callable[[], str]
    of_the_dm: Callable[[], bool]


class Workstation(NamedTuple):
    """Ce que la vérification demande au poste."""

    under_a_dm: Callable[[], bool]
    config_ready: Callable[[], Any]
    keycloak: Callable[[], Any]
    session: Callable[[str], str | None]
    renewable: Callable[[], bool]
    enrolled: Callable[[], bool]
    reload: Callable[[], bool]
    gives_token: Callable[[], bool]
    enroll: Callable[[], Any]
    ask: Callable[[str, str], int | None]
    email: Callable[[], str | None]


class NoLongerWanted(Exception):
    """Plus personne n'attend le résultat de la vérification."""


def while_wanted(station, wanted):
    """`station` dont chaque étape s'interrompt dès que `wanted()` est faux."""
    def guarded(step):
        def run(*args):
            if not wanted():
                raise NoLongerWanted
            return step(*args)
        return run
    return Workstation(*map(guarded, station))


def check(station, service):
    """La connexion telle que la laisse au plus une réparation de chaque sorte."""
    station.config_ready()
    if not (station.under_a_dm() and service.of_the_dm()):
        return Connection(_answer(station, service))
    state = _state_under_the_dm(station, service)
    return Connection(state, station.email() if state is State.CONNECTED else None)


def _state_under_the_dm(station, service):
    keycloak, refused = station.keycloak(), ""
    lacking = _lacking_session(station)
    if not lacking and (service.token() or not station.gives_token()):
        state = _answer(station, service)
        if state is State.CONNECTED:
            return state
        if state is State.REFUSED and station.renewable():
            refused = service.token()

    dm_answered = station.reload()
    # Un Keycloak qui vient d'échouer donnerait la même réponse, après la même attente.
    if not lacking or station.keycloak() != keycloak:
        lacking = _lacking_session(station, refused)
    if lacking:
        return lacking
    if dm_answered and _lacks_token(station, service):
        station.enroll()
    state = _answer(station, service)
    if state is State.NO_SERVICE and not dm_answered:
        return State.UNREACHABLE
    # Tant que le DM peut encore donner un autre jeton, un refus ne dit rien des droits
    # de l'utilisateur.
    if state is State.REFUSED and (not dm_answered or _lacks_token(station, service)):
        return State.UNREACHABLE
    return state


def _lacking_session(station, refused=""):
    """Ce qui empêche d'avoir une session Keycloak, ou None. Le jeton `refused`, que
    le service d'IA vient de refuser, ne compte plus pour une session valide."""
    if not station.keycloak() or station.session(refused):
        return None
    if station.renewable():
        return State.SIGN_IN_UNREACHABLE
    return State.EXPIRED if station.enrolled() else State.SIGNED_OUT


def _lacks_token(station, service):
    """Le DM garde pour les postes enrôlés un jeton que celui-ci n'a pas : l'assistant
    présente sa session à la place, ou rien."""
    return station.gives_token() and service.token() in ("", station.session(""))


def _answer(station, service):
    address = service.address()
    if not address:
        return State.NO_SERVICE
    status = station.ask(address, service.token())
    if status in (401, 403):
        return State.REFUSED
    # Un service qui ne publie pas la liste de ses modèles a accepté le jeton.
    if status is not None and (200 <= status < 300 or status in (404, 405)):
        return State.CONNECTED
    return State.UNREACHABLE


def workstation(job):
    """Le poste de `job`, un MainJob."""
    def read(key):
        return job._get_config_from_file(key, "")

    def config():
        return job._fetch_config() or {}

    def keycloak():
        endpoints = job._keycloak_endpoints(config())
        client = token_refresh.refresh_payload("", job._keycloak_config(config()), read)
        return (endpoints, client) if all(endpoints) else None

    def gives_token():
        settings = local_config.select_settings(config()) or {}
        return job._llm_proxy_mode() or bool(settings.get("_auth_notice"))

    def config_ready():
        job._wait_for_config("settings", span=None, ask=True)
        # Une connexion vient peut-être de lancer l'enrôlement qui donnera le jeton.
        job.runtime.background_enrollment_settled()

    def reload():
        return reload_config(job) is not None

    def enroll():
        # Le DM révoque une paire quand il émet la suivante : pas de second
        # enrôlement à côté de celui que /config vient peut-être de lancer.
        if job._relay_recovery_in_progress:
            _wait_while(lambda: job._relay_recovery_in_progress)
        else:
            job._ensure_device_management_state(force_enroll=True)

    def email():
        access_token = str(read("access_token")).strip()
        return job._token_email(access_token, allow_network=False) if access_token else None

    return Workstation(
        under_a_dm=job._device_management_enabled,
        config_ready=config_ready,
        keycloak=keycloak,
        session=lambda refused: job._ensure_access_token(
            config(), interactive=False, refused=refused),
        renewable=lambda: bool(str(read("refresh_token")).strip()),
        enrolled=lambda: job._as_bool(read("enrolled")),
        reload=reload,
        gives_token=gives_token,
        enroll=enroll,
        ask=job._models_status,
        email=email)


def reload_config(job):
    """La configuration redemandée au Device Management, ou None. Une récupération déjà
    en route ferait échouer celle-ci : elle passe d'abord."""
    _wait_while(lambda: job._config_refresh_in_progress or job._fetching_config)
    return job._fetch_config(force=True)


def _wait_while(running):
    deadline = time.monotonic() + RUNNING_TASK_WAIT_SECONDS
    while running() and time.monotonic() < deadline:
        time.sleep(0.1)

"""L'état de la connexion à l'écran : une vérification en tâche de fond, son
résultat montré sur le thread principal."""

from ..i18n import t as _t
from . import connection_state
from .connection_state import Connection, State
from .latest_task import LatestTask


def described(connection):
    """Texte de l'état et sa gravité (`ok`, `warn` ou `fail`)."""
    text, level = {
        State.CONNECTED: (_t("settings.status_connected"), "ok"),
        State.SIGNED_OUT: (_t("settings.status_signed_out"), "warn"),
        State.EXPIRED: (_t("settings.status_expired"), "warn"),
        State.SIGN_IN_UNREACHABLE: (_t("settings.status_sign_in_unreachable"), "fail"),
        State.REFUSED: (_t("settings.status_refused"), "fail"),
        State.UNREACHABLE: (_t("settings.status_unreachable"), "fail"),
        State.NO_SERVICE: (_t("settings.status_no_service"), "fail"),
    }[connection.state]
    return (f"{text} ({connection.email})" if connection.email else text), level


class StatusLine:
    """Le temps d'une fenêtre. `show(texte, gravité)` écrit dans ses contrôles, toujours
    sur le thread principal ; `neutral` est la gravité de l'attente. Seule compte la
    dernière vérification demandée, et plus aucune une fois la fenêtre fermée."""

    def __init__(self, ctx, show, log):
        self._task = LatestTask(ctx, log)
        self._show = show
        self._log = log

    def check(self, station, service):
        self._show(_t("settings.status_checking"), "neutral")
        self._task.start(
            lambda wanted: connection_state.check(
                connection_state.while_wanted(station, wanted), service),
            self._conclude, broken=Connection(State.UNREACHABLE))

    def close(self):
        self._task.close()

    def _conclude(self, connection):
        self._log(f"Connection state: {connection.state.name}")
        self._show(*described(connection))

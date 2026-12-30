"""L'état de la connexion à l'écran : une vérification en tâche de fond, son
résultat montré sur le thread principal."""

import threading

from ..core.ui_thread import MainThreadDispatcher
from ..i18n import t as _t
from . import connection_state
from .connection_state import Connection, State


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
        self._dispatcher = MainThreadDispatcher(ctx, log)
        self._show = show
        self._log = log
        self._wanted = None

    def check(self, station, service):
        self._show(_t("settings.status_checking"), "neutral")
        self._wanted = request = object()
        threading.Thread(target=self._run, args=(request, station, service),
                         name="mirai-connection", daemon=True).start()

    def close(self):
        self._wanted = None
        self._dispatcher.close()

    def _run(self, request, station, service):
        try:
            connection = connection_state.check(
                connection_state.while_wanted(station, lambda: self._wanted is request), service)
        except connection_state.NoLongerWanted:
            return
        except Exception as exc:
            self._log(f"Connection check failed: {type(exc).__name__}: {exc}")
            connection = Connection(State.UNREACHABLE)
        self._log(f"Connection state: {connection.state.name}")
        self._dispatcher.post(lambda: self._conclude(request, connection))

    def _conclude(self, request, connection):
        if self._wanted is request:
            self._show(*described(connection))

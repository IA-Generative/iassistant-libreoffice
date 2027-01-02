"""La fenêtre Paramètres d'une version normale : la situation qu'elle montre, et ce que
font ses boutons.

Le réseau et le navigateur s'attendent en tâche de fond. La session et sa fenêtre ne
changent que sur le thread principal.
"""

import threading
from collections.abc import Callable
from typing import NamedTuple

from ..i18n import t as _t
from ..log_setup import log_to_file
from ..ui.settings_window import SettingsWindow, View
from . import connection_state, model_list, sign_in
from .connection_state import Connection, State
from .latest_task import LatestTask
from .open_url import open_url
from .settings_endpoint import SettingsEndpoint


class Model(NamedTuple):
    """Le modèle dont se sert l'assistant ; un nom vide quand aucun n'est connu."""

    name: str = ""
    description: str = ""


class Services(NamedTuple):
    """Ce que la fenêtre demande au poste, toujours d'une tâche de fond."""

    # L'état de la connexion ; s'interrompt quand l'appel qu'il reçoit rend faux.
    check: Callable[[Callable[[], bool]], Connection]
    # Le modèle ; reçoit vrai quand le service d'IA peut en donner la description.
    model: Callable[[bool], Model]
    # Vrai quand le Device Management a répondu.
    reload: Callable[[], bool]
    # Le motif de l'échec, ou None une fois la session ouverte. Reçoit l'événement qui
    # annule l'attente, et de quoi exécuter une fonction sur le thread principal.
    sign_in: Callable[[threading.Event, Callable], str | None]


def _situation(connection):
    """Badge, gravité, phrase et bouton d'un état de la connexion."""
    return {
        State.CONNECTED: (
            _t("settings.status_connected"), "success", connection.email or "", ""),
        State.SIGNED_OUT: (
            _t("settings.status_signed_out"), "warning",
            _t("settings.say_sign_in"), _t("settings.sign_in")),
        State.EXPIRED: (
            _t("settings.status_expired"), "warning",
            _t("settings.say_sign_in_again"), _t("settings.sign_in_again")),
        State.SIGN_IN_UNREACHABLE: (
            _t("settings.badge_sign_in_unreachable"), "error", _t("settings.say_retry"), ""),
        State.REFUSED: (
            _t("settings.badge_refused"), "error", _t("settings.say_support"), ""),
        State.UNREACHABLE: (
            _t("settings.badge_unreachable"), "error", _t("settings.say_retry"), ""),
        State.NO_SERVICE: (
            _t("settings.badge_no_service"), "error", _t("settings.status_no_service"), ""),
    }[connection.state]


def _sign_in_error(reason):
    if reason == "timeout":
        return _t("settings.error_sign_in_timeout")
    if reason == "browser_unavailable":
        return _t("msg.no_browser")
    if reason == "callback_server_error":
        # Le port du retour est pris ou refusé, le plus souvent par une connexion
        # demandée ailleurs, comme celle du démarrage.
        return _t("settings.error_sign_in_busy")
    return _t("settings.error_sign_in")


class SettingsSession:
    """De l'ouverture de la fenêtre à sa fermeture. `browser`, un verrou du processus,
    est tenu le temps d'une connexion : le retour du navigateur n'a qu'un port."""

    def __init__(self, ctx, services, log, browser):
        self._services = services
        self._log = log
        self._task = LatestTask(ctx, log)
        self._window = None
        checking = _t("settings.status_checking")
        # La dernière situation établie, où ramène une connexion qui n'aboutit pas.
        self._settled = View(checking, "info", model=checking, model_known=False)
        self._cancel = None
        self._reloading = False
        self._browser = browser

    def run(self, window, parent):
        self._window = window
        try:
            window.open(parent)
            self._check()
            window.execute()
        finally:
            if self._cancel:
                self._cancel.set()
            self._task.close()
            window.dispose()

    def act(self):
        """Le bouton de la situation : se connecter, ou annuler la connexion en cours."""
        if self._cancel:
            self._cancel.set()
            self._cancel = None
            self._window.show(self._settled)
            return
        self._cancel = cancel = threading.Event()
        self._settled = self._settled._replace(error="")
        self._window.show(self._settled._replace(
            badge=_t("settings.badge_signing_in"), level="info",
            sentence=_t("settings.say_signing_in"), action=_t("common.cancel"),
            cancels=True, reloads=False))
        self._task.start(lambda _wanted: self._sign_in(cancel),
                         lambda reason: self._signed_in(cancel, reason), broken="broken")

    def reload(self):
        if self._cancel or self._reloading:
            return
        self._reloading = True
        self._show_checking()
        self._task.start(self._reload, self._reloaded,
                         broken=(False, Connection(State.UNREACHABLE), Model()))

    def _check(self):
        self._show_checking()
        self._task.start(self._look, lambda found: self._settle(*found),
                         broken=(Connection(State.UNREACHABLE), Model()))

    def _show_checking(self):
        self._window.show(self._settled._replace(
            badge=_t("settings.status_checking"), level="info", sentence="", action="",
            error=""))

    def _look(self, wanted):
        connection = self._services.check(wanted)
        self._log(f"Connection state: {connection.state.name}")
        return connection, self._services.model(connection.state is State.CONNECTED)

    def _settle(self, connection, model, error=""):
        badge, level, sentence, action = _situation(connection)
        self._settled = View(
            badge, level, sentence, action, model=model.name or _t("settings.model_unknown"),
            model_known=bool(model.name), described=model.description, error=error)
        self._window.show(self._settled)

    def _sign_in(self, cancel):
        with self._browser:
            if cancel.is_set():
                return "cancelled_by_user"
            reason = self._services.sign_in(cancel, self._task.dispatcher.call)
        if reason:
            self._log(f"Settings sign-in failed: {reason}")
        return reason

    def _signed_in(self, cancel, reason):
        self._cancel = None
        if not reason:
            self._check()
        elif not cancel.is_set():
            self._settled = self._settled._replace(error=_sign_in_error(reason))
            self._window.show(self._settled)

    def _reload(self, wanted):
        # Une connexion annulée à l'instant a pu aboutir : la vérification la verra.
        with self._browser:
            answered = wanted() and self._services.reload()
        return answered, *self._look(wanted)

    def _reloaded(self, found):
        answered, connection, model = found
        self._reloading = False
        self._settle(connection, model, "" if answered else _t("settings.error_reload"))


def services_of(job):
    """Les services du poste de `job`, un MainJob."""
    service = SettingsEndpoint(job._config_sources(), job._effective_api_token).service("", "")

    def check(wanted):
        return connection_state.check(
            connection_state.while_wanted(connection_state.workstation(job), wanted), service)

    def model(connected):
        descriptions = {}
        if connected:
            address = str(job.get_config("llm_base_urls", "http://127.0.0.1:5000"))
            models, descriptions = job._fetch_models(
                address, str(job.get_config("llm_api_tokens", "")), include_info=True,
                describe=model_list.description)
            # Sans modèle du Device Management, l'assistant prend le premier de cette liste.
            if models:
                job.runtime.model_lists.remember(address, models)
        name = str(job.get_config("llm_default_models", "") or "")
        return Model(name, descriptions.get(name, ""))

    def reload():
        return connection_state.reload_config(job) is not None

    def open_session(cancel, on_main_thread):
        client, _ = sign_in.client_of(job, job._fetch_config() or {})
        if not client:
            return "no_keycloak_client"

        def browse(url):
            return not cancel.is_set() and open_url(
                job.ctx, url,
                lambda opening: on_main_thread(lambda: cancel.is_set() or opening()))

        opened, error = sign_in.open_session(
            job, client, cancel_event=cancel, browse=browse,
            wanted=lambda: not cancel.is_set())
        if not opened:
            return error or "no_token"
        job._ensure_device_management_state_async()
        return None

    return Services(check, model, reload, open_session)


def open_settings(job):
    """Ouvre la fenêtre et rend la main à sa fermeture."""
    def create(service):
        return job.ctx.getServiceManager().createInstanceWithContext(service, job.ctx)

    session = SettingsSession(
        job.ctx, services_of(job), log_to_file, job.runtime.settings_browser)
    frame = create("com.sun.star.frame.Desktop").getCurrentFrame()
    session.run(
        SettingsWindow(job.ctx, create("com.sun.star.awt.Toolkit"), session.act, session.reload),
        frame.getContainerWindow() if frame else None)

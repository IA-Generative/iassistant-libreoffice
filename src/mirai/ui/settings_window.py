"""La fenêtre Paramètres d'une version normale : l'état de la connexion, le modèle, et
de quoi recharger la configuration.

Elle montre une `View` et transmet les gestes ; ce qu'il y a à montrer se décide
ailleurs. Thread principal seulement.
"""

from typing import NamedTuple

from ..i18n import t as _t
from . import dsfr
from . import dsfr_components as components

WIDTH = 520
_MARGIN = 24
_GAP = 16
_DESCRIPTION_LINES = 3


class View(NamedTuple):
    """Ce que la fenêtre montre. `action` est le libellé du bouton de la situation,
    sans bouton s'il est vide ; `cancels` dit qu'il interrompt ce qui est en cours."""

    badge: str
    level: str
    sentence: str = ""
    action: str = ""
    cancels: bool = False
    model: str = ""
    model_known: bool = True
    described: str = ""
    error: str = ""
    reloads: bool = True


class SettingsWindow:
    """S'ouvre, montre une première vue, puis s'exécute jusqu'à sa fermeture."""

    def __init__(self, uno_ctx, toolkit, on_action, on_reload):
        page = components.Page(uno_ctx, toolkit, _t("app.title"), WIDTH)
        self._page = page
        self._connection_title = page.text("connection", components.TITLE)
        self._badge = page.badge("state")
        self._sentence = page.text("sentence", components.BODY)
        self._action = page.button("action", on_action)
        self._model_title = page.text("model_title", components.TITLE)
        self._model = page.text("model", components.STRONG)
        self._description = page.text(
            "description", components.SMALL_MENTION, lines=_DESCRIPTION_LINES)
        self._error = page.message("error")
        self._reload = page.button("reload", on_reload, icon=components.REFRESH)
        self._close = page.button("close", None)
        row = (self._reload.width(_t("settings.reload")) + _GAP
               + self._close.width(_t("common.close")))
        page.width = max(WIDTH, row + 2 * _MARGIN)
        self._inner = page.width - 2 * _MARGIN
        self._parent = None

    @property
    def dialog(self):
        return self._page.dialog

    def open(self, parent):
        self._parent = parent
        self._page.open(parent)
        self._close.focus()

    def show(self, view):
        left, width = _MARGIN, self._inner
        y = _MARGIN + self._connection_title.show(
            _t("settings.section_status"), left, _MARGIN, width) + 8
        # Un badge tient dans une ligne un peu plus haute que lui.
        y += self._badge.show(view.badge, view.level, left, y) + 2 + 8
        y = self._show_line(self._sentence, view.sentence, y)
        y = self._show_action(view, y)
        y += 24
        y += self._model_title.show(_t("settings.model_title"), left, y, width) + 8
        y += self._model.show(view.model, left, y, width,
                              components.STRONG if view.model_known else components.MENTION)
        y = self._show_line(self._description, view.described, y)
        y = self._show_error(view.error, y + 32)
        self._show_row(view, y)
        height = y + components.BUTTON_HEIGHT + _MARGIN
        self._page.resize(height)
        if self._parent is not None:
            dsfr.centre_on_document(self.dialog, self._parent,
                                    self._page.px(self._page.width), self._page.px(height))
            # Une seule fois : l'utilisateur a pu déplacer la fenêtre depuis.
            self._parent = None

    def execute(self):
        self.dialog.execute()

    def dispose(self):
        self.dialog.dispose()

    def _show_line(self, text, content, y):
        """Un texte absent garde sa ligne : rien ne bouge quand il arrive."""
        return y + max(text.show(content, _MARGIN, y, self._inner), components.LINE)

    def _show_action(self, view, y):
        if not view.action:
            # Le clavier ne reste pas sur un bouton qui disparaît.
            if self._action.focused:
                self._close.focus(ringed=self._action.ringed)
            self._action.hide()
            return y
        self._action.show(view.action, "secondary" if view.cancels else "primary",
                          _MARGIN, y + _GAP)
        return y + _GAP + components.BUTTON_HEIGHT

    def _show_error(self, error, y):
        if not error:
            self._error.hide()
            return y
        return y + self._error.show(error, _MARGIN, y, self._inner) + _GAP

    def _show_row(self, view, y):
        self._reload.show(_t("settings.reload"), "tertiary", _MARGIN, y)
        self._reload.enable(view.reloads)
        label = _t("common.close")
        self._close.show(label, "secondary",
                         self._page.width - _MARGIN - self._close.width(label), y)

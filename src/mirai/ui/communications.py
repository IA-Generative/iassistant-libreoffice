"""Dialogue « Informations MIrAI » : ce que le Device Management a à dire à
l'utilisateur, une communication par page, en texte brut."""

import contextlib
import re

import unohelper
from com.sun.star.awt import XActionListener

from ..i18n import t as _t
from . import dsfr

WIDTH, HEIGHT = 520, 340
_MARGIN = 20
_TITLE_HEIGHT = 40
_BUTTON_WIDTH, _BUTTON_HEIGHT = 96, 28
_GAP = 8


_FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})")
_QUOTE = re.compile(r"^[ \t]*(>[ \t]?)+")
_RULE = re.compile(r"[ \t]*([-*_][ \t]*){3,}$")
_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+")
_BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+")
_CODE = re.compile(r"`([^`]+)`")
# Une marque d'emphase colle à son texte et ne touche aucun mot par l'extérieur :
# « *.docx et *.xlsx », « 5*3 » ou « nom_de_fichier » n'en sont pas. La longueur
# du passage est bornée : sans cela, une longue ligne semée de marques jamais
# refermées se lit en temps quadratique, sur le thread principal.
_EMPHASIS = [re.compile(rf"(?<!\w){mark}(?=\S)(.{{1,200}}?)(?<=\S){mark}(?!\w)")
             for mark in (r"\*{3}", "_{3}", r"\*{2}", "_{2}", "~~", r"\*", "_")]


def _plain_line(line):
    line = _QUOTE.sub("", line)
    if _RULE.match(line):
        return ""
    line = _BULLET.sub(r"\1• ", _HEADING.sub("", line))
    # Les morceaux de rang impair sont du code : ils restent tels qu'écrits.
    parts = _CODE.split(line)
    for index in range(0, len(parts), 2):
        for emphasis in _EMPHASIS:
            parts[index] = emphasis.sub(r"\1", parts[index])
    return "".join(parts)


def _plain_text(markdown):
    """Le corps d'une communication sans sa syntaxe Markdown : le dialogue
    n'affiche que du texte. Un lien reste tel qu'il est écrit."""
    lines, fenced = [], False
    for line in markdown.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        else:
            lines.append(line if fenced else _plain_line(line))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class _Click(unohelper.Base, XActionListener):
    def __init__(self, action):
        self._action = action

    def actionPerformed(self, _event):
        self._action()

    def disposing(self, _event):
        pass


class _Pages:
    """La page à l'écran, et les communications dont la page a été affichée."""

    def __init__(self, communications, controls, models):
        self._communications = communications
        self._controls = controls
        self._models = models
        self._index = 0
        self.read = []

    def turn(self, step):
        self.display(self._index + step)

    def display(self, index):
        last = len(self._communications) - 1
        if not 0 <= index <= last:
            return
        self._index = index
        item = self._communications[index]
        if item["id"] not in self.read:
            self.read.append(item["id"])
        self._models["title"].Label = item["title"]
        # Un contrôle doté d'un peer ne se repeint que par setText().
        self._controls["body"].setText(_plain_text(item["body"]))
        self._models["counter"].Label = f"{index + 1} / {last + 1}"
        self._models["previous"].Enabled = index > 0
        self._models["next"].Enabled = index < last


def _build(dialog, model, font):
    controls, models = {}, {}

    def add(name, kind, x, y, width, height, props):
        controls[name], models[name] = dsfr.add_control(
            dialog, model, name, kind, x, y, width, height, {"FontName": font, **props})

    inner = WIDTH - 2 * _MARGIN
    body_top = _MARGIN + _TITLE_HEIGHT + _GAP
    buttons_top = HEIGHT - _MARGIN - _BUTTON_HEIGHT
    add("title", "FixedText", _MARGIN, _MARGIN, inner, _TITLE_HEIGHT, {
        "MultiLine": True, "FontHeight": 11, "FontWeight": 150.0,
        "TextColor": dsfr.TOKENS["primary"]})
    add("body", "Edit", _MARGIN, body_top, inner, buttons_top - _GAP - body_top, {
        "MultiLine": True, "ReadOnly": True, "VScroll": True, "Border": 0, "FontHeight": 9,
        "BackgroundColor": dsfr.TOKENS["bg"], "TextColor": dsfr.TOKENS["text_body"]})
    # De vrais boutons, pas les FixedText cliquables de la palette : ils se
    # parcourent au clavier, seul moyen de tourner la page sans souris.
    add("previous", "Button", _MARGIN, buttons_top, _BUTTON_WIDTH, _BUTTON_HEIGHT, {
        "Label": _t("communications.previous"), "FontHeight": 9})
    add("next", "Button", _MARGIN + _BUTTON_WIDTH + _GAP, buttons_top,
        _BUTTON_WIDTH, _BUTTON_HEIGHT, {"Label": _t("communications.next"), "FontHeight": 9})
    add("counter", "FixedText", _MARGIN + 2 * (_BUTTON_WIDTH + _GAP), buttons_top, 60,
        _BUTTON_HEIGHT, {"FontHeight": 9, "VerticalAlign": 1,
                         "TextColor": dsfr.TOKENS["text_mention"]})
    add("close", "Button", WIDTH - _MARGIN - _BUTTON_WIDTH, buttons_top,
        _BUTTON_WIDTH, _BUTTON_HEIGHT, {
            "Label": _t("communications.close"), "FontHeight": 9, "DefaultButton": True})
    return controls, models


def _centre_on_document(dialog, parent_window):
    try:
        area = parent_window.getPosSize()
        if area.Width > 0 and area.Height > 0:
            dialog.setPosSize(area.X + max(0, (area.Width - WIDTH) // 2),
                              area.Y + max(0, (area.Height - HEIGHT) // 3), 0, 0, dsfr.POS)
    except Exception:
        pass          # fenêtre sans géométrie exploitable : le toolkit place le dialogue


def show(shell, communications):
    """Affiche `communications` ([{id, title, body}]), une par page, et rend à
    la fermeture du dialogue les identifiants de celles dont la page a été
    affichée. Modal : s'appelle sur le thread principal."""
    uno_ctx = shell.uno_ctx
    toolkit = shell.toolkit()
    dialog, model = dsfr.make_dialog(uno_ctx, _t("communications.title"), WIDTH, HEIGHT)
    # La mise en page est fixe : agrandir le cadre laisserait le contenu en place.
    with contextlib.suppress(Exception):
        model.Sizeable = False
    controls, models = _build(dialog, model, dsfr.probe_font(toolkit))
    pages = _Pages(communications, controls, models)
    # Gardés ici : UNO ne retient pas les listeners Python.
    listeners = {"previous": _Click(lambda: pages.turn(-1)), "next": _Click(lambda: pages.turn(1)),
                 "close": _Click(dialog.endExecute)}
    for name, listener in listeners.items():
        controls[name].addActionListener(listener)

    frame = uno_ctx.getServiceManager().createInstanceWithContext(
        "com.sun.star.frame.Desktop", uno_ctx).getCurrentFrame()
    parent_window = frame.getContainerWindow() if frame else None
    try:
        dialog.createPeer(toolkit, parent_window)
        if parent_window is not None:
            _centre_on_document(dialog, parent_window)
        pages.display(0)
        dialog.execute()
    finally:
        dialog.dispose()
    return pages.read

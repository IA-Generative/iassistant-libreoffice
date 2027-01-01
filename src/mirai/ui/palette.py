"""Palette universelle MIrAI — fenêtre de prompt non modale, style DSFR.

Point d'entrée unique de l'assistant : prompt libre + chips des fonctions
fréquentes + fil de conversation persisté + journal d'actions optionnel
(séquence des outils proposés puis exécutés, façon agent).

Layout MESURÉ : les positions/tailles ne sont jamais estimées en pixels fixes
— après création du peer, chaque contrôle texte est dimensionné via
getPreferredSize() (tailles réelles de rendu, HiDPI/Retina compris) et le
reste est dérivé d'un facteur d'échelle. Invariant : relancer _layout() est
toujours sûr (repli du journal, etc.).

Threading : le run entier vit dans un thread worker ; le thread principal
retourne immédiatement à la boucle d'événements de LibreOffice, qui reste donc
utilisable pendant toute la génération (frappe, défilement, autre document).
Tout ce qui touche UNO — document, contrôles, undo — repasse par
`MainThreadDispatcher` (core/ui_thread.py). Le drapeau `busy` interdit deux
runs simultanés ; `_cancel` permet d'arrêter celui en cours.
"""

import threading
import time

import unohelper
from com.sun.star.awt import XKeyListener, XMouseListener

try:
    from com.sun.star.awt import XCallback
except Exception:
    class XCallback:  # stub hors LO (tests)
        pass

try:
    from com.sun.star.view import XSelectionChangeListener as _XSelectionChangeListener
except Exception:
    _XSelectionChangeListener = None

try:
    from com.sun.star.awt import XTopWindowListener as _XTopWindowListener
except Exception:
    _XTopWindowListener = None

try:
    from com.sun.star.awt import XItemListener as _XItemListener
except Exception:
    _XItemListener = None

from ..core import (
    capabilities,
    clickable,
    doc_analysis,
    doc_rewrite,
    prompts,
    selection_info,
    suggestions,
    telemetry_steps,
    whole_document,
)
from ..core import presets as presets_module
from ..core.context import ToolContext
from ..core.conversation import ConversationStore
from ..core.links import target_url
from ..core.llm_client import LLMClient
from ..core.orchestrator import Orchestrator, RunObserver, error_message, is_outage
from ..core.progress import RunProgress
from ..core.registry import ToolRegistry
from ..core.sinks import PaletteSink
from ..core.tools import register_all
from ..core.ui_thread import DispatcherClosed, MainThreadDispatcher
from ..i18n import t as _t
from . import dsfr

try:
    from com.sun.star.awt.Key import ESCAPE as KEY_ESCAPE
    from com.sun.star.awt.Key import RETURN as KEY_RETURN
except Exception:
    KEY_RETURN, KEY_ESCAPE = 1280, 1281

TOOL_LABELS = {
    "writer_get_selection": "tool.writer_get_selection",
    "writer_get_document_map": "tool.writer_get_document_map",
    "writer_replace_paragraphs": "tool.writer_replace_paragraphs",
    "writer_replace_selection": "tool.writer_replace_selection",
    "writer_insert_text": "tool.writer_insert_text",
    "writer_find_replace": "tool.writer_find_replace",
    "calc_get_selection": "tool.calc_get_selection",
    "calc_read_range": "tool.calc_read_range",
    "calc_get_sheet_overview": "tool.calc_get_sheet_overview",
    "calc_write_cells": "tool.calc_write_cells",
    "calc_write_result_column": "tool.calc_write_result_column",
    "calc_set_formula": "tool.calc_set_formula",
    "calc_fill_formula_down": "tool.calc_fill_formula_down",
}

_open_palette = [None]   # singleton de session

FLUSH_INTERVAL_S = 0.12   # cadence maximale des mises à jour d'affichage
FLUSH_CHARS = 80          # ou dès qu'on a accumulé ce nombre de caractères
PULSE_INTERVAL_S = 0.2    # cadence d'animation de la jauge d'activité

# Zone basse : quatre contenus, un seul rectangle. L'identifiant sert aussi de
# nom de contrôle (« response » est créé dans _build, hors de la boucle).
# « Conversation » : le fil de l'application du document actif, restauré
# d'une session à l'autre.
TABS = (("response", "tab.conversation"),
        ("suggestions", "tab.suggestions"),
        ("reasoning", "tab.reasoning"),
        ("journal", "tab.actions"))

REASONING_PANE = "reasoning"
BOTTOM_PANES = tuple(tab_id for tab_id, _ in TABS)

# Liens distribués par le DM (config.links) que la palette sait montrer, dans
# l'ordre d'affichage : les rôles sont fixés ici, libellés et destinations
# viennent du serveur (contrat DM §4.2 bis). Un rôle absent de la config n'a
# pas de ligne. La liste est relue à chaque construction de la palette.
LINK_IDS = ("search-portal", "beta-feedback")

# Le retour d'un run doit se VOIR : une ligne de statut colorée selon l'issue.
STATUS_COLORS = {
    "neutral": dsfr.TOKENS["text_mention"],
    "error":   dsfr.TOKENS["error"],
    "warning": dsfr.TOKENS["warning"],
    "success": dsfr.TOKENS["success"],
}


def _bilan_line(summary):
    """Libellé court et ton du bilan d'un run, selon son issue."""
    if summary.get("written"):
        return _t("palette.status_written"), "success"
    if summary.get("ok"):
        return _t("palette.done"), "success"
    if is_outage(summary.get("reason") or ""):
        return _t("palette.status_failed"), "error"
    return _t("palette.status_unwritten"), "warning"


def _pipeline_summary(message):
    """Résumé d'un bouton d'action : son bilan dit s'il a écrit ou s'il
    n'avait rien à changer, et une erreur du modèle porte son code."""
    if isinstance(message, presets_module.Written):
        return {"ok": True, "written": True, "bilan": message}
    if isinstance(message, presets_module.Unchanged):
        return {"ok": True, "bilan": message}
    reason = message.code if isinstance(message, presets_module.Failed) else "not_written"
    return {"ok": False, "reason": reason, "bilan": message}


class _WindowCloser(unohelper.Base,
                    *([_XTopWindowListener] if _XTopWindowListener else [])):
    """Ferme la palette quand l'utilisateur clique la croix de la fenêtre.

    Un `UnoControlDialog` non modal ne se ferme PAS tout seul : la croix émet
    `windowClosing` et attend que quelqu'un agisse. Sans ce listener, le bouton
    de fermeture est inopérant — la fenêtre reste à l'écran quoi qu'on fasse.

    `windowActivated` sert de filet à l'indicateur de sélection : en Writer le
    listener de sélection ne se déclenche pas toujours sur un simple
    déplacement du curseur ; revenir sur la palette relit la cible.
    """

    def __init__(self, palette):
        self._palette = palette

    def windowClosing(self, _event):
        self._palette.close()

    def windowActivated(self, _event):
        self._palette.heal_if_stuck()
        self._palette.refresh_selection_label()

    # Le reste de l'interface : rien à faire, mais UNO exige les méthodes.
    def windowOpened(self, _event):
        pass

    def windowClosed(self, _event):
        pass

    def windowMinimized(self, _event):
        pass

    def windowNormalized(self, _event):
        pass

    def windowDeactivated(self, _event):
        pass

    def disposing(self, _event):
        pass


try:
    from com.sun.star.awt import XWindowListener as _XWindowListener
except Exception:
    _XWindowListener = None


class _ResizeWatcher(unohelper.Base,
                     *([_XWindowListener] if _XWindowListener else [])):
    """Relance le layout sur la taille RÉELLE du peer après redimensionnement.

    Sans cela, `Sizeable` agrandit le cadre mais les contrôles restent à leur
    place : la fenêtre grandit, son contenu non.
    """

    def __init__(self, palette):
        self._palette = palette

    def windowResized(self, event):
        self._palette.on_resized(event.Width, event.Height)

    def windowMoved(self, _event):
        pass

    def windowShown(self, _event):
        pass

    def windowHidden(self, _event):
        pass

    def disposing(self, _event):
        pass


class _AppendModeListener(unohelper.Base,
                          *([_XItemListener] if _XItemListener else [])):
    """Retient le choix « ajouter à la suite » dès que la case change."""

    def __init__(self, palette):
        self._palette = palette

    def itemStateChanged(self, event):
        self._palette.set_append_mode(bool(getattr(event, "Selected", 0)))

    def disposing(self, _event):
        pass


class _SelectionWatcher(unohelper.Base,
                        *([_XSelectionChangeListener]
                          if _XSelectionChangeListener else [])):
    """Suit la sélection du document — en PUSH, jamais en polling.

    LibreOffice livre `selectionChanged` sur le thread principal : on peut donc
    écrire dans les contrôles depuis le callback sans marshalling.
    """

    def __init__(self, palette):
        self._palette = palette

    def selectionChanged(self, _event):
        self._palette.refresh_selection_label()

    def disposing(self, _event):
        self._palette.detach_selection_watcher()


def _writer_targets(model):
    """(texte sélectionné, texte du paragraphe courant) — jamais d'exception.

    Le paragraphe courant, lu seulement sans sélection, sert aux suggestions.
    """
    selected = paragraph = ""
    try:
        selected = model.CurrentController.getSelection().getByIndex(0).getString()
    except Exception:
        selected = ""
    if not selected.strip():
        try:
            view_cursor = model.CurrentController.getViewCursor()
            text = view_cursor.getText()
            cursor = text.createTextCursorByRange(view_cursor)
            cursor.gotoStartOfParagraph(False)
            cursor.gotoEndOfParagraph(True)
            paragraph = cursor.getString()
        except Exception:
            paragraph = ""
    return selected, paragraph


def _calc_selection_sample(model, max_values=40):
    """(nombre de cellules, échantillon de valeurs) — jamais d'exception."""
    try:
        selection = model.CurrentController.Selection
        area = selection.getRangeAddress()
        rows = abs(area.EndRow - area.StartRow) + 1
        cols = abs(area.EndColumn - area.StartColumn) + 1
        sheet = model.CurrentController.ActiveSheet
        values = []
        for row in range(area.StartRow, area.EndRow + 1):
            for col in range(area.StartColumn, area.EndColumn + 1):
                if len(values) >= max_values:
                    return rows * cols, values
                text = sheet.getCellByPosition(col, row).getString()
                if text:
                    values.append(text)
        return rows * cols, values
    except Exception:
        return 0, []


def _friendly_error(exc):
    """Traduit une panne technique en phrase actionnable pour l'utilisateur."""
    text = str(exc)
    if "401" in text or "Unauthorized" in text or "Missing credentials" in text:
        return _t("palette.err_token")
    if "timeout" in text.lower() or "timed out" in text.lower():
        return _t("palette.err_timeout")
    if "thread principal n'a pas répondu" in text:
        return _t("palette.err_busy")
    return _t("palette.err_generic", text=text)


class _DeltaCoalescer:
    """Regroupe les fragments du flux avant de les envoyer au thread principal.

    Sans ce tampon, un flux rapide poste un événement UNO par token et sature
    la file du thread principal — l'application redevient molle alors même
    qu'on vient de la libérer. On ne publie donc qu'au plus toutes les
    ~120 ms, ou dès ~80 caractères accumulés.
    """

    def __init__(self, flush):
        self._flush = flush
        self._pending = []
        self._chars = 0
        self._last_flush = 0.0

    def add(self, text):
        if not text:
            return
        self._pending.append(text)
        self._chars += len(text)
        now = time.monotonic()
        if self._chars >= FLUSH_CHARS or (now - self._last_flush) >= FLUSH_INTERVAL_S:
            self.flush(now)

    def flush(self, now=None):
        """Publie ce qui est en attente. Sûr même si rien n'a été accumulé."""
        if not self._pending:
            return
        text = "".join(self._pending)
        self._pending = []
        self._chars = 0
        self._last_flush = now if now is not None else time.monotonic()
        self._flush(text)

    def reset(self):
        self._pending = []
        self._chars = 0
        self._last_flush = 0.0


class _DeferredCall(unohelper.Base, XCallback):
    """Exécute fn dans un événement utilisateur PROPRE (AsyncCallback).

    INVARIANT : ne jamais lancer un run LLM directement depuis un listener
    souris/clavier — le pompage processEventsToIdle depuis un dispatch
    imbriqué gèle l'UI et peut aborter LibreOffice (std::terminate dans
    DispatchUserEvents). On sort du dispatch courant avant de travailler.
    """

    def __init__(self, fn):
        self._fn = fn

    def notify(self, data):
        try:
            self._fn()
        except Exception:
            pass


class _KeyHandler(unohelper.Base, XKeyListener):
    def __init__(self, on_return, on_escape):
        self._on_return = on_return
        self._on_escape = on_escape

    def keyPressed(self, event):
        try:
            if event.KeyCode == KEY_RETURN and not (event.Modifiers & 1):
                self._on_return()
            elif event.KeyCode == KEY_ESCAPE:
                self._on_escape()
        except Exception:
            pass

    def keyReleased(self, event):
        pass

    def disposing(self, event):
        pass


class _PaneClickHandler(unohelper.Base, XMouseListener):
    """Clic dans une zone de texte : reporte la ligne cliquée dans la saisie.

    On lit la position au RELÂCHEMENT et non à l'appui : c'est le clic qui
    déplace le curseur, donc à `mousePressed` la position est encore l'ancienne
    et on rapporterait la ligne précédemment cliquée.
    """

    def __init__(self, control, on_pick):
        self._control = control
        self._on_pick = on_pick

    def mouseReleased(self, _event):
        try:
            self._on_pick(self._control.getSelection().Min)
        except Exception:
            pass

    def mousePressed(self, _event):
        pass

    def mouseEntered(self, _event):
        pass

    def mouseExited(self, _event):
        pass


def _stop_line():
    """Rendu d'un arrêt voulu : ni le glyphe des erreurs, ni celui des succès."""
    return "⏹ " + _t("run.stopped")


class _JournalObserver(RunObserver):
    """Alimente le journal d'actions de la palette (optionnel, repliable)."""

    def __init__(self, palette):
        self._palette = palette
        self.lines = []
        self.acted = False    # un outil a-t-il agi pendant CE run ?

    def _tool_label(self, call):
        key = TOOL_LABELS.get(call.name)
        return _t(key) if key else call.name

    def _capabilities(self):
        """Libellés des outils réellement disponibles ici, sans doublon."""
        try:
            specs = self._palette.registry.list_tools(self._palette.app)
        except Exception:
            return []
        labels = []
        for spec in specs:
            label = _t(TOOL_LABELS.get(spec.name, spec.name))
            if label not in labels:
                labels.append(label)
        return labels

    def _render(self):
        self._palette.set_journal_text("\n".join(self.lines))

    def on_run_start(self, mode):
        self.lines = [_t("palette.mode_tools", mode=mode)]
        self.acted = False
        self._render()

    def on_tool_calls(self, calls):
        for call in calls:
            self.lines.append(f"⏳ {self._tool_label(call)}…")
        self._render()

    def on_tool_result(self, call, result, duration_ms):
        icon = "✓" if result.ok else "✗"
        label = self._tool_label(call)
        self.acted = True
        for index in range(len(self.lines) - 1, -1, -1):
            if self.lines[index] == f"⏳ {label}…":
                self.lines[index] = f"{icon} {label} ({duration_ms} ms)"
                break
        else:
            self.lines.append(f"{icon} {label} ({duration_ms} ms)")
        if not result.ok and result.error:
            self.lines.append(f"   ↳ {result.error[:120]}")
        self._render()

    def on_final(self, text):
        """Run terminé SANS qu'aucun outil n'ait agi : le dire explicitement.

        Sans cette trace, une demande que l'assistant ne sait pas satisfaire
        — « sauvegarde le document », alors qu'aucun outil de sauvegarde
        n'existe — se solde par une réponse en texte et un onglet Actions vide.
        L'utilisateur ne peut alors pas distinguer trois situations très
        différentes : l'action a eu lieu, elle a échoué, ou la capacité
        n'existe pas. On lève le doute, et on annonce ce qui est faisable ici.
        """
        if self.acted:
            return
        self.lines.append(_t("palette.no_action"))
        labels = self._capabilities()
        if labels:
            self.lines.append(_t("palette.capabilities", tools=", ".join(labels)))
        self._render()

    def on_error(self, code, message):
        self.lines.append(f"⚠ {message}")
        self._render()

    def on_stop(self):
        self.lines.append(_stop_line())
        self._render()


class AssistantPalette:
    def __init__(self, uno_ctx, shell, app):
        self.uno_ctx = uno_ctx
        self.shell = shell
        self.app = app                      # "writer" | "calc" à l'ouverture
        self.busy = False
        self.active_tab = self._restore_tab(shell)
        self._bottom_height = 0        # ajusté par le redimensionnement
        self._current_exchange = []    # tour en cours, affiché en tête du fil
        self._history_cache = None     # historique relu seulement quand il change
        self._history_app = app        # application dont le fil est affiché
        self._exchange_app = app       # application du tour en cours
        self._journal_lines = []       # onglet « Actions » du run courant
        self._tab_before_reasoning = None   # onglet à restaurer en refermant
        self._analysis_text = ""       # analyse du document, quand elle arrive
        self._analysis_running = False  # une seule analyse à la fois
        self._analysis_generation = 0  # change à chaque invalidation
        self._analysis_base = ""       # socle statique, repli si l'analyse échoue
        self._title_shown = ""         # dernier titre posé (évite le clignotement)
        self.append_mode = self._restore_append_mode(shell)
        self._progress = None          # jauge du run en cours
        self._bilan = None             # bilan du dernier run, tant qu'il est affiché
        self._pulse = None             # thread d'animation de la jauge
        self._width = 0                # largeur courante (0 = pas encore mesurée)
        self._height = 0
        self._base_bottom_h = 0        # hauteur de zone basse au premier layout
        self._natural_height = 0       # hauteur totale au premier layout
        self._min_width = 0            # largeur qui garde les chips sur UNE ligne
        self._scale = 1.0
        self._laying_out = False       # garde anti-réentrance (_layout → setPosSize)
        self._window_closer = None
        self.registry = register_all(ToolRegistry())
        self.conversation = ConversationStore(shell.data_dir(), can_write=shell.can_write)
        self.dialog = None
        self._models = {}
        self._handlers = []                 # garde les listeners vivants (GC)
        self._chip_names = []
        self._link_names = []               # lignes de liens DM du pied (ordre d'affichage)
        # Exécution non bloquante : le run vit dans un worker, tout ce qui
        # touche UNO repasse par le dispatcher (voir core/ui_thread.py).
        self.dispatcher = MainThreadDispatcher(uno_ctx, log=shell.log)
        self._worker = None
        self._cancel = None
        self._run_ctx = None                # ToolContext du run en cours
        self._delta_buffer = _DeltaCoalescer(self._flush_deltas)
        self._selection_watcher = None      # (listener, contrôleur) — garde vivante
        # Usage de la session : compté en mémoire, envoyé en UNE fois à la
        # fermeture. Un span par clic d'onglet saturerait l'envoi — côté
        # coquille, une trace coûte une requête HTTP et un thread.
        self._opened_at = time.monotonic()
        self._closed = False
        self._session = {"runs": 0, "tabs": 0, "suggestions": 0,
                         "reasoning": 0, "clears": 0, "append_toggles": 0}
        self._last_refusal = ""             # anti-rafale sur Entrée martelée
        self._build()

    def _build(self):
        toolkit = self.shell.toolkit()
        font = dsfr.probe_font(toolkit)

        app_label = "Writer" if self.app == "writer" else "Calc"
        dialog, model = dsfr.make_dialog(
            self.uno_ctx, _t("palette.title"), 640, 560)
        self.dialog = dialog

        _, header_model = dsfr.add_control(
            dialog, model, "header", "FixedText", 0, 0, 640, 40, {
                "Label": _t("palette.header", app=app_label),
                "BackgroundColor": dsfr.TOKENS["primary"],
                "TextColor": dsfr.TOKENS["text_inverted"],
                "FontName": font, "FontHeight": 7, "FontWeight": 150.0,
                "VerticalAlign": 1,
            })
        self._models["header"] = header_model

        for preset in presets_module.presets_for(self.app):
            name = f"chip_{preset.id}"
            control, _chip_model = dsfr.add_chip(
                dialog, model, name, preset.label, 0, 0, 100, 28, font,
                on_click=(lambda p=preset: self._on_chip(p)))
            self._chip_names.append(name)
            self._handlers.append(control)

        # Indicateur de sélection : ce sur quoi l'action va porter, en direct.
        _, selection_model = dsfr.add_control(
            dialog, model, "selection", "FixedText", 0, 0, 100, 18, {
                "Label": "",
                "TextColor": dsfr.TOKENS["text_mention"],
                "FontName": font, "FontHeight": 7,
            })
        self._models["selection"] = selection_model

        prompt_control, prompt_model = dsfr.add_control(
            dialog, model, "prompt", "Edit", 0, 0, 100, 56, {
                "MultiLine": True, "AutoVScroll": True,
                "FontName": font, "FontHeight": 7,
                "TextColor": dsfr.TOKENS["text_body"],
                # Champ DSFR : fond contraste + bordure sombre, bien visible
                "BackgroundColor": dsfr.TOKENS["bg_contrast"],
                "Border": 2, "BorderColor": dsfr.TOKENS["text_body"],
                "HelpText": _t("palette.prompt_help"),
            })
        self._models["prompt"] = prompt_model

        _, status_model = dsfr.add_control(
            dialog, model, "status", "FixedText", 0, 0, 100, 18, {
                "Label": "",
                "TextColor": dsfr.TOKENS["text_mention"],
                "FontName": font, "FontHeight": 7,
            })
        self._models["status"] = status_model

        reasoning_control, reasoning_toggle = dsfr.add_control(
            dialog, model, "reasoning_toggle", "FixedText", 0, 0, 20, 18, {
                "Label": "",
                "TextColor": dsfr.TOKENS["primary"],
                "FontName": font, "FontHeight": 8,
                "HelpText": _t("palette.reasoning_help"),
            })
        self._models["reasoning_toggle"] = reasoning_toggle
        reasoning_handler = dsfr.ClickHandler(
            reasoning_toggle, on_click=self.toggle_reasoning,
            fg=dsfr.TOKENS["primary"], fg_hover=dsfr.TOKENS["primary_hover"])
        reasoning_control.addMouseListener(reasoning_handler)
        self._handlers.append(reasoning_handler)

        # Deux écoles chez les utilisateurs : remplacer la sélection, ou
        # ajouter le résultat à la suite entre marqueurs pour comparer avant de
        # décider. On ne tranche pas : on laisse choisir, et le choix est
        # mémorisé d'une session à l'autre.
        _, append_model = dsfr.add_control(
            dialog, model, "append_mode", "CheckBox", 0, 0, 150, 18, {
                "Label": _t("palette.append_label"),
                "State": 1 if self.append_mode else 0,
                "FontName": font, "FontHeight": 7,
                "TextColor": dsfr.TOKENS["text_mention"],
                "HelpText": _t("palette.append_help"),
            })
        self._models["append_mode"] = append_model
        append_handler = _AppendModeListener(self)
        dialog.getControl("append_mode").addItemListener(append_handler)
        self._handlers.append(append_handler)

        _, send_model = dsfr.add_primary_button(
            dialog, model, "send", _t("palette.send"), 0, 0, 120, 32, font,
            self._on_send)
        self._models["send"] = send_model

        _, response_model = dsfr.add_control(
            dialog, model, "response", "Edit", 0, 0, 100, 200, {
                "MultiLine": True, "ReadOnly": True, "VScroll": True,
                "FontName": font, "FontHeight": 7,
                "TextColor": dsfr.TOKENS["text_body"],
                "BackgroundColor": dsfr.TOKENS["bg_alt"],
                "Border": 2, "BorderColor": dsfr.TOKENS["border"],
            })
        self._models["response"] = response_model
        response_click = _PaneClickHandler(
            dialog.getControl("response"),
            lambda offset: self._pick_from_pane("response", offset))
        dialog.getControl("response").addMouseListener(response_click)
        self._handlers.append(response_click)

        # Zone basse : un seul rectangle pour les quatre contenus (« response »
        # créé plus haut), basculés par setVisible() : empiler quatre zones
        # ferait exploser la hauteur.
        for name, color, background in (
            ("suggestions", dsfr.TOKENS["text_body"], dsfr.TOKENS["bg_accent"]),
            ("journal", dsfr.TOKENS["text_mention"], dsfr.TOKENS["bg_accent"]),
            (REASONING_PANE, dsfr.TOKENS["text_mention"], dsfr.TOKENS["bg_alt"]),
        ):
            control, control_model = dsfr.add_control(
                dialog, model, name, "Edit", 0, 0, 100, 100, {
                    "MultiLine": True, "ReadOnly": True, "VScroll": True,
                    "FontName": font, "FontHeight": 7,
                    "TextColor": color, "BackgroundColor": background,
                    "Border": 2, "BorderColor": dsfr.TOKENS["border"],
                })
            self._models[name] = control_model
            control.setVisible(False)
            # Conversation et Suggestions sont rejouables d'un clic : la ligne
            # cliquée remonte dans la zone de saisie. Le journal d'actions et
            # le raisonnement, eux, ne sont pas des demandes.
            if name == "suggestions":
                pane_handler = _PaneClickHandler(
                    control, lambda offset, n=name: self._pick_from_pane(n, offset))
                control.addMouseListener(pane_handler)
                self._handlers.append(pane_handler)

        # Onglets : des FixedText cliquables (pas de UnoControlTabPageContainer,
        # capricieux et peu stylable). L'onglet actif porte la couleur accent.
        for tab_id, key in TABS:
            name = f"tab_{tab_id}"
            control, tab_model = dsfr.add_control(
                dialog, model, name, "FixedText", 0, 0, 90, 16, {
                    "Label": _t(key),
                    "TextColor": dsfr.TOKENS["text_mention"],
                    "FontName": font, "FontHeight": 7,
                })
            self._models[name] = tab_model
            handler = dsfr.ClickHandler(
                tab_model, on_click=(lambda t=tab_id: self._on_tab_click(t)),
                fg=dsfr.TOKENS["text_mention"], fg_hover=dsfr.TOKENS["primary_hover"])
            control.addMouseListener(handler)
            self._handlers.append(handler)

        # Réglages / À propos / Documentation vivent UNIQUEMENT dans le menu
        # 🤖 MIrAI : la fenêtre ne garde que ce qui sert à travailler. Seuls les
        # liens distribués par le DM s'y ajoutent : le menu, statique
        # (Addons.xcu), ne peut pas les porter.
        dsfr.add_link(dialog, model, "link_clear", _t("palette.new_conversation"),
                      0, 0, 120, 16, font, self._on_clear)
        _, hint_model = dsfr.add_control(
            dialog, model, "hint", "FixedText", 0, 0, 120, 16, {
                "Label": _t("palette.hint"),
                "TextColor": dsfr.TOKENS["text_mention"],
                "FontName": font, "FontHeight": 6, "Align": 2,
            })
        self._models["hint"] = hint_model
        self._add_dm_links(dialog, model, font)

        # La palette est une fenêtre POSSÉDÉE par la fenêtre de document (sur
        # macOS elle la suit et ne peut pas quitter son écran). Passer `None` en
        # parent ne change rien : VCL rattache alors le dialogue à la fenêtre
        # active. On garde donc le parent explicite, prévisible et qui tient la
        # palette au-dessus du document. Une fenêtre réellement indépendante
        # demanderait `toolkit.createWindow` (WindowDescriptor TOP) ; voir
        # `bring_to_front` pour ce qui est faisable sans cette refonte.
        frame = self.uno_ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", self.uno_ctx).getCurrentFrame()
        parent_window = frame.getContainerWindow() if frame else None
        dialog.createPeer(toolkit, parent_window)

        self._layout()

        # On s'ouvre toujours SUR la fenêtre de document — c'est là que regarde
        # l'utilisateur.
        if parent_window is not None:
            try:
                ps = parent_window.getPosSize()
                x = ps.X + max(0, (ps.Width - self._width) // 2)
                y = ps.Y + max(0, (ps.Height - self._height) // 3)
                # Un parent qui rend des coordonnées relatives (0,0) placerait
                # la palette dans le coin de l'écran principal, hors du champ de
                # vision sur une configuration à plusieurs écrans. Dans ce cas
                # on laisse le toolkit décider plutôt que de viser à l'aveugle.
                if ps.Width > 0 and ps.Height > 0:
                    dialog.setPosSize(x, y, 0, 0, dsfr.POS)
            except Exception:
                pass

        send_handler = _KeyHandler(self._on_send, lambda: None)
        prompt_control.addKeyListener(send_handler)
        self._handlers.append(send_handler)

        # Échap ferme la palette quel que soit le contrôle qui a le focus.
        escape_handler = _KeyHandler(lambda: None, self.close)
        self._handlers.append(escape_handler)
        for control in dialog.getControls():
            try:
                control.addKeyListener(escape_handler)
            except Exception:
                pass          # enregistrement du listener refusé : sans gravité

        # La croix de la fenêtre : sans listener, elle ne ferme RIEN.
        self._attach_window_closer()

        self._render_conversation()

    def _attach_window_closer(self):
        """Branche fermeture et redimensionnement sur le peer (après createPeer)."""
        if _XTopWindowListener is not None:
            try:
                closer = _WindowCloser(self)
                self.dialog.addTopWindowListener(closer)
                self._handlers.append(closer)   # référence vivante (GC)
                self._window_closer = closer
            except Exception as exc:
                self.shell.log(f"[palette] listener de fenêtre indisponible : {exc}")
        if _XWindowListener is not None:
            try:
                resizer = _ResizeWatcher(self)
                self.dialog.addWindowListener(resizer)
                self._handlers.append(resizer)
            except Exception as exc:
                self.shell.log(f"[palette] redimensionnement indisponible : {exc}")

    def on_resized(self, width, height):
        """Réagit à un redimensionnement : toute la hauteur gagnée va en bas.

        Les bornes empêchent d'écraser la ligne de chips (largeur minimale
        calculée au premier layout) ou de faire disparaître la zone basse.
        """
        if self._laying_out:
            return                     # _layout() appelle setPosSize : pas de boucle
        width = max(width, self._min_width or 0)
        extra = height - self._natural_height
        self._bottom_height = max(int(70 * self._scale), self._base_bottom_h + extra)
        self._width = width
        self._laying_out = True
        try:
            self._layout(width=width)
        finally:
            self._laying_out = False
        self._save_geometry()

    def _save_geometry(self):
        """Mémorise position et taille pour la prochaine ouverture."""
        try:
            ps = self.dialog.getPosSize()
            self.shell.set_config(
                "assistant_window_rect", f"{ps.X},{ps.Y},{ps.Width},{ps.Height}")
        except Exception:
            pass          # préférence d'affichage : jamais bloquant

    def _restore_geometry(self):
        """Restaure la géométrie mémorisée, si elle est encore plausible."""
        try:
            raw = str(self.shell.get_config("assistant_window_rect", "") or "")
            x, y, width, height = (int(part) for part in raw.split(","))
        except Exception:
            return
        if width < 200 or height < 150:
            return                     # valeur aberrante : on garde le défaut
        try:
            self.dialog.setPosSize(x, y, width, height, dsfr.POSSIZE)
            self.on_resized(width, height)
        except Exception:
            pass

    def _preferred(self, name):
        try:
            return self.dialog.getControl(name).getPreferredSize()
        except Exception:
            return None

    def _place(self, name, x, y, w, h):
        control = self.dialog.getControl(name)
        if control is not None:
            control.setPosSize(int(x), int(y), int(w), int(h), dsfr.POSSIZE)

    def _layout(self, width=None):
        """Positionne tout à partir des tailles réelles de rendu.

        `width` force la largeur (redimensionnement) ; sinon on repart de la
        largeur naturelle calculée à l'échelle du rendu.
        """
        # Échelle dérivée de la hauteur réelle d'une chip (HiDPI-safe)
        chip_prefs = {}
        line_h = 18
        for name in self._chip_names:
            pref = self._preferred(name)
            if pref is not None:
                chip_prefs[name] = pref
                line_h = max(line_h, pref.Height)
        scale = min(max(1.0, line_h / 16.0), 2.0)

        margin = int(10 * scale)
        gap = int(6 * scale)
        chip_h = int(line_h + 6 * scale)
        width = int(width or self._width or 500 * scale)
        self._width = width

        # Bandeau
        header_pref = self._preferred("header")
        header_h = int((header_pref.Height if header_pref else 20) + 10 * scale)
        self._place("header", 0, 0, width, header_h)
        y = header_h + gap

        # Chips avec retour à la ligne, largeur = taille préférée + padding
        x = margin
        for name in self._chip_names:
            pref = chip_prefs.get(name)
            w = int((pref.Width if pref else 90) + 12 * scale)
            if x + w > width - margin and x > margin:
                x = margin
                y += chip_h + gap
            self._place(name, x, y, w, chip_h)
            x += w + gap
        y += chip_h + int(8 * scale)

        # Indicateur de sélection — sous les chips, au-dessus du prompt : c'est
        # la réponse au « sur quoi ça va porter ? » posée avant de cliquer.
        selection_h = int(line_h + 2 * scale)
        self._place("selection", margin, y, width - 2 * margin, selection_h)
        y += selection_h + int(4 * scale)

        # Prompt (≈ 3 lignes de texte)
        prompt_h = int(line_h * 2 + 12 * scale)
        self._place("prompt", margin, y, width - 2 * margin, prompt_h)
        y += prompt_h + gap

        # Statut + bouton Envoyer (largeur mesurée)
        send_pref = self._preferred("send")
        send_w = int((send_pref.Width if send_pref else 100) + 22 * scale)
        send_h = int(line_h + 10 * scale)
        self._place("send", width - margin - send_w, y, send_w, send_h)
        append_pref = self._preferred("append_mode")
        append_w = int((append_pref.Width if append_pref else 130) + 24 * scale)
        append_x = width - margin - send_w - gap - append_w
        self._place("append_mode", append_x, y + (send_h - line_h) // 2,
                    append_w, line_h)
        # « ⓘ » collé à la fin du statut : c'est là que le regard se pose
        # pendant un run, et il ne prend de la place que s'il est actif.
        toggle_w = int(18 * scale)
        status_w = max(0, append_x - margin - gap - toggle_w)
        self._place("status", margin, y + (send_h - line_h) // 2,
                    status_w, line_h)
        self._place("reasoning_toggle", margin + status_w,
                    y + (send_h - line_h) // 2, toggle_w, line_h)
        y += send_h + int(8 * scale)

        # Zone basse : les quatre contenus occupent EXACTEMENT le même
        # rectangle ; seul l'onglet actif est visible. Toute la hauteur gagnée
        # au redimensionnement lui revient — le reste garde sa taille.
        bottom_h = max(int(70 * scale), self._bottom_height or int(120 * scale))
        for pane in BOTTOM_PANES:
            self._place(pane, margin, y, width - 2 * margin, bottom_h)
            try:
                self.dialog.getControl(pane).setVisible(pane == self.active_tab)
            except Exception:
                pass
        y += bottom_h + int(4 * scale)

        # Onglets en bas à gauche, « Nouvelle conversation » et hint à droite.
        x = margin
        for tab_id, _label in TABS:
            name = f"tab_{tab_id}"
            pref = self._preferred(name)
            w = int((pref.Width if pref else 70) + 8 * scale)
            self._place(name, x, y, w, line_h)
            x += w + int(8 * scale)
        clear_pref = self._preferred("link_clear")
        clear_w = int((clear_pref.Width if clear_pref else 120) + 6 * scale)
        self._place("link_clear", max(x, width - margin - clear_w), y, clear_w, line_h)
        y += line_h + int(4 * scale)

        y = self._place_link_rows(y, margin, width, line_h, scale)

        hint_pref = self._preferred("hint")
        hint_w = int((hint_pref.Width if hint_pref else 90) + 6 * scale)
        self._place("hint", width - margin - hint_w, y, hint_w, line_h)
        y += line_h + margin

        # Trace de géométrie : un onglet « vide » est le plus souvent un
        # contrôle hors champ ou masqué, pas un contenu manquant.
        try:
            visible = [p for p in BOTTOM_PANES
                       if self.dialog.getControl(p).isVisible()]
            bottom_y = y - bottom_h - int(4 * scale)
            self.shell.log(
                f"[palette] layout: fenêtre {width}x{y}, zone basse "
                f"y={bottom_y} h={bottom_h}, actif={self.active_tab}, "
                f"visibles={visible}")
        except Exception:
            pass

        self._height = y
        self._scale = scale
        if not self._natural_height:
            # Premier layout : il fixe les bornes du redimensionnement.
            self._natural_height = y
            self._base_bottom_h = bottom_h
            self._min_width = width
        ps = self.dialog.getPosSize()
        self.dialog.setPosSize(ps.X, ps.Y, width, self._height, dsfr.POSSIZE)

    def show(self):
        self.dialog.setVisible(True)
        try:
            self.dialog.getControl("prompt").setFocus()
        except Exception:
            pass
        # Après createPeer : le contrôleur est prêt à accepter un listener.
        self.attach_selection_watcher()
        self.refresh_selection_label()
        self.select_tab(self.active_tab)
        self._restore_geometry()

    def close(self):
        """Ferme la palette et neutralise tout run encore en vol.

        L'ordre compte : on annule d'abord, on rend le dispatcher inerte
        ensuite, et seulement après on dispose. Un worker qui se réveille
        pendant la fermeture reçoit DispatcherClosed au lieu de toucher un
        contrôle détruit.
        """
        # La croix de la fenêtre ET le dispose passent tous deux par ici : le
        # résumé de session ne doit partir qu'une fois.
        if not self._closed:
            self._closed = True
            self._emit_session_summary()
        if self._cancel is not None:
            self._cancel.set()
        # Retirer les listeners AVANT dispose() : l'ordre inverse laisse
        # LibreOffice notifier un contrôle détruit.
        self.detach_selection_watcher()
        closer = self._window_closer
        if closer is not None:
            self._window_closer = None
            try:
                self.dialog.removeTopWindowListener(closer)
            except Exception:
                pass          # peer déjà parti : rien à retirer
        # Le dispatcher inerte, le worker ne pourra plus refermer le contexte
        # undo de son run : close() est sur le thread principal, il le fait.
        run_ctx = self._run_ctx
        if run_ctx is not None:
            try:
                run_ctx.close_undo()
            except Exception:
                pass          # document déjà fermé
        self.dispatcher.close()
        try:
            self.dialog.setVisible(False)
            self.dialog.dispose()
        except Exception:
            pass
        if _open_palette[0] is self:
            _open_palette[0] = None

    def _emit_session_summary(self):
        """Ce que l'utilisateur a fait de la palette, en UN span de fermeture.

        Émettre à chaque clic coûterait une requête HTTP et un thread par
        geste — la coquille envoie une trace par span, sans lot : on agrège
        ici, et on envoie une fois. La durée de session dit si la palette est
        ouverte le temps d'une demande ou laissée ouverte toute la journée —
        deux usages qui n'appellent pas les mêmes choix d'ergonomie.
        """
        telemetry_steps.emit(self.shell, telemetry_steps.PALETTE_CLOSED, {
            "session.duration_ms": int((time.monotonic() - self._opened_at) * 1000),
            "runs.count": self._session["runs"],
            "tabs.switches": self._session["tabs"],
            "suggestions.views": self._session["suggestions"],
            "reasoning.opens": self._session["reasoning"],
            "conversation.clears": self._session["clears"],
            "append.toggles": self._session["append_toggles"],
        })

    # Ces méthodes sont appelées indifféremment depuis le thread principal et
    # depuis le worker : elles postent systématiquement, ce qui garantit que
    # l'écriture dans les contrôles VCL a bien lieu sur le thread principal.
    def set_status(self, message, tone="neutral", tooltip="", bold=False):
        """Ligne de statut, colorée selon l'issue — le retour doit se VOIR.

        Le gras marque le bilan d'un run, et `tooltip` en porte le texte
        complet quand la ligne n'en montre qu'un libellé court. Chaque appel
        remplace les deux : l'image suivante de la jauge efface le bilan.
        """
        def _apply():
            status = self._models["status"]
            status.Label = message
            status.TextColor = STATUS_COLORS.get(tone, STATUS_COLORS["neutral"])
            status.FontWeight = 150.0 if bold else 100.0
            try:
                status.HelpText = tooltip
            except Exception:
                pass          # modèle sans HelpText : sans gravité
        self.dispatcher.post(_apply)

    def _show_bilan(self, label, tone, detail=""):
        """Le bilan d'un run reste en gras dans la ligne d'état jusqu'au run
        suivant ou à « Nouvelle conversation » ; l'infobulle en donne le texte
        complet, que la ligne n'a pas la place de montrer."""
        self._bilan = (label, tone, detail)
        self.set_status(label, tone=tone, tooltip=detail, bold=True)

    def _restore_status(self):
        """Ligne d'état au repos : le bilan du dernier run, sinon « Prêt »."""
        if self._bilan is None:
            self.set_status(_t("palette.ready"), tone="neutral")
        else:
            self._show_bilan(*self._bilan)

    def set_journal_text(self, text):
        self.dispatcher.post(lambda: self._set_text("journal", text))

    def attach_selection_watcher(self):
        """Branche le listener sur le contrôleur courant. Après createPeer."""
        if _XSelectionChangeListener is None:
            return
        try:
            controller = self._current_controller()
            if controller is None:
                return
            watcher = _SelectionWatcher(self)
            controller.addSelectionChangeListener(watcher)
            # Le couple est conservé sur l'instance : sans référence vivante le
            # ramasse-miettes emporterait le listener et les événements
            # cesseraient silencieusement.
            self._selection_watcher = (watcher, controller)
        except Exception as exc:
            self.shell.log(f"[palette] listener de sélection indisponible : {exc}")

    def detach_selection_watcher(self):
        """Retire le listener. À appeler AVANT dispose()."""
        pair = self._selection_watcher
        if not pair:
            return
        watcher, controller = pair
        self._selection_watcher = None
        try:
            controller.removeSelectionChangeListener(watcher)
        except Exception as exc:
            self.shell.log(f"[palette] retrait du listener : {exc}")

    def _current_controller(self):
        desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", self.uno_ctx)
        model = desktop.getCurrentComponent()
        return getattr(model, "CurrentController", None) if model else None

    def heal_if_stuck(self):
        """Répare une interface restée en état « occupé » sans run vivant.

        Les mises à jour de fin de run sont postées via AsyncCallback ; si le
        dernier lot n'est pas délivré, la fenêtre reste grisée avec « Arrêter »
        alors que plus rien ne tourne. Ce filet est appelé à chaque activation
        de la fenêtre : le coût est nul, et il transforme un blocage définitif
        en gêne d'une seconde.
        """
        worker = self._worker
        if not self.busy or (worker is not None and worker.is_alive()):
            return
        self.shell.log("[palette] interface bloquée en état occupé — réparation")
        # Chaque déclenchement = un lot de messages asynchrones jamais délivré.
        # Le filet transforme un blocage définitif en gêne d'une seconde, mais
        # sa FRÉQUENCE sur le parc dit si le transport UNO tient la charge.
        telemetry_steps.emit(self.shell, telemetry_steps.UI_HEAL_STUCK)
        self.busy = False
        self._cancel = None
        self._worker = None
        self._stop_pulse()
        self.dispatcher.drain()      # rattraper ce qui n'a pas été délivré
        self._set_input_enabled(True)
        self._set_send_label(running=False)
        self.set_status(_t("palette.done"), tone="success")
        self.dispatcher.drain()

    def bring_to_front(self):
        """Remonte la fenêtre au premier plan, au-dessus du document.

        `setFocus` seul ne suffit pas sur une fenêtre non modale : il donne le
        focus clavier sans changer l'ordre d'empilement, et la palette reste
        cachée derrière LibreOffice. `toFront()` (XTopWindow, porté par le peer)
        est ce qui la fait remonter — et il faut être visible d'abord, sinon il
        s'applique à une fenêtre masquée.
        """
        try:
            self.dialog.setVisible(True)
        except Exception:
            return
        try:
            self.dialog.getPeer().toFront()
        except Exception:
            pass          # toolkit sans XTopWindow : on garde au moins le focus
        try:
            self.dialog.setFocus()
        except Exception:
            pass

    def refresh_selection_label(self):
        """Recalcule le libellé de cible, le titre ET le fil affiché.

        Thread principal uniquement.
        """
        if self.busy:
            return
        try:
            self._models["selection"].Label = self._describe_selection()
        except Exception:
            pass          # contrôle disposé : la palette se ferme, rien à signaler
        self.refresh_title()
        self._show_history_of(self.current_app(fallback=self._history_app))

    def _show_history_of(self, app):
        """Affiche le fil de `app` : celui que son prochain run réinjectera."""
        # Un rendu de fin de run encore en file passerait APRÈS celui-ci et
        # ramènerait l'autre fil à l'écran : on le livre d'abord.
        self.dispatcher.drain()
        if app == self._history_app:
            return
        self._history_app = app
        self._history_cache = None
        self._render_conversation()

    def refresh_title(self):
        """Nomme dans le titre le document sur lequel la demande portera.

        La palette agit sur le document ACTIF au moment de l'envoi, pas sur
        celui qui était ouvert quand on l'a lancée. Avec plusieurs documents
        ouverts, le titre nomme celui sur lequel la demande portera.
        """
        nom = self._current_document_name()
        titre = f"{_t('palette.title')} · {nom}" if nom else _t('palette.title')
        if titre == self._title_shown:
            return                    # setTitle() fait clignoter la barre
        self._title_shown = titre
        try:
            self.dialog.setTitle(titre)
        except Exception:
            pass

    def _current_document_name(self):
        """Nom court du document courant ; jamais d'exception, jamais None."""
        try:
            desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
                "com.sun.star.frame.Desktop", self.uno_ctx)
            model = desktop.getCurrentComponent()
            if model is None:
                return ""
            titre = str(getattr(model, "Title", "") or "")
            if titre:
                return titre
            url = str(getattr(model, "URL", "") or "")
            return url.rsplit("/", 1)[-1] if url else ""
        except Exception:
            return ""

    def current_app(self, fallback=None):
        """Application du document ACTIF, pas celle de l'ouverture.

        `fallback` est rendu quand le composant courant n'est ni Writer ni
        Calc (Centre de démarrage, Impress) ; par défaut `self.app`, figé à
        la création.
        """
        default = self.app if fallback is None else fallback
        try:
            desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
                "com.sun.star.frame.Desktop", self.uno_ctx)
            model = desktop.getCurrentComponent()
            if model is None:
                return default
            if hasattr(model, "Text"):
                return "writer"
            if hasattr(model, "Sheets"):
                return "calc"
        except Exception:
            pass
        return default

    def _describe_selection(self):
        """Décrit la cible courante ; ne rend JAMAIS None ni ne lève."""
        try:
            desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
                "com.sun.star.frame.Desktop", self.uno_ctx)
            model = desktop.getCurrentComponent()
            if model is None:
                return ""
            if hasattr(model, "Text"):
                return selection_info.writer_label(_writer_targets(model)[0])
            if hasattr(model, "Sheets"):
                area = model.CurrentController.Selection.getRangeAddress()
                return selection_info.calc_label(
                    area.StartColumn, area.StartRow, area.EndColumn, area.EndRow)
        except Exception:
            pass
        return ""

    @staticmethod
    def _restore_append_mode(shell):
        """Préférence « ajouter à la suite » de la session précédente."""
        try:
            return str(shell.get_config("assistant_append_mode", "")) == "1"
        except Exception:
            return False

    def set_append_mode(self, enabled):
        """Mémorise le choix — il ne doit pas être à refaire à chaque ouverture."""
        self._session["append_toggles"] += 1
        self.append_mode = bool(enabled)
        try:
            self.shell.set_config("assistant_append_mode",
                                  "1" if enabled else "0")
        except Exception:
            pass          # préférence d'affichage : jamais bloquant

    @staticmethod
    def _restore_tab(shell):
        """Onglet actif de la session précédente, « Conversation » par défaut."""
        try:
            stored = str(shell.get_config("assistant_active_tab", "") or "")
        except Exception:
            stored = ""
        return stored if stored in dict(TABS) else "response"

    def _on_tab_click(self, tab_id):
        """Bascule demandée par l'UTILISATEUR — la seule qui mesure un usage.

        `select_tab` est aussi appelée par l'ouverture, la restauration et le
        démarrage d'un run : les compter mêlerait le comportement du logiciel
        à celui de la personne qui s'en sert.
        """
        self._session["tabs"] += 1
        if tab_id == "suggestions":
            self._session["suggestions"] += 1
        self.select_tab(tab_id)

    def select_tab(self, tab_id):
        """Bascule la zone basse. L'onglet actif est mémorisé en configuration.

        `reasoning` fait exception : c'est bien un onglet, mais on ne le
        mémorise pas — rouvrir la palette sur le raisonnement d'un run terminé
        depuis longtemps n'apprendrait rien à personne.
        """
        if tab_id not in BOTTOM_PANES:
            return
        self.active_tab = tab_id
        if tab_id == "suggestions":
            self.refresh_suggestions()
        for other, _label in TABS:
            model = self._models.get(f"tab_{other}")
            if model is None:
                continue
            active = other == tab_id
            model.TextColor = (dsfr.TOKENS["primary"] if active
                               else dsfr.TOKENS["text_mention"])
            model.FontWeight = 150.0 if active else 100.0
        if tab_id != REASONING_PANE:
            try:
                self.shell.set_config("assistant_active_tab", tab_id)
            except Exception:
                pass          # préférence d'affichage : jamais bloquant
        self._layout()

    def refresh_suggestions(self):
        """Affiche l'analyse si elle est prête, sinon les règles statiques.

        Les propositions statiques restent le socle : elles s'affichent
        immédiatement, sans réseau. L'analyse du document les remplace quand
        elle arrive — et si elle échoue, on garde le socle plutôt que d'exposer
        un onglet vide.
        """
        if self._analysis_text:
            self._set_text("suggestions", self._analysis_text)
            return
        try:
            base = suggestions.render(self._current_suggestions())
        except Exception as exc:
            self.shell.log(f"[palette] suggestions indisponibles : {exc}")
            base = ""
        self._analysis_base = base
        self._set_text("suggestions", base)
        # L'attente n'est PAS annoncée dans l'onglet : elle s'affiche dans la
        # ligne d'état, là où le run affiche déjà la sienne.
        self.start_document_analysis()

    def _document_text(self):
        """Texte intégral du document Writer. Thread principal uniquement."""
        desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", self.uno_ctx)
        model = desktop.getCurrentComponent()
        if model is None or not hasattr(model, "Text"):
            return ""
        return model.Text.getString()

    def start_document_analysis(self):
        """Lance l'analyse en tâche de fond. Thread principal uniquement.

        Le texte est lu ICI, avant de partir : lu par `call()` depuis le thread
        d'analyse, il dépendrait d'un armement de pompe émis depuis un worker,
        délivré seulement au prochain réveil de la boucle d'événements. Même
        raison pour `start_pump()` : depuis le thread principal, l'armement est
        délivré tout de suite, et sans lui le résultat ne serait jamais affiché.

        Rend True si l'analyse a démarré (lu par les tests).
        """
        # Pendant un run, la ligne d'état appartient à sa jauge et le document
        # change encore : l'analyse attend la fin du run.
        if (self.busy or self._analysis_running or self._analysis_text
                or self.current_app() != "writer" or self._analysis_switched_off()):
            return False
        try:
            text = self._document_text()
        except Exception as exc:
            self.shell.log(f"[palette] lecture du document impossible : {exc}")
            return False
        messages = doc_analysis.build_messages(text)
        if messages is None:
            self._analysis_text = _t("analysis.too_short")
            return False              # rien à analyser : pas d'attente à annoncer
        self._analysis_running = True
        self.dispatcher.start_pump()
        # Même jauge que le run : l'attente s'affiche dans la ligne d'état, au
        # format « ⠹ Analyse du document · 3 s ». Rien d'animé dans l'onglet —
        # deux animations à deux endroits apprendraient deux habitudes.
        progress = RunProgress(activity=_t("analysis.phase"))
        self._start_pulse(progress)
        threading.Thread(target=self._analyse_in_worker,
                         args=(messages, progress, self._analysis_generation),
                         daemon=True, name="mirai-doc-analysis").start()
        return True

    def _analysis_switched_off(self):
        """L'analyse envoie le texte du document Writer : elle suit son propre
        flag et celui de l'assistant de Writer."""
        return not (self.shell.feature_enabled("document_analysis")
                    and self.shell.feature_enabled("writer_assistant"))

    def _analyse_in_worker(self, messages, progress, generation):
        """Interroge le modèle et remplace l'onglet.

        Toute sortie anormale laisse les suggestions statiques en place : une
        analyse qui échoue ne doit jamais faire perdre ce qui marchait avant.
        Une analyse dont le document a changé entre-temps est écartée.
        """
        try:
            self.shell.wait_for_config("analysis")
            # La réponse attendue a pu couper l'analyse.
            if self._analysis_switched_off():
                return
            step = LLMClient(self.shell,
                             max_tokens=doc_analysis.MAX_TOKENS).step(
                                 messages, progress=progress)
            if step.error or not (step.text or "").strip():
                self.shell.log("[palette] analyse du document indisponible : "
                               f"{step.error or 'réponse vide'}")
                return
            items = doc_analysis.parse(
                step.text, truncated=(step.finish_reason == "length"))
            if not items:
                self.shell.log("[palette] analyse du document : aucune "
                               "proposition exploitable")
                return
            if generation != self._analysis_generation:
                self.shell.log("[palette] analyse du document écartée : "
                               "le document a changé pendant l'analyse")
                return
            self.shell.log(f"[palette] analyse du document : {len(items)} proposition(s)")
            self._analysis_text = doc_analysis.render(items)
        except DispatcherClosed:
            pass                      # palette fermée pendant l'analyse
        except Exception as exc:
            self.shell.log(f"[palette] analyse du document échouée : {exc}")
        finally:
            # Le run a pu finir entre la vérification et l'écriture du constat.
            stale = generation != self._analysis_generation
            if stale:
                self._analysis_text = ""
            self._analysis_running = False
            self._publish_analysis(progress, stale=stale)

    def _publish_analysis(self, progress, stale=False):
        """Affiche le résultat — ou rend la main au socle statique en cas d'échec.
        Une analyse périmée en relance une, si l'onglet est affiché."""
        final = self._analysis_text or self._analysis_base
        # La jauge n'est arrêtée que si elle est encore la NÔTRE : un run
        # démarré entre-temps a posé la sienne, et la couper afficherait un run
        # figé alors qu'il travaille.
        if self._progress is progress:
            self._stop_pulse()
            self._restore_status()
        try:
            self.dispatcher.post(lambda: self._set_text("suggestions", final))
            # La pompe a été armée pour cette analyse : on l'éteint, sauf si un
            # run l'utilise encore — il la gère alors pour son propre compte.
            self.dispatcher.post(self._stop_pump_if_idle)
            if stale:
                self.dispatcher.post(self._refresh_if_shown)
        except DispatcherClosed:
            pass

    def _stop_pump_if_idle(self):
        if not self.busy:
            self.dispatcher.stop_pump()

    def _refresh_if_shown(self):
        """Thread principal : l'onglet Suggestions affiché relance l'analyse
        d'un document qui vient de changer."""
        if self.active_tab == "suggestions":
            self.refresh_suggestions()

    def invalidate_analysis(self):
        """Le document a changé : ni l'analyse précédente ni celle qui tourne
        encore ne le décrivent."""
        self._analysis_generation += 1
        self._analysis_text = ""

    def _current_suggestions(self):
        """Décrit la situation au moteur de suggestions (aucun appel LLM)."""
        desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", self.uno_ctx)
        model = desktop.getCurrentComponent()
        if model is None:
            return suggestions.suggest(self.current_app())
        if hasattr(model, "Text"):
            selected, paragraph = _writer_targets(model)
            return suggestions.suggest(
                "writer", selected_text=selected, has_paragraph=bool(paragraph.strip()))
        if hasattr(model, "Sheets"):
            count, values = _calc_selection_sample(model)
            return suggestions.suggest("calc", cell_count=count, values=values)
        return suggestions.suggest(self.current_app())

    def journal_line(self, text, step="", detail="", **attributes):
        """Ajoute une ligne au journal d'actions (onglet « Actions »).

        Trois destinations, trois publics :

        - l'**onglet Actions**, pour l'utilisateur, dans la langue de
          l'interface : `text`, suivi de ` — {detail}` quand `detail` (extrait
          du document ou du modèle) n'est pas vide ;
        - **le journal de l'extension** (`<profil>/user/config/mirai/mirai.log`),
          pour le diagnostic après coup : `text` et la seule longueur de
          `detail`, le fichier ne porte jamais de texte du document ;
        - la **télémétrie**, pour l'exploitation — mais uniquement si l'appelant
          nomme une étape (`step=`), et jamais le texte français : il cite le
          document, et la télémétrie quitte le poste (cf. `telemetry_steps`).
        """
        shown = f"{text} — {detail}" if detail else text
        self._journal_lines.append(shown)
        logged = f"{text} ({len(detail)} car.)" if detail else text
        self.shell.log(f"[journal] {logged}")
        if step:
            telemetry_steps.emit(self.shell, step, attributes)
        joined = "\n".join(self._journal_lines)
        self.dispatcher.post(lambda: self._set_text("journal", joined))

    def _pick_from_pane(self, name, offset):
        """Reporte la ligne cliquée dans la zone de saisie.

        On ne lance RIEN : l'utilisateur relit, ajuste, puis envoie. Un clic
        qui déclencherait une action sur le document serait irrattrapable dans
        une zone où l'on clique aussi pour lire.
        """
        if self.busy:
            return
        try:
            texte = self._models[name].Text or ""
        except Exception:
            return
        propos = clickable.payload_at(texte, offset)
        # Une ligne par clic : un contrôle en lecture seule sans position de
        # curseur donnerait un clic sans effet ni trace.
        self.shell.log(f"[palette] clic {name} offset={offset} "
                       f"ligne={clickable.line_at(texte, offset)} "
                       f"repris={len(propos)}c")
        if not propos:
            return                    # ligne vide, titre de section, statut
        try:
            self._models["prompt"].Text = propos
            self.dialog.getControl("prompt").setFocus()
        except Exception:
            return

    def toggle_reasoning(self):
        """Raccourci « ⓘ » vers l'onglet Raisonnement, et retour.

        L'onglet reste accessible normalement dans la barre ; le « ⓘ » n'est
        qu'un chemin court depuis la ligne de statut, qui ramène d'un second
        clic à l'onglet d'où l'on vient.
        """
        if self.active_tab == REASONING_PANE:
            self.select_tab(self._tab_before_reasoning or "response")
            return
        self._session["reasoning"] += 1
        self._tab_before_reasoning = self.active_tab
        self.select_tab(REASONING_PANE)

    def set_reasoning(self, text):
        """Alimente l'onglet et fait apparaître le « ⓘ » s'il y a à voir.

        Onglet vide = onglet suspect : sans texte de repli, l'utilisateur qui
        clique sur « Raisonnement » avant tout run voit un rectangle blanc et
        croit à une panne.
        """
        self._set_text(REASONING_PANE, text or _t("reasoning.empty"))
        label = "ⓘ" if text else ""
        model = self._models.get("reasoning_toggle")
        if model is not None:
            try:
                model.Label = label
            except Exception:
                pass

    def _render_conversation(self):
        """Recompose le fil : échange en cours d'abord, puis l'historique.

        Ordre antichronologique — on lit une main courante par le haut, sans
        avoir à faire défiler pour voir ce qui vient d'arriver.
        """
        blocks = []
        # Un run en échec n'est jamais persisté : son tour reste en mémoire et
        # ne s'affiche que sur le fil de son application.
        if self._current_exchange and self._exchange_app == self._history_app:
            blocks.append("\n".join(self._current_exchange))

        # L'historique est mis en CACHE : cette méthode est rappelée à chaque
        # fragment du flux (~8 fois par seconde). Relire le fichier JSON à
        # chaque fois, c'est une entrée-sortie disque dans le worker et une
        # grande chaîne postée au thread principal — de quoi saturer sa file
        # d'événements et donner l'impression d'une interface figée.
        if self._history_cache is None:
            self._history_cache = self.conversation.load_for(self._history_app)
        entries = self._history_cache
        # Les entrées arrivent dans l'ordre chronologique, par paires
        # (utilisateur, assistant) : on regroupe puis on inverse les groupes,
        # sans inverser l'intérieur d'un échange — une réponse au-dessus de sa
        # question serait illisible.
        exchange, grouped = [], []
        for entry in entries:
            if entry["role"] == "user" and exchange:
                grouped.append(exchange)
                exchange = []
            prefix = (_t("palette.user_prefix") if entry["role"] == "user"
                      else _t("palette.assistant_prefix"))
            exchange.append(prefix + entry["text"])
        if exchange:
            grouped.append(exchange)

        for group in reversed(grouped):
            blocks.append("\n".join(group))

        text = "\n———\n".join(blocks)

        self.dispatcher.post(lambda: self._set_text("response", text))

    def _set_text(self, name, text):
        """Écrit dans un contrôle texte ET force son rafraîchissement.

        Écrire `model.Text` met bien la donnée — une relecture le confirme —
        mais un `UnoControlEdit` déjà doté d'un peer ne repeint pas toujours
        pour autant : la zone reste vide à l'écran alors qu'elle contient le
        texte. C'est `setText()` sur le CONTRÔLE qui met à jour l'affichage.
        On fait les deux : le modèle porte l'état, le contrôle l'affiche.
        """
        model = self._models.get(name)
        if model is not None:
            try:
                model.Text = text
            except Exception:
                pass
        try:
            control = self.dialog.getControl(name)
            if control is not None:
                control.setText(text)
        except Exception:
            pass          # contrôle sans setText (FixedText) ou déjà disposé

    def _append_response(self, prefix, text=""):
        """Ajoute une ligne à l'échange EN COURS, affiché en tête du fil. Une
        ligne ouverte restée vide (préfixe seul) reçoit le texte plutôt que
        d'en précéder une seconde."""
        if text and self._current_exchange and self._current_exchange[-1] == prefix:
            self._current_exchange[-1] = prefix + text
        else:
            self._current_exchange.append((prefix + text) if text else prefix)
        self._render_conversation()

    def _stream_response(self, chunk):
        """Entrée du flux : on accumule, le tampon décide quand publier."""
        self._delta_buffer.add(chunk)

    def _flush_deltas(self, text):
        """Le flux alimente la DERNIÈRE ligne de l'échange en cours."""
        if not self._current_exchange:
            self._current_exchange.append(_t("palette.assistant_prefix"))
        self._current_exchange[-1] += text
        self._render_conversation()

    def _place_link_rows(self, y, margin, width, line_h, scale):
        """Une ligne par lien DM, large comme son texte, au-dessus du hint ; rend le y suivant."""
        for name in self._link_names:
            pref = self._preferred(name)
            w = min(width - 2 * margin, int((pref.Width if pref else width) + 6 * scale))
            self._place(name, margin, y, w, line_h)
            y += line_h + int(4 * scale)
        return y

    def _add_dm_links(self, dialog, model, font):
        """Une ligne par lien DM connu, son hint dessous ; les libellés viennent du serveur."""
        for link_id in LINK_IDS:
            link = self.shell.get_link(link_id)
            if not link:
                continue
            name = "link_" + link_id.replace("-", "_")
            _, link_model = dsfr.add_link(
                dialog, model, name, link["label"] + " ↗", 0, 0, 120, 16, font,
                lambda u=target_url(link), i=link_id: self._on_link(i, u))
            link_model.HelpText = link["label"]
            self._models[name] = link_model
            self._link_names.append(name)
            if link.get("hint"):
                self._add_link_hint(dialog, model, font, name + "_hint", link_id, link)

    def _add_link_hint(self, dialog, model, font, name, link_id, link):
        """Le hint est un lien quand le DM lui donne une cible, du texte sinon."""
        if link.get("hintUrl"):
            _, hint_model = dsfr.add_link(
                dialog, model, name, link["hint"] + " ↗", 0, 0, 120, 16, font,
                lambda u=link["hintUrl"], i=link_id + ".hint": self._on_link(i, u))
        else:
            _, hint_model = dsfr.add_control(
                dialog, model, name, "FixedText", 0, 0, 120, 16, {
                    "Label": link["hint"], "TextColor": dsfr.TOKENS["text_mention"],
                    "FontName": font, "FontHeight": 8})
        hint_model.HelpText = link["hint"]
        self._models[name] = hint_model
        self._link_names.append(name)

    def _on_link(self, link_id, url):
        self.shell.telemetry("LinkClick", {"link": link_id})
        try:
            self.shell.open_link(url)
        except Exception as exc:
            self.shell.log(f"[palette] ouverture du lien {link_id} impossible : {exc}")
            self.set_status(_t("msg.no_browser").split("\n")[0], tone="error")

    def _on_clear(self):
        if self.busy:
            return
        self._session["clears"] += 1
        self.conversation.clear_for(self._history_app)
        if self._exchange_app == self._history_app:   # le tour en cours peut être à l'autre
            self._current_exchange = []
        self._history_cache = None
        self._set_text("response", "")
        self.set_journal_text("")
        self._bilan = None
        self.set_status(_t("palette.cleared"))

    def _current_context(self):
        """Résout le document courant. À appeler depuis le thread principal.

        Le document est re-résolu à chaque run plutôt que mémorisé à
        l'ouverture : l'utilisateur peut avoir changé d'onglet entre-temps.
        Le contexte porte le dispatcher — c'est par lui que les tools et les
        sinks remonteront sur le thread principal depuis le worker.
        """
        desktop = self.uno_ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", self.uno_ctx)
        model = desktop.getCurrentComponent()
        if model is None:
            return None
        if hasattr(model, "Text"):
            app = "writer"
        elif hasattr(model, "Sheets"):
            app = "calc"
        else:
            return None
        return ToolContext(model, model.CurrentController,
                           app, self.shell, dispatcher=self.dispatcher)

    def _prompt_text(self):
        try:
            return str(self._models["prompt"].Text or "")
        except Exception:
            return ""

    def _defer(self, fn):
        """Planifie fn hors du dispatch d'événement courant (voir _DeferredCall)."""
        try:
            async_callback = self.uno_ctx.getServiceManager() \
                .createInstanceWithContext("com.sun.star.awt.AsyncCallback",
                                           self.uno_ctx)
            def run():
                self._handlers.remove(deferred)
                fn()

            deferred = _DeferredCall(run)
            self._handlers.append(deferred)   # référence vivante jusqu'au notify
            async_callback.addCallback(deferred, None)
        except Exception:
            fn()   # repli : exécution directe (mieux que rien)

    def _on_chip(self, preset):
        if self.busy:
            return
        self._defer(lambda: self._start_run(preset=preset))

    def _on_send(self):
        """Envoyer, ou Arrêter si un run est déjà en cours."""
        if self.busy:
            self._cancel_run()
            return
        self._defer(lambda: self._start_run(preset=None))

    def _cancel_run(self):
        """Demande l'arrêt du run en cours. Le worker s'arrête entre deux chunks ;
        d'ici là, c'est la jauge, seule à écrire la ligne d'état, qui l'annonce."""
        if self._cancel is not None:
            self._cancel.set()
            self._progress.hold_phase(_t("palette.stopping"))

    def _start_run(self, preset=None):
        """Valide la demande sur le thread principal, puis lance le worker.

        Les contrôles préalables (prompt vide, type de document) lisent l'UI et
        le document : ils doivent rester ici. Dès que la demande est valide, la
        main est rendue à LibreOffice et tout le travail part dans le worker.
        """
        if self.busy:
            return
        prompt_text = self._prompt_text().strip()
        if preset is None and not prompt_text:
            return self._refuse("empty_prompt", _t("palette.refuse_empty"))
        if preset is not None and preset.needs_input and not prompt_text:
            return self._refuse(
                "preset_needs_input",
                preset.input_hint or _t("palette.refuse_input_hint"), preset)

        ctx = self._current_context()
        if ctx is None:
            return self._refuse("no_document",
                                _t("palette.refuse_document"), preset)
        if not self.shell.feature_enabled(f"{ctx.app}_assistant"):
            return self._refuse_switched_off(f"{ctx.app}_assistant")
        if preset is not None and ctx.app not in preset.apps:
            wanted = "Writer" if "writer" in preset.apps else "Calc"
            return self._refuse(
                "wrong_app", _t("palette.refuse_app", app=wanted),
                preset)

        self._last_refusal = ""
        self._bilan = None
        self.busy = True
        self._cancel = threading.Event()
        self._run_ctx = ctx
        self._delta_buffer.reset()
        self._current_exchange = []    # nouvel échange : le précédent est persisté
        self._history_cache = None     # le tour précédent a rejoint l'historique
        self._history_app = ctx.app
        self._exchange_app = ctx.app
        self._journal_lines = []
        self._progress = RunProgress()
        self._set_input_enabled(False)
        self._start_pulse()
        self._set_send_label(running=True)
        # La réponse arrive dans l'onglet Conversation : si l'utilisateur
        # regarde ailleurs, il ne verrait RIEN se produire. On bascule pour lui.
        if self.active_tab != "response":
            self.select_tab("response")
        self.set_status(_t("palette.working"))
        shown = prompt_text if preset is None else (
            preset.label + ((" — " + prompt_text) if prompt_text else ""))
        self._append_response(_t("palette.user_prefix"), shown)

        # Instantané pris ICI, sur le thread principal. Un `call()` depuis le
        # worker dépend d'AsyncCallback, qui n'est délivré qu'au prochain
        # réveil de la boucle d'événements : LibreOffice au repos, l'attente
        # peut dépasser le délai et le run échoue sur « LibreOffice était
        # occupé ». Tout ce qui est lisible d'avance l'est donc maintenant.
        snapshot = self._document_snapshot(ctx, preset, prompt_text)

        # La pompe doit être armée depuis le thread principal — c'est ici, et
        # nulle part ailleurs, que ce démarrage est fiable.
        self.dispatcher.start_pump()

        self._worker = threading.Thread(
            target=self._run_in_worker,
            args=(preset, prompt_text, ctx, shown, snapshot),
            daemon=True, name="mirai-run")
        self._worker.start()

    def _refuse(self, reason, message, preset=None):
        """Refuse le lancement en le DISANT — à l'utilisateur et au parc.

        La télémétrie ne part pas par `journal_line` : le journal est vidé au
        démarrage du run suivant, et un refus n'est pas une étape de run.
        """
        self.set_status(message, tone="error")
        # Entrée martelée sur un prompt vide : un span, pas une rafale.
        if self._last_refusal != reason:
            self._last_refusal = reason
            attributes = {"refuse.reason": reason}
            if preset is not None:
                attributes["preset.name"] = preset.id
            telemetry_steps.emit(self.shell, telemetry_steps.RUN_REFUSED,
                                 attributes)

    def _refuse_switched_off(self, feature):
        """Le Device Management a coupé l'assistant de cette application depuis
        l'ouverture de la palette : la demande ne part pas."""
        # Une analyse en cours perd la ligne d'état : sa jauge couvrirait le
        # message, et sa fin le remplacerait. Jauge neuve plutôt que None :
        # « Arrêter » peut encore écrire dans celle d'un run refusé en route.
        self._stop_pulse()
        self._progress = RunProgress()
        self.set_status(_t("msg.feature_disabled"), tone="warning")
        self.shell.telemetry("FeatureDisabled",
                             {"action": "AssistantRun", "feature": feature})

    def _model_can_chain_tools(self):
        """Le modèle sait-il enchaîner lecture → écriture ?

        Verdict MESURÉ par le menu « Tester le modèle », mis en cache par couple
        (endpoint, modèle). En l'absence de mesure on répond NON : le chemin
        déterministe aboutit toujours, là où le mode agentique peut laisser le
        document intact sans que rien ne le signale. Mieux vaut un défaut
        prudent qu'une action silencieusement sans effet.
        """
        try:
            verdict = capabilities.load_cached(
                self.shell,
                self.shell.get_config("llm_base_urls", ""),
                self.shell.get_config("llm_default_models", ""))
        except Exception:
            return False
        return bool(verdict and verdict.supports_agentic)

    def _document_snapshot(self, ctx, preset, prompt_text):
        """Lit d'avance ce dont le run aura besoin. Thread principal uniquement.

        Décide aussi l'aiguillage : une demande de réécriture (document ou
        sélection) part sur le chemin déterministe (`_run_document_rewrite` /
        `_run_selection_rewrite`) seulement si le modèle n'a pas prouvé savoir
        enchaîner les outils (`_model_can_chain_tools`).
        """
        snapshot = {"selection": "", "target": None, "document": None,
                    "rewrite": False, "rewrite_selection": False}
        try:
            snapshot["target"] = ctx.controller.getSelection().getByIndex(0)
            snapshot["selection"] = snapshot["target"].getString() or ""
        except Exception:
            pass
        wants_edit = (preset is None and ctx.app == "writer"
                      and doc_rewrite.wants_document_rewrite(prompt_text)
                      and not self._model_can_chain_tools())
        if wants_edit and snapshot["selection"].strip():
            # Une demande de modification AVEC sélection porte sur elle. Sans
            # ce chemin, le prompt libre partait en mode agentique dont le sink
            # est la palette : le texte s'affichait dans la fenêtre et le
            # document restait inchangé.
            snapshot["rewrite_selection"] = True
            return snapshot
        if wants_edit and not snapshot["selection"].strip():
            try:
                snapshot["document"] = whole_document.read(ctx)
                snapshot["rewrite"] = True
            except Exception as exc:
                self.shell.log(f"[palette] lecture du document impossible : {exc}")
        return snapshot

    def _run_in_worker(self, preset, prompt_text, ctx, shown, snapshot=None):
        """Corps du run — s'exécute HORS du thread principal.

        Aucun accès direct à l'UI ni au document ici : tout passe par
        `self.dispatcher` (post pour l'affichage, call pour le document).
        """
        snapshot = snapshot or {}
        started = time.monotonic()
        self._session["runs"] += 1
        self.shell.log("[palette] run: début")
        # Chaque branche rend un résumé {ok, reason, …} : c'est lui qui alimente
        # le span de fin et le bilan de la ligne d'état. Les valeurs par défaut
        # couvrent le cas où la branche lève avant d'avoir rendu quoi que ce soit.
        kind, summary = "agentic", {"ok": False, "reason": "exception"}
        try:
            self.shell.wait_for_config("run")
            # La réponse attendue a pu couper l'assistant.
            if not self.shell.feature_enabled(f"{ctx.app}_assistant"):
                self._refuse_switched_off(f"{ctx.app}_assistant")
                summary = {"ok": False, "reason": "feature_disabled"}
                return
            if preset is not None and preset.mode == "pipeline":
                kind = "pipeline"
                summary = self._run_pipeline(preset, prompt_text, ctx, shown)
            elif snapshot.get("rewrite_selection"):
                kind = "selection_rewrite"
                summary = self._run_selection_rewrite(ctx, prompt_text,
                                                      snapshot["selection"],
                                                      snapshot["target"])
            elif snapshot.get("rewrite"):
                kind = "document_rewrite"
                summary = self._run_document_rewrite(ctx, prompt_text,
                                                     snapshot["document"])
            else:
                summary = self._run_agentic(preset, prompt_text, ctx)
            self._delta_buffer.flush()
            self._stop_pulse()
            self._finish_run(summary)
        except DispatcherClosed:
            summary = {"ok": False, "reason": "palette_closed"}
            self.shell.log("[palette] run interrompu : palette fermée")
        except Exception as exc:
            summary = {"ok": False, "reason": "exception"}
            self.shell.log(f"[palette] run error: {exc}")
            self._delta_buffer.flush()
            self._stop_pulse()
            message = _friendly_error(exc)
            self._show_bilan(_t("palette.status_failed"), "error", message)
            self._append_response(_t("palette.assistant_prefix"), f"⚠ {message}")
        finally:
            # Le span AVANT de libérer l'état : `_cancel` est remis à None juste
            # après, et l'annulation ne serait plus lisible.
            self._emit_run_span(kind, preset, summary, started)
            # Ordre important : libérer l'état AVANT de poster les mises à
            # jour, pour qu'un filet déclenché entre-temps voie un run terminé.
            # Le contexte avant `busy` : le run suivant pose le sien dès que
            # `busy` retombe.
            self._run_ctx = None
            self.busy = False
            self._cancel = None
            self._worker = None
            self._stop_pulse()
            self._close_reasoning()
            self._set_input_enabled(True)
            self._set_send_label(running=False)
            # Dernier drain, puis extinction : la pompe ne doit pas tourner
            # au repos.
            self.dispatcher.post(self._settle_after_run)
            self.shell.log("[palette] run: terminé, interface restaurée")

    def _emit_run_span(self, kind, preset, summary, started):
        """Un run = un span, quel que soit le chemin emprunté.

        `assistant.reason` nomme la cause de fin : sans elle, une annulation,
        un plafond d'itérations et un 429 se ressemblent tous.
        """
        summary = summary or {}
        attributes = {
            "run.kind": kind,
            "assistant.preset": preset.id if preset is not None else "free",
            "assistant.ok": bool(summary.get("ok")),
            "assistant.cancelled": self._cancelled(),
            "append.mode": bool(self.append_mode),
            "assistant.duration_ms": int((time.monotonic() - started) * 1000),
        }
        if summary.get("reason"):
            attributes["assistant.reason"] = str(summary["reason"])
        if summary.get("mode"):
            attributes["assistant.mode"] = str(summary["mode"])
        if summary.get("iterations") is not None:
            attributes["assistant.iterations"] = int(summary["iterations"])
        telemetry_steps.emit_run(self.shell, attributes)

    def _run_pipeline(self, preset, prompt_text, ctx, shown):
        """Preset piloté par Python : le LLM n'est qu'une fonction texte.

        Le runner touche le document ; il le fait via ctx.on_main. Son appel LLM
        reste dans ce worker, et le texte du modèle s'affiche dans la palette.
        """
        self.journal_line(_t("palette.journal_prepare", label=preset.label),
                          step=telemetry_steps.PRESET_START,
                          **{"preset.name": preset.id})
        self._append_response(_t("palette.assistant_prefix"))
        message = preset.runner(ctx, self.shell, prompt_text, self._stream_response,
                                cancel_event=self._cancel,
                                dispatcher=self.dispatcher,
                                append_mode=self.append_mode,
                                progress=self._progress)
        self._delta_buffer.flush()
        if self._cancelled():
            self._report_stop()
            return {"ok": False, "reason": "cancelled"}
        # Le texte du message vient du modèle : l'onglet Actions le montre, le
        # fichier n'en garde que la longueur et la télémétrie aussi.
        self.journal_line(f"✓ {preset.label}", detail=message[:70],
                          step=telemetry_steps.PRESET_DONE,
                          **{"preset.name": preset.id,
                             "result.chars": len(message or "")})
        # Le bilan ouvre sa propre ligne quand le texte du modèle le précède,
        # et le fil garde les deux : le texte reste lisible après l'échange suivant.
        prefix = _t("palette.assistant_prefix")
        line = self._current_exchange[-1]
        new_line = "" if line.endswith(("\n", prefix)) else "\n"
        self._stream_response(new_line + message)
        self.conversation.append("user", shown, ctx.app)
        self.conversation.append("assistant", line.removeprefix(prefix) + new_line + message,
                                 ctx.app)
        return _pipeline_summary(message)

    def _run_agentic(self, preset, prompt_text, ctx):
        """Run piloté par le LLM, qui appelle les outils du registre."""

        observer = _JournalObserver(self)
        orchestrator = Orchestrator(
            LLMClient(self.shell), self.registry, ctx,
            observer=observer,
            conversation=self.conversation,
            cancel_event=self._cancel,
            dispatcher=self.dispatcher,
            progress=self._progress)

        extra = ""
        if preset is not None and preset.build_extra:
            extra = preset.build_extra(ctx, self.shell, prompt_text)
        self._append_response(_t("palette.assistant_prefix"))
        result = orchestrator.run_agentic(prompt_text,
                                          PaletteSink(on_delta=self._stream_response),
                                          preset_extra=extra)
        self._delta_buffer.flush()
        if result.reason == "cancelled":
            self._report_stop(observer)
        elif not result.ok:
            self._stream_response("⚠ " + (result.text or result.reason))
        return {"ok": result.ok, "reason": result.reason,
                "mode": orchestrator.llm.effective_mode(),
                "iterations": result.iterations,
                "written": result.changed,
                "bilan": "" if result.ok else result.text or result.reason}

    def _run_selection_rewrite(self, ctx, instruction, selection, target):
        """Applique une demande libre À LA SÉLECTION, par un chemin sûr.

        Comme les boutons d'action : Python tient le texte, le LLM n'est qu'une
        fonction texte. La réponse s'affiche au fil du flux et n'est écrite
        qu'une fois complète, en une seule action d'annulation : à la place de
        la sélection lue au lancement, ou après elle entre marqueurs si la case
        « Ajouter à la suite » est cochée.
        """
        from ..core.presets import text_sink
        from ..core.text_filters import EXTEND_QUESTION_PATTERNS, STOP_PHRASES, patterns_absent_from

        self.journal_line(_t("palette.journal_selection_start", chars=len(selection)),
                          step=telemetry_steps.SELECTION_START,
                          **{"selection.chars": len(selection),
                             "append.mode": bool(self.append_mode)})
        self._append_response(_t("palette.assistant_prefix"))
        sink = text_sink(ctx, self.append_mode,
                         "\n\n---début-du-texte-modifié---\n",
                         "\n---fin-du-texte-modifié---\n",
                         tee=self._stream_response, target=target,
                         original=selection, cancel_event=self._cancel,
                         undo_label=_t("preset.undo_edit_selection"),
                         stop_phrases=STOP_PHRASES,
                         question_patterns=patterns_absent_from(
                             selection, EXTEND_QUESTION_PATTERNS))

        llm = LLMClient(self.shell)
        step = llm.step(
            [{"role": "system", "content": prompts.PIPELINE_TEXT_SYSTEM},
             {"role": "user",
              "content": (f"TEXTE :\n{selection}\n\n"
                          f"DEMANDE : {instruction}\n\n"
                          "Réponds UNIQUEMENT avec le texte modifié, sans "
                          "introduction ni commentaire.")}],
            on_text_delta=sink.stream_delta,
            cancel_event=self._cancel,
            progress=self._progress)
        self._delta_buffer.flush()
        if self._cancelled():
            self._report_stop()
            return {"ok": False, "reason": "cancelled"}
        if step.error:
            message = error_message(step.error)
            self._stream_response("⚠ " + message)
            return {"ok": False, "reason": step.error, "bilan": message}
        sink.finish(step.text, step.streamed)
        unwritten = self._selection_unwritten(sink)
        if unwritten:
            return unwritten
        how = (_t("palette.how_appended_selection") if self.append_mode
               else _t("palette.how_replaced"))
        self.journal_line(_t("palette.journal_selection_done", how=how),
                          step=telemetry_steps.SELECTION_DONE,
                          **{"append.mode": bool(self.append_mode)})
        summary = _t("palette.selection_summary", how=how)
        self.conversation.append("user", instruction, ctx.app)
        self.conversation.append("assistant", summary, ctx.app)
        return {"ok": True, "written": True, "bilan": summary}

    def _selection_unwritten(self, sink):
        """Résumé du run quand la réponse n'a pas été écrite sur la sélection :
        arrêt, question, réponse vide ou sélection modifiée. None sinon."""
        self._delta_buffer.flush()
        if sink.stopped:
            self._report_stop()
            return {"ok": False, "reason": "cancelled"}
        if sink.question_detected:
            reason, message = "model_question", _t("preset.question_asked")
        elif not sink.accumulated.strip():
            reason, message = "empty_response", error_message("empty_response")
        elif sink.target_changed:
            reason, message = "target_changed", _t("preset.target_changed")
        else:
            return None
        self._stream_response(("\n" if self._line_is_open() else "") + message)
        return {"ok": False, "reason": reason, "bilan": message}

    def _run_document_rewrite(self, ctx, instruction, document):
        """Réécrit le document : Python lit, le LLM rédige, Python écrit une
        fois la réponse complète.

        Aucun tool call n'est demandé au modèle — c'est ce qui rend l'opération
        fiable là où le mode agentique échouait silencieusement. Le corps part
        d'un seul appel pour qu'une demande globale garde son sens ; le modèle
        rend les titres intérieurs qu'il garde, et Python redonne à chaque
        paragraphe son style : le corps ne prend jamais celui d'un titre.
        """
        found = doc_rewrite.sections(document.texts, document.styles)
        if not found:
            return self._compose_document(ctx, instruction, document)
        headings = [text for text, style in zip(document.texts, document.styles,
                                                strict=True)
                    if doc_rewrite.is_heading(style) and text.strip()]
        append = self.append_mode
        self._journal_rewrite_start(document, found, headings, append)

        self._progress.set_phase(_t("progress.writing"))
        self._append_response(_t("palette.assistant_prefix"))
        result = self._ask_rewrite(self._document_model(document), document, instruction,
                                   append)
        failure = self._ask_failed(result)
        if failure is None:
            failure = self._write_document(
                ctx, document,
                lambda: self._apply_rewrite(ctx, document, result.drafts, append),
                _t("preset.undo_rewrite_document"))
        if failure is not None:
            return failure

        body = sum(len(draft.indexes) for draft in result.drafts)
        after = sum(len(draft.paragraphs) for draft in result.drafts)
        # En ajout, l'original reste entier ; en remplacement, le modèle peut
        # avoir retiré tous les titres intérieurs.
        kept_count = (len(headings) if append
                      else whole_document.headings_kept(document, result.drafts))
        self.journal_line(
            _t("palette.journal_written", before=body, after=after),
            step=telemetry_steps.DOCUMENT_DONE,
            **{"body.paragraphs": body,
               "result.paragraphs": after,
               "headings.kept": kept_count,
               "append.mode": bool(append)})
        kept = _t("palette.title_kept") if kept_count else ""
        how = _t("palette.how_appended") if append else _t("palette.how_rewritten")
        summary = whole_document.with_tables(document, _t(
            "palette.document_summary", how=how, before=body, after=after, kept=kept))
        self._stream_response(summary)
        self.conversation.append("user", instruction, ctx.app)
        self.conversation.append("assistant", summary, ctx.app)
        return {"ok": True, "written": True, "bilan": summary}

    def _compose_document(self, ctx, instruction, document):
        """Document sans texte de corps, vide ou fait de titres seuls : le
        texte demandé est rédigé puis écrit à la fin du document. Sans
        marqueurs, même en ajout : il n'y a rien à comparer."""
        self.journal_line(_t("palette.journal_read", count=len(document.texts)),
                          step=telemetry_steps.DOCUMENT_READ,
                          **{"document.paragraphs": len(document.texts),
                             "document.headings": 0,
                             "document.tables": len(document.tables)})
        self._progress.set_phase(_t("progress.writing"))
        self._append_response(_t("palette.assistant_prefix"))
        result = whole_document.compose(self._document_model(document), document, instruction,
                                        tee=self._stream_response)
        failure = self._ask_failed(result)
        if failure is None:
            failure = self._write_document(
                ctx, document, lambda: whole_document.add_text(ctx, document, result.drafts[0]),
                _t("preset.undo_compose_document"))
        if failure is not None:
            return failure

        count = len(result.drafts[0].paragraphs)
        self.journal_line(
            _t("palette.journal_written", before=0, after=count),
            step=telemetry_steps.DOCUMENT_DONE,
            **{"body.paragraphs": 0, "result.paragraphs": count,
               "headings.kept": 0, "append.mode": bool(self.append_mode)})
        summary = whole_document.with_tables(document,
                                             _t("palette.document_composed", count=count))
        self._stream_response(summary)
        self.conversation.append("user", instruction, ctx.app)
        self.conversation.append("assistant", summary, ctx.app)
        return {"ok": True, "written": True, "bilan": summary}

    def _document_model(self, document):
        from ..core.text_filters import EXTEND_QUESTION_PATTERNS, patterns_absent_from
        return whole_document.Model(
            LLMClient(self.shell), prompts.PIPELINE_TEXT_SYSTEM,
            cancel_event=self._cancel, progress=self._progress,
            question_patterns=patterns_absent_from(document.text, EXTEND_QUESTION_PATTERNS))

    def _ask_failed(self, result):
        """Résumé du run quand le modèle n'a rien rendu à écrire : arrêt,
        question, erreur ou réponse vide. None sinon."""
        self._delta_buffer.flush()
        if self._cancelled():
            self._report_stop()
            return {"ok": False, "reason": "cancelled"}
        if result.question:
            self._stream_response("\n" + _t("preset.question_asked"))
            return {"ok": False, "reason": "model_question",
                    "bilan": _t("preset.question_asked")}
        if result.error:
            return self._report_rewrite_failure(result)
        return None

    def _write_document(self, ctx, document, apply, undo_label):
        """Écrit d'un seul passage sur le thread principal. Rend le résumé du
        run quand rien n'a été écrit (arrêt, document modifié), None sinon."""
        self._progress.set_phase(_t("progress.applying"))
        outcome = self.dispatcher.call(lambda: whole_document.write(
            ctx, document, apply, undo_label, self._cancel), timeout=30)
        if outcome == "stopped":
            self._report_stop()
            return {"ok": False, "reason": "cancelled"}
        if outcome == "changed":
            self._stream_response(_t("preset.target_changed"))
            return {"ok": False, "reason": "target_changed",
                    "bilan": _t("preset.target_changed")}
        return None

    def _ask_rewrite(self, model, document, instruction, append):
        """Tout le corps d'un seul appel ; au-delà du seuil, ou quand un
        tableau le coupe en remplacement, section par section et entre les
        tableaux, et la palette le dit : une demande globale (« en deux
        paragraphes ») s'applique alors à chaque morceau. Une seule réponse ne
        peut pas se répartir de part et d'autre d'un tableau ; en ajout, elle
        suit le document et n'a pas à le faire."""
        limit = whole_document.max_chars(self.shell)
        span = whole_document.body_span(document)
        if not append and whole_document.spans_table(document, span):
            self._stream_response(_t("palette.rewrite_around_tables") + "\n")
        elif sum(len(document.texts[i]) for i in span) <= limit:
            return whole_document.rewrite_whole(model, document, instruction,
                                                tee=self._stream_response)
        else:
            self._stream_response(_t("palette.rewrite_by_section") + "\n")
        return whole_document.rewrite(model, document, lambda _originals: instruction,
                                      limit, tee=self._stream_response)

    def _journal_rewrite_start(self, document, found, headings, append):
        self.journal_line(_t("palette.journal_read", count=len(document.texts)),
                          step=telemetry_steps.DOCUMENT_READ,
                          **{"document.paragraphs": len(document.texts),
                             "document.headings": len(headings),
                             "document.tables": len(document.tables)})
        if headings:
            self.journal_line(_t("palette.journal_heading_kept"),
                              detail=f"« {headings[0][:50]} »")
        self.journal_line(
            _t("palette.journal_rewrite_start",
               first=found[0].body[0] + 1, last=found[-1].body[-1] + 1),
            step=telemetry_steps.DOCUMENT_START,
            **{"body.paragraphs": found[-1].body[-1] - found[0].body[0] + 1,
               "append.mode": bool(append)})

    @staticmethod
    def _apply_rewrite(ctx, document, drafts, append):
        """Thread principal exclusivement. En ajout, l'original reste en place
        et le résultat suit le dernier paragraphe, entre deux marqueurs."""
        if append:
            whole_document.append_block(
                ctx, document, whole_document.rewritten_lines(document, drafts),
                "---début-du-texte-réécrit---", "---fin-du-texte-réécrit---")
        else:
            whole_document.replace(ctx, document, drafts)

    def _report_rewrite_failure(self, result):
        """Dit pourquoi le document n'a pas été réécrit."""
        if result.error != "empty_response":
            message = error_message(result.error)
            self._stream_response("⚠ " + message)
            return {"ok": False, "reason": result.error, "bilan": message}
        # Dire CE QUI s'est passé : « inexploitable » n'oriente vers aucune
        # action. Si le modèle a consommé son budget en raisonnement sans
        # rien répondre — et que la reprise élargie du client n'a pas suffi —
        # il reste à lui en demander moins : une version normale ne laisse pas
        # choisir un autre modèle.
        step = result.step
        if step.starved_by_reasoning:
            self.journal_line(
                _t("palette.journal_budget_starved"),
                step=telemetry_steps.REASONING_STARVED,
                **{"reasoning.chars": int(step.reasoning_chars),
                   "finish.reason": "length"})
            self._stream_response(_t("palette.budget_starved"))
            return {"ok": False, "reason": "reasoning_starved",
                    "bilan": _t("palette.budget_starved")}
        self.journal_line(
            _t("palette.journal_unusable"),
            step=telemetry_steps.DOCUMENT_EMPTY,
            **{"reply.chars": len(step.text or ""),
               "finish.reason": (step.finish_reason or "unknown")})
        self._stream_response(_t("palette.unusable"))
        return {"ok": False, "reason": "empty_reply", "bilan": _t("palette.unusable")}

    def _report_stop(self, observer=None):
        """Un arrêt voulu, rendu de la même façon sur chaque chemin de run.

        Le journal d'un run agentique appartient à son observer : passer par
        lui évite d'écraser les lignes d'outils déjà affichées.
        """
        if observer is None:
            self.journal_line(_stop_line())
        else:
            observer.on_stop()
        # La ligne d'arrêt ne s'accroche pas au texte déjà streamé.
        self._stream_response(("\n" if self._line_is_open() else "") + _stop_line())

    def _line_is_open(self):
        """La dernière ligne de l'échange en cours porte déjà du texte."""
        line = self._current_exchange[-1] if self._current_exchange else ""
        return bool(line) and not line.endswith(("\n", _t("palette.assistant_prefix")))

    def _finish_run(self, summary):
        """Bilan de fin : arrêté, ou l'issue du run avec le champ de prompt vidé."""
        # Un run touche presque toujours au document : l'analyse précédente
        # décrit alors un état révolu. La suivante part dès la fin du run si
        # l'onglet est affiché, sinon à sa prochaine visite.
        self.invalidate_analysis()
        if self._cancelled():
            self._show_bilan(_t("run.stopped"), "neutral")
            return
        self.dispatcher.post(
            lambda: setattr(self._models["prompt"], "Text", ""))
        label, tone = _bilan_line(summary)
        self._show_bilan(label, tone, summary.get("bilan", "").strip())

    def _settle_after_run(self):
        """Thread principal, run libéré : la pompe s'éteint, et l'onglet
        Suggestions affiché relance l'analyse du document que le run a modifié."""
        self.dispatcher.stop_pump()
        self._refresh_if_shown()

    def _set_input_enabled(self, enabled):
        """Grise le champ de saisie et les chips pendant un run.

        Un champ qui reste actif pendant le travail invite à retaper une
        demande qui sera refusée par le drapeau `busy` — sans que rien ne
        l'explique. Le griser dit la même chose, visuellement.
        """
        def _apply():
            for name in ("prompt", *self._chip_names):
                model = self._models.get(name)
                if model is None:
                    continue
                try:
                    model.Enabled = enabled
                except Exception:
                    pass          # certains modèles n'exposent pas Enabled
            prompt = self._models.get("prompt")
            if prompt is not None:
                try:
                    prompt.BackgroundColor = (dsfr.TOKENS["bg_contrast"] if enabled
                                              else dsfr.TOKENS["bg_alt"])
                except Exception:
                    pass
        self.dispatcher.post(_apply)

    def _start_pulse(self, progress=None):
        """Anime la ligne d'état tant qu'une opération longue dure.

        Sert le run ET l'analyse du document : même emplacement, même format
        (« ⠹ Analyse du document · 3 s »). Une seule mécanique à maintenir, et
        surtout un seul endroit où l'utilisateur apprend à regarder.
        """
        self._stop_pulse()
        if progress is not None:
            self._progress = progress
        stop = threading.Event()

        def _tick():
            while not stop.wait(PULSE_INTERVAL_S):
                progress = self._progress
                if progress is None:
                    return
                self._post_pulse_frame(progress, stop)

        thread = threading.Thread(target=_tick, daemon=True, name="mirai-pulse")
        self._pulse = (thread, stop)
        thread.start()

    def _post_pulse_frame(self, progress, stop):
        """Une image de la jauge, appliquée sur le thread principal. Une image
        publiée juste avant l'arrêt de sa jauge y arrive après l'état final :
        elle est alors écartée."""
        tooltip, line = progress.tooltip, progress.render()

        def _apply():
            if stop.is_set():
                return
            self.set_reasoning(tooltip)
            self.set_status(line, tone="neutral")
        self.dispatcher.post(_apply)

    def _close_reasoning(self):
        """Fin de run : on quitte le panneau et le « ⓘ » s'efface.

        Le contenu, lui, est conservé : l'utilisateur peut vouloir relire ce que
        le modèle a fait juste après coup.
        """
        def _apply():
            if self.active_tab == REASONING_PANE:
                self.select_tab(self._tab_before_reasoning or "response")
            model = self._models.get("reasoning_toggle")
            if model is not None:
                model.Label = ""
        self.dispatcher.post(_apply)

    def _stop_pulse(self):
        pulse = self._pulse
        self._pulse = None
        if pulse is not None:
            pulse[1].set()

    def _set_send_label(self, running):
        """Bascule Envoyer ⇄ Arrêter.

        Toujours par le dispatcher, même depuis le thread principal : mélanger
        écriture directe et écriture postée fait diverger l'affichage de l'état
        réel — le bouton restait sur « Arrêter » après la fin du run.
        """
        label = _t("palette.stop") if running else _t("palette.send")
        self.dispatcher.post(
            lambda: setattr(self._models["send"], "Label", label))

    def _cancelled(self):
        return self._cancel is not None and self._cancel.is_set()


def open_or_focus(uno_ctx, shell, app):
    """Ouvre la palette (ou la ramène au premier plan si déjà ouverte).

    Ce chemin sert le menu « 🤖 MIrAI », le bouton de la barre d'outils et le
    raccourci : tous trois passent par l'action `OpenAssistant`. C'est donc ici,
    et nulle part ailleurs, que se règle « ramène-moi la fenêtre » — devenu
    indispensable pour une fenêtre non modale qui peut passer derrière.
    """
    existing = _open_palette[0]
    if existing is not None:
        try:
            existing.bring_to_front()
            # Rouvrir une palette DÉJÀ ouverte n'est pas une ouverture : le
            # confondre avec elle gonflerait AssistantOpen d'un geste qui dit
            # surtout que la fenêtre s'était perdue derrière le document.
            telemetry_steps.emit(shell, telemetry_steps.PALETTE_REFOCUSED)
            return existing
        except Exception:
            _open_palette[0] = None
    palette = AssistantPalette(uno_ctx, shell, app)
    _open_palette[0] = palette
    palette.show()
    return palette

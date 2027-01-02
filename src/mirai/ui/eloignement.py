"""Écrans Éloignement : nouvel acte, recherche de dossier, volet du document lié.

- E1 « Nouvel acte depuis Éloignement » : catalogue des modèles, recherche.
- E2 « Rechercher un dossier » : un seul champ, résultats, en-tête du dossier.
- E3 volet « Éloignement » du document lié (fenêtre non modale posée sur la
  fenêtre du document) : dossier, personne, modèle, version, état de
  l'enregistrement, balises à compléter, actions.
- E2b « Options de génération » : ce que le modèle exige, décrit par Éloignement.
- E4 conflit de version, E5 actualisation depuis le dossier.
- Menu « Éloignement » de la barre de menus (Nouvel acte, Remplir depuis un
  dossier, Session MirAI), posé à l'exécution comme la barre d'outils.

Session MirAI : l'assistant marche sans elle (jeton du DM), Éloignement non.
Son état s'affiche dans le volet, avec « Se reconnecter » ; la connexion n'est
proposée que sur un geste de l'agent, jamais par un appel de fond.

Libellés en français, ceux de la conception de la messagerie (« Rechercher un
dossier », « Valider »). Tout le réseau part dans un thread de travail (tools
du moteur) ; ce qui touche UNO revient par le dispatcher de la session.
"""

import threading
import time

import uno
import unohelper

from ..core.context import ToolContext
from ..core.eloignement import fill
from ..core.eloignement import link as link_mod
from ..core.eloignement import options as options_mod
from ..core.eloignement import snapshot as snapshot_mod
from ..core.eloignement.session import DISABLED, FEATURE, get_session, session_lost
from ..core.eloignement.tools import registry as tools_registry
from ..core.shell_facade import SESSION_SIGNED_OUT
from ..core.tool_calls import ToolResult
from . import dsfr, measured
from . import eloignement_deck as deck

try:
    from com.sun.star.awt import XItemListener as _XItemListener
    from com.sun.star.awt import XKeyListener as _XKeyListener
    from com.sun.star.awt import XTopWindowListener as _XTopWindowListener
except ImportError:  # hors LibreOffice
    _XItemListener = _XKeyListener = _XTopWindowListener = None

try:
    from com.sun.star.document import XDocumentEventListener as _XDocumentEventListener
except ImportError:  # hors LibreOffice
    _XDocumentEventListener = None

try:
    from com.sun.star.awt.Key import RETURN as KEY_RETURN
except Exception:
    KEY_RETURN = 1280

try:
    from com.sun.star.beans import PropertyValue
except Exception:
    PropertyValue = None

try:
    from com.sun.star.awt.MessageBoxType import INFOBOX, QUERYBOX
except Exception:
    INFOBOX = QUERYBOX = None

TITLE = "Éloignement"
TONES = {"neutral": "text_body", "success": "success", "warning": "warning", "error": "error"}

STATUTS = {
    "brouillon": "brouillon",
    "en_construction": "en construction",
    "en_instruction": "en instruction",
    "signe": "signé",
    "archive": "archivé",
    "actif": "actif",
}
ARCHIVED = "Ce dossier est archivé : aucune pièce ne peut plus y être ajoutée."
DRAFT = "Ce dossier est un brouillon : il ne peut pas encore recevoir d'acte."


def _bases(*interfaces):
    return (unohelper.Base,) + tuple(i for i in interfaces if isinstance(i, type))


# -- présentation des dossiers (pur) --------------------------------------------------

def fr_date(value):
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return f"{text[8:10]}/{text[5:7]}/{text[0:4]}"
    return text


def statut_label(dossier):
    detail = str(dossier.get("statut_detaille") or dossier.get("statut") or "")
    return STATUTS.get(detail, detail.replace("_", " "))


def mesure_label(dossier):
    mesure = dossier.get("mesure_envisagee") or dossier.get("mesure")
    if isinstance(mesure, dict):
        return str(mesure.get("libelle") or mesure.get("type") or "")
    return str(mesure or "")


def person_label(dossier):
    ident = dossier.get("identite") or {}
    who = f"{str(ident.get('nom') or '').upper()} {ident.get('prenom') or ''}".strip()
    return who or "identité non renseignée"


def resume_line(dossier):
    """« NOM Prénom · né(e) le JJ/MM/AAAA · mesure · statut · dossier n° X »."""
    ident = dossier.get("identite") or {}
    parts = [person_label(dossier)]
    if ident.get("date_naissance"):
        parts.append(f"né(e) le {fr_date(ident['date_naissance'])}")
    if ident.get("numero_etranger"):
        parts.append(f"n° étranger {ident['numero_etranger']}")
    parts += [mesure_label(dossier), statut_label(dossier), f"dossier n° {dossier.get('id')}"]
    return " · ".join(p for p in parts if p)


def blocked_reason(dossier):
    """Pourquoi ce dossier ne peut pas recevoir d'acte, ou ""."""
    detail = str(dossier.get("statut_detaille") or "")
    if detail == "archive" or dossier.get("archive") is True:
        return ARCHIVED
    if detail == "brouillon" or dossier.get("statut") == "brouillon":
        return DRAFT
    return ""


def header_text(dossier):
    ident = dossier.get("identite") or {}
    lines = [f"Dossier n° {dossier.get('id')} — {statut_label(dossier)}", person_label(dossier)]
    born = []
    if ident.get("date_naissance"):
        born.append(f"Né(e) le {fr_date(ident['date_naissance'])}")
    if ident.get("nationalite"):
        born.append(f"Nationalité : {ident['nationalite']}")
    if born:
        lines.append("  ·  ".join(born))
    if ident.get("numero_etranger"):
        lines.append(f"N° étranger : {ident['numero_etranger']}")
    if mesure_label(dossier):
        lines.append(f"Mesure envisagée : {mesure_label(dossier)}")
    return "\n".join(lines)


def modele_line(modele):
    chemin = str(modele.get("chemin") or "").strip()
    nom = str(modele.get("nom") or modele.get("id") or "")
    return f"{chemin} › {nom}" if chemin else nom


def save_hint(dossier):
    """Rappel du volet : il n'y a pas de bouton d'envoi, c'est Ctrl+S."""
    return f"Ctrl+S enregistre dans le dossier n° {dossier} d'Éloignement."


def change_line(change, labels):
    """Une ligne de E5. Un passage retouché à la main n'est pas cité : son
    étendue n'est plus sûre (une frappe par-dessus la valeur peut ne garder
    que la première lettre dans le signet)."""
    label = labels.get(change["balise"], change["balise"])
    if change.get("modified_by_hand") and not change["current"] and not change.get("bookmark"):
        # Balise sans valeur à la génération : rien ne dit où elle va.
        return (f"{label} : vide à la génération, à reporter à la main "
                f"(dossier : « {change['new']} »)")
    if (change.get("modified_by_hand") and not change.get("bookmark")
            and snapshot_mod.too_short(change["current"], change["new"])):
        # « e », « M » : jamais cherchés dans le texte ordinaire.
        return (f"{label} : valeur trop courte pour être remplacée sans risque, à reporter "
                f"à la main ({_quoted(change['current'])} → {_quoted(change['new'])})")
    if change.get("modified_by_hand"):
        return f"{label} : modifié à la main, non remplacé (dossier : « {change['new']} »)"
    return f"{label} : {_quoted(change['current'])} → {_quoted(change['new'])}"


def _quoted(value):
    return f"« {value} »" if value else "(vide)"


# -- tâches de fond ------------------------------------------------------------------

def _noop():
    return None


def background(session, work, on_done):
    """Lance `work()` dans un thread ; `on_done(résultat, erreur)` revient sur le
    thread principal. Un pouls garde la pompe du dispatcher éveillée pendant
    l'attente du réseau (voir core/ui_thread.py)."""
    dispatcher = session.dispatcher
    done = threading.Event()
    dispatcher.start_pump()

    def pulse():
        while not done.wait(0.2):
            dispatcher.post(_noop)

    def run():
        try:
            result, error = work(), None
        except Exception as exc:  # remonté à l'écran, jamais avalé
            result, error = None, exc
        done.set()
        dispatcher.post(lambda: on_done(result, error))

    threading.Thread(target=pulse, name="mirai-eloignement-pouls", daemon=True).start()
    threading.Thread(target=run, name="mirai-eloignement", daemon=True).start()


_registry = [None]


def call_tool(session, model, name, args, on_done):
    """Exécute un tool Éloignement en fond ; on_done(ToolResult) sur le thread principal."""
    if _registry[0] is None:
        _registry[0] = tools_registry()
    try:
        controller = model.getCurrentController() if model is not None else None
    except Exception:
        controller = None
    ctx = ToolContext(model, controller, "writer", session.shell, dispatcher=session.dispatcher)

    def finish(result, error):
        if error is not None or result is None:
            result = ToolResult("", False, "", error=str(error or "échec"))
        on_done(result)

    background(session, lambda: _registry[0].call_tool(name, args, ctx), finish)


# -- petits composants UNO -------------------------------------------------------------

class _Items(*_bases(_XItemListener)):
    def __init__(self, on_change):
        self._on_change = on_change

    def itemStateChanged(self, _event):
        try:
            self._on_change()
        except Exception:
            pass

    def disposing(self, _event):
        pass


class _Enter(*_bases(_XKeyListener)):
    def __init__(self, on_enter):
        self._on_enter = on_enter

    def keyPressed(self, event):
        if getattr(event, "KeyCode", None) == KEY_RETURN:
            try:
                self._on_enter()
            except Exception:
                pass

    def keyReleased(self, _event):
        pass

    def disposing(self, _event):
        pass


class _Closer(*_bases(_XTopWindowListener)):
    def __init__(self, on_close):
        self._on_close = on_close

    def windowClosing(self, _event):
        self._on_close()

    def windowOpened(self, _event):
        pass

    def windowClosed(self, _event):
        pass

    def windowMinimized(self, _event):
        pass

    def windowNormalized(self, _event):
        pass

    def windowActivated(self, _event):
        pass

    def windowDeactivated(self, _event):
        pass

    def disposing(self, _event):
        pass


class Form:
    """Un dialogue DSFR construit en coordonnées pixel, et ses contrôles."""

    fits_text = False       # vrai : `run` replace les contrôles d'après leurs textes
    elastic = ()            # textes dont la zone suit ce qu'ils disent

    def __init__(self, session, title, width, height):
        self.session = session
        self.boxes = {}         # la place dessinée de chaque contrôle
        self._placed = {}       # celle où il est, une fois les textes mesurés
        self._grown = 0
        self._hidden = set()
        self.dialog, self.model = dsfr.make_dialog(session.shell.uno_ctx, title, width, height)
        self.font = dsfr.probe_font(session.shell.toolkit())
        self.models = {}
        self.handlers = []
        self.result = None

    def control(self, name):
        return self.dialog.getControl(name)

    def label(self, name, text, x, y, w, h, bold=False, tone="text_body", size=8,
              multiline=False):
        _, model = dsfr.add_control(self.dialog, self.model, name, "FixedText", x, y, w, h, {
            "Label": text, "FontName": self.font, "FontHeight": size,
            "FontWeight": 150.0 if bold else 100.0,
            "TextColor": dsfr.TOKENS.get(tone, dsfr.TOKENS["text_body"]),
            "MultiLine": multiline,
        })
        self.models[name] = model
        self.boxes[name] = (x, y, w, h)

    def _needed_width(self, name):
        """Ce que demande un bouton sur une ligne ; 0 pour un texte, qui passe à
        la ligne, et pour un bouton caché, qui ne prend la place de personne."""
        if name in self._hidden or getattr(self.models[name], "MultiLine", False):
            return 0
        try:
            return int(self.control(name).getPreferredSize().Width)
        except Exception:
            return 0

    def _needed_height(self, name, width):
        """Ce que demande le texte à cette largeur ; None s'il ne se mesure pas
        (contrôle pas encore à l'écran)."""
        try:
            control, text = self.control(name), str(self.models[name].Label)
            if not text:
                return 0
            if control.getPeer() is None:
                return None
            size = uno.createUnoStruct("com.sun.star.awt.Size", width, 0)
            return int(control.calcAdjustedSize(size).Height)
        except Exception:
            return None

    def settle(self):
        """Replace les contrôles d'après la taille réelle de leurs textes. Rend
        le bas du dernier."""
        places = measured.arrange(self.boxes, self._needed_width, self._needed_height,
                                  self.elastic)
        for name, place in places.items():
            if self._placed.get(name) != place:
                try:
                    self.control(name).setPosSize(*place, dsfr.POSSIZE)
                except Exception:
                    continue
                self._placed[name] = place
        return max((y + h for _x, y, _w, h in places.values()), default=0)

    def fit_dialog(self):
        """Replace les contrôles, puis donne au dialogue la hauteur qu'ils prennent."""
        drawn = max((y + h for _x, y, _w, h in self.boxes.values()), default=0)
        grown = self.settle() - drawn
        try:
            box = self.dialog.getPosSize()
            if grown != self._grown:
                self.dialog.setPosSize(box.X, box.Y, box.Width, box.Height + grown - self._grown,
                                       dsfr.POSSIZE)
                self._grown = grown
        except Exception:
            pass

    def set_label(self, name, text, tone=None):
        model = self.models.get(name)
        if model is None:
            return
        try:
            model.Label = text
            if tone:
                model.TextColor = dsfr.TOKENS.get(tone, dsfr.TOKENS["text_body"])
            self.control(name).setText(text)
        except Exception:
            pass

    def edit(self, name, x, y, w, h, on_enter=None):
        control, model = dsfr.add_control(self.dialog, self.model, name, "Edit", x, y, w, h, {
            "FontName": self.font, "FontHeight": 9})
        self.models[name] = model
        self.boxes[name] = (x, y, w, h)
        if on_enter is not None:
            handler = _Enter(on_enter)
            control.addKeyListener(handler)
            self.handlers.append(handler)

    def text(self, name):
        try:
            return str(self.control(name).getText() or "")
        except Exception:
            return str(getattr(self.models.get(name), "Text", "") or "")

    def listbox(self, name, x, y, w, h, on_select=None, multi=False, dropdown=False):
        control, model = dsfr.add_control(self.dialog, self.model, name, "ListBox", x, y, w, h, {
            "FontName": self.font, "FontHeight": 8, "Dropdown": dropdown,
            "MultiSelection": multi, "StringItemList": ()})
        self.models[name] = model
        self.boxes[name] = (x, y, w, h)
        if on_select is not None:
            handler = _Items(on_select)
            control.addItemListener(handler)
            self.handlers.append(handler)

    def set_items(self, name, lines, selected=()):
        model = self.models[name]
        model.StringItemList = tuple(lines)
        model.SelectedItems = tuple(selected)

    def selected(self, name):
        try:
            return list(self.control(name).getSelectedItemsPos())
        except Exception:
            return list(getattr(self.models[name], "SelectedItems", ()) or ())

    def button(self, name, text, x, y, w, h, on_click, primary=False):
        maker = dsfr.add_primary_button if primary else dsfr.add_chip
        control, model = maker(self.dialog, self.model, name, text, x, y, w, h, self.font,
                               on_click)
        self.models[name] = model
        self.boxes[name] = (x, y, w, h)
        self.handlers.append(control)

    def link(self, name, text, x, y, w, h, on_click):
        control, model = dsfr.add_link(self.dialog, self.model, name, text, x, y, w, h,
                                       self.font, on_click)
        self.models[name] = model
        self.boxes[name] = (x, y, w, h)
        self.handlers.append(control)

    def show(self, name, visible):
        (self._hidden.discard if visible else self._hidden.add)(name)
        try:
            self.control(name).setVisible(bool(visible))
        except Exception:
            pass

    def close(self, result=None):
        self.result = result
        try:
            self.dialog.endExecute()
        except Exception:
            pass

    def run(self):
        """Exécution modale, posée et centrée sur la fenêtre du document ; rend `result`.

        Sans pair créé sur une fenêtre parente, `execute()` rend la main aussitôt
        sous macOS, sans rien afficher."""
        try:
            parent = _parent_window(self.session)
            if parent is not None:
                self.dialog.createPeer(self.session.shell.toolkit(), parent)
                if self.fits_text:
                    self.fit_dialog()
                _center_on(self.dialog, parent)
            self.dialog.execute()
        finally:
            try:
                self.dialog.dispose()
            except Exception:
                pass
        return self.result


# -- préfecture au nom de laquelle l'agent agit ---------------------------------------------

def prefecture_label(code, name=""):
    """« 13 — Préfecture des Bouches-du-Rhône », ou le code seul sans nom connu."""
    return f"{code} — {name}" if name and name != code else code


class PrefecturePicker:
    """Liste « Préfecture » d'un dialogue, montrée seulement quand l'agent a le
    choix : rattaché à plusieurs préfectures, ou administrateur (toutes).

    `on_ready(choisie)` est appelé quand la liste est connue, puis à chaque
    choix : faux tant que l'agent doit encore choisir. Sans liste (une seule
    préfecture, Éloignement qui ne propose pas le choix, panne), il l'est une
    fois avec vrai : Éloignement retient alors la préfecture de l'agent."""

    WIDTH = 230

    def __init__(self, form, x, y, on_ready):
        self.form = form
        self.on_ready = on_ready
        self.names = []
        form.label("pref_label", "Préfecture :", x, y + 5, 70, 20)
        form.listbox("pref", x + 72, y, self.WIDTH - 72, 26, on_select=self.changed,
                     dropdown=True)
        self._visible(False)
        background(form.session, form.session.prefectures, self.loaded)

    def _visible(self, visible):
        self.form.show("pref_label", visible)
        self.form.show("pref", visible)

    def loaded(self, offer, error):
        if error is not None:
            self.form.session.log(f"[eloignement] préfectures illisibles : {error}")
        names = list((offer or {}).get("prefectures") or [])
        if len(names) < 2:
            self.on_ready(True)
            return
        self.names = names
        chosen = str(offer.get("choisie") or "")
        selected = (names.index(chosen),) if chosen in names else ()
        labels = offer.get("noms") or {}
        self.form.set_items("pref", [prefecture_label(n, labels.get(n, "")) for n in names],
                            selected)
        self._visible(True)
        self.on_ready(bool(selected))

    def changed(self):
        picked = self.form.selected("pref")
        if not picked or picked[0] >= len(self.names):
            return
        self.form.session.choose_prefecture(self.names[picked[0]])
        self.on_ready(True)

    def missing(self):
        """Vrai si la liste est montrée sans préfecture choisie."""
        return bool(self.names) and not self.form.selected("pref")


CHOOSE_PREFECTURE = "Choisissez la préfecture pour laquelle vous agissez."


# -- E1 : nouvel acte -------------------------------------------------------------------

class ModeleDialog(Form):
    def __init__(self, session, model, can_fill):
        super().__init__(session, "Nouvel acte depuis Éloignement", 580, 470)
        self.doc = model
        self.modeles = []
        self.label("intro", "Choisissez un modèle d'acte de votre préfecture.", 16, 12, 318, 20)
        self.edit("q", 16, 40, 420, 28, on_enter=self.search)
        self.button("go", "Rechercher", 446, 40, 118, 28, self.search)
        self.listbox("list", 16, 78, 548, 280)
        self.label("status", "Chargement du catalogue…", 16, 366, 548, 20, tone="text_mention")
        if can_fill:
            self.label("fill_intro", "Ce document contient des balises :", 16, 396, 230, 20)
            self.button("fill", "Remplir depuis un dossier", 246, 390, 220, 30,
                        lambda: self.close(("remplir", None)))
        self.link("cancel", "Annuler", 360, 426, 80, 28, lambda: self.close(None))
        self.button("ok", "Valider", 450, 424, 114, 32, self.validate, primary=True)
        self.picker = PrefecturePicker(self, 564 - PrefecturePicker.WIDTH, 6, self._prefecture)

    def _prefecture(self, chosen):
        """Le catalogue est celui de la préfecture : il se recharge à chaque choix."""
        self.modeles = []
        self.set_items("list", [])
        if chosen:
            self.search()
        else:
            self.set_label("status", CHOOSE_PREFECTURE, "warning")

    def search(self):
        if self.picker.missing():
            self.set_label("status", CHOOSE_PREFECTURE, "warning")
            return
        self.set_label("status", "Recherche…", "text_mention")
        call_tool(self.session, self.doc, "eloignement_lister_modeles",
                  {"q": self.text("q").strip()}, self._loaded)

    def _loaded(self, result):
        if not result.ok:
            self.set_label("status", "Catalogue indisponible : " + result.error, "error")
            if offer_reconnect(self.session, result.error):
                self.search()
            return
        self.modeles = [m for m in result.data.get("modeles", []) if isinstance(m, dict)]
        self.set_items("list", [modele_line(m) for m in self.modeles])
        self.set_label("status", f"{len(self.modeles)} modèle(s)." if self.modeles
                       else "Aucun modèle ne correspond.", "text_mention")

    def validate(self):
        picked = self.selected("list")
        if not picked or picked[0] >= len(self.modeles):
            self.set_label("status", "Choisissez un modèle dans la liste.", "warning")
            return
        self.close(("modele", self.modeles[picked[0]]))


# -- E2 : rechercher un dossier -----------------------------------------------------------

class DossierDialog(Form):
    def __init__(self, session, model, intro, pick_prefecture=False):
        super().__init__(session, "Rechercher un dossier", 640, 540)
        self.doc = model
        self.dossiers = []
        self.header = {}
        self.picker = None
        self.label("intro", intro, 16, 12, 378 if pick_prefecture else 608, 20)
        self.label("hint",
                   "Prénom, nom et date de naissance, numéro étranger ou numéro de dossier.",
                   16, 32, 608, 18, tone="text_mention", size=7)
        self.edit("q", 16, 54, 480, 28, on_enter=self.search)
        self.button("go", "Rechercher", 506, 54, 118, 28, self.search)
        self.listbox("list", 16, 92, 608, 200, on_select=self.on_select)
        self.label("header_title", "En-tête du dossier", 16, 302, 608, 18, bold=True)
        self.label("header", "Sélectionnez un dossier pour contrôler son en-tête.",
                   16, 322, 608, 110, multiline=True, tone="text_mention")
        self.label("status", "", 16, 440, 608, 20, tone="text_mention")
        self.link("cancel", "Annuler", 420, 494, 80, 28, lambda: self.close(None))
        self.button("ok", "Valider", 510, 492, 114, 32, self.validate, primary=True)
        if pick_prefecture:
            self.picker = PrefecturePicker(self, 624 - PrefecturePicker.WIDTH, 6,
                                           self._prefecture)

    def _prefecture(self, chosen):
        """Les dossiers sont ceux de la préfecture : un nouveau choix vide la liste."""
        self.dossiers, self.header = [], {}
        self.set_items("list", [])
        if not chosen:
            self.set_label("status", CHOOSE_PREFECTURE, "warning")
        elif len(self.text("q").strip()) >= 2:
            self.search()
        else:
            self.set_label("status", "", "text_mention")

    def search(self):
        if self.picker is not None and self.picker.missing():
            self.set_label("status", CHOOSE_PREFECTURE, "warning")
            return
        q = self.text("q").strip()
        if len(q) < 2:
            self.set_label("status", "Saisissez au moins deux caractères.", "warning")
            return
        self.set_label("status", "Recherche…", "text_mention")
        call_tool(self.session, self.doc, "eloignement_rechercher_dossier", {"q": q},
                  lambda result: self._found(result, q))

    def _found(self, result, q):
        if not result.ok:
            self.set_label("status", "Recherche impossible : " + result.error, "error")
            if offer_reconnect(self.session, result.error):
                self.search()
            return
        self.dossiers = [d for d in result.data.get("dossiers", []) if isinstance(d, dict)]
        self.set_items("list", [resume_line(d) for d in self.dossiers])
        self.header = {}
        self.set_label("header", "Sélectionnez un dossier pour contrôler son en-tête.",
                       "text_mention")
        self.set_label("status", f"{len(self.dossiers)} dossier(s)." if self.dossiers
                       else f"Aucun dossier ne correspond à « {q} ».", "text_mention")

    def _current(self):
        picked = self.selected("list")
        if picked and picked[0] < len(self.dossiers):
            return self.dossiers[picked[0]]
        return None

    def on_select(self):
        dossier = self._current()
        if dossier is None:
            return
        self.header = dict(dossier)
        self.set_label("header", header_text(dossier), "text_body")
        reason = blocked_reason(dossier)
        self.set_label("status", reason, "warning" if reason else "text_mention")
        wanted = dossier.get("id")
        call_tool(self.session, self.doc, "eloignement_lire_dossier", {"dossier": str(wanted)},
                  lambda result: self._header(result, wanted))

    def _header(self, result, wanted):
        current = self._current()
        if not result.ok or current is None or current.get("id") != wanted:
            return
        full = dict(current)
        full.update(result.data.get("dossier") or {})
        self.header = full
        self.set_label("header", header_text(full), "text_body")
        reason = blocked_reason(full)
        if reason:
            self.set_label("status", reason, "warning")

    def validate(self):
        dossier = self.header if self.header else self._current()
        if not dossier:
            self.set_label("status", "Choisissez un dossier dans la liste.", "warning")
            return
        reason = blocked_reason(dossier)
        if reason:
            self.set_label("status", reason, "warning")
            return
        self.close(dossier)


# -- E2b : options de génération ---------------------------------------------------------

class OptionsDialog(Form):
    """Une ligne par option exigée : liste si Éloignement donne les valeurs, saisie sinon."""

    ROW = 54

    def __init__(self, session, modele, wanted):
        height = 120 + self.ROW * len(wanted)
        super().__init__(session, "Options de génération", 560, height)
        self.wanted = wanted
        self.label("intro", f"Éloignement a besoin de ces options pour « {modele_line(modele)} ».",
                   16, 12, 528, 34, multiline=True)
        y = 52
        for i, option in enumerate(wanted):
            self.label(f"l{i}", option.libelle, 16, y, 528, 18, bold=True)
            choices = option.choices()
            if choices:
                self.listbox(f"o{i}", 16, y + 20, 528, 26, dropdown=True)
                picked = [k for k, c in enumerate(choices) if c["valeur"] == option.defaut]
                self.set_items(f"o{i}", [c["libelle"] for c in choices], picked[:1])
            else:
                self.edit(f"o{i}", 16, y + 20, 528, 26)
                if option.defaut is not None:
                    self.models[f"o{i}"].Text = str(option.defaut)
            y += self.ROW
        self.label("status", "", 16, y, 528, 20, tone="warning")
        self.link("cancel", "Annuler", 330, y + 28, 80, 28, lambda: self.close(None))
        self.button("ok", "Valider", 420, y + 26, 124, 32, self.validate, primary=True)

    def _answers(self):
        answers = {}
        for i, option in enumerate(self.wanted):
            choices = option.choices()
            if not choices:
                answers[option.option] = self.text(f"o{i}")
                continue
            picked = self.selected(f"o{i}")
            if picked and picked[0] < len(choices):
                answers[option.option] = choices[picked[0]]["valeur"]
        return answers

    def validate(self):
        try:
            body = options_mod.build(self.wanted, self._answers())
        except ValueError as exc:
            self.set_label("status", str(exc), "warning")
            return
        self.close(body)


# -- E4 : conflit, E5 : actualiser -----------------------------------------------------------

class ConflictDialog(Form):
    def __init__(self, session, dossier):
        super().__init__(session, "Conflit de version", 560, 220)
        self.label("text", "Le document a été modifié dans Éloignement depuis votre version.\n"
                           f"Rien n'a été écrasé dans le dossier n° {dossier}.",
                   16, 14, 528, 60, multiline=True)
        self.button("mine", "Garder ma version comme nouvelle version", 16, 90, 528, 32,
                    lambda: self.close("mine"), primary=True)
        self.button("theirs", "Ouvrir la version du dossier", 16, 132, 528, 30,
                    lambda: self.close("theirs"))
        self.link("cancel", "Annuler (l'envoi reste en attente)", 16, 178, 528, 24,
                  lambda: self.close(None))


class RefreshDialog(Form):
    def __init__(self, session, changes, labels):
        super().__init__(session, "Actualiser depuis le dossier", 640, 420)
        self.changes = changes
        self.label("intro", "Ces valeurs du dossier diffèrent du document : sélectionnez celles "
                            "à reprendre. Un passage modifié à la main n'est jamais remplacé.",
                   16, 12, 608, 40, multiline=True)
        self.listbox("list", 16, 58, 608, 280, multi=True)
        self.set_items("list", [change_line(c, labels) for c in changes],
                       [i for i, c in enumerate(changes) if not c.get("modified_by_hand")])
        self.link("cancel", "Annuler", 420, 374, 80, 28, lambda: self.close(None))
        self.button("ok", "Appliquer", 510, 372, 114, 32, self.apply, primary=True)

    def apply(self):
        self.close([self.changes[i] for i in self.selected("list")
                    if i < len(self.changes) and not self.changes[i].get("modified_by_hand")])


# -- E3 : volet du document lié -------------------------------------------------------------

class Panel:
    """Le document lié : dossier, état de l'envoi, balises à compléter, actions.

    Fenêtre flottante posée sur le document, ou contenu de l'onglet du volet
    latéral quand un `form` lui est donné (ui/eloignement_volet.py)."""

    WIDTH = 330
    HEIGHT = 600

    def __init__(self, ui, model, form=None):
        self.ui = ui
        self.session = ui.session
        self.doc = model
        self.floating = form is None
        self.form = form or Form(self.session, TITLE, self.WIDTH, self.HEIGHT)
        self.labels_shown = []
        f = self.form
        w = self.WIDTH - 32
        f.label("title", "", 16, 12, w, 22, bold=True, size=10)
        f.label("person", "", 16, 38, w, 18)
        f.label("modele", "", 16, 58, w, 18, tone="text_mention")
        f.label("version", "", 16, 78, w, 18, tone="text_mention")
        f.label("save_hint", "", 16, 98, w, 18, bold=True, tone="primary")
        f.label("state", "", 16, 118, w, 36, multiline=True)
        f.label("todo", "À compléter", 16, 158, w, 18, bold=True)
        f.listbox("empty", 16, 178, w, 118, on_select=self.go_to)
        f.label("session", "", 16, 304, w, 32, multiline=True)
        y = 340
        for name, text, action in (
                ("reconnect", "Se reconnecter", self.reconnect),
                ("fill", "Remplir depuis un dossier", self.fill_from_dossier),
                ("refresh", "Actualiser depuis le dossier", self.refresh_values),
                ("conflict", "Résoudre le conflit…", self.resolve),
                ("retry", "Réessayer l'envoi", self.retry),
                ("copy", "Enregistrer une copie sur le poste", self.save_copy),
                ("open", "Ouvrir le dossier dans Éloignement", self.open_dossier)):
            f.button(name, text, 16, y, w, 28, action)
            y += 34
        if self.floating:
            self._float(model)
        self.render()
        if self.floating:
            f.dialog.setVisible(True)

    def _float(self, model):
        f = self.form
        closer = _Closer(self.close)
        f.handlers.append(closer)
        frame = model.getCurrentController().getFrame()
        parent = frame.getContainerWindow()
        f.dialog.createPeer(self.session.shell.toolkit(), parent)
        try:
            f.dialog.addTopWindowListener(closer)
        except Exception:
            pass
        try:
            ps = parent.getPosSize()
            if ps.Width > 0 and ps.Height > 0:
                f.dialog.setPosSize(ps.X + max(0, ps.Width - self.WIDTH - 24), ps.Y + 90, 0, 0,
                                    dsfr.POS)
        except Exception:
            pass

    def bring_to_front(self):
        if not self.floating:
            deck.show_deck(self.doc)
            return
        try:
            self.form.dialog.setVisible(True)
            self.form.dialog.getPeer().toFront()
        except Exception:
            pass

    def render(self):
        f = self.form
        session = self.session
        state = session.attach(self.doc)
        link = link_mod.read_link(self.doc)
        if link is None:
            f.set_label("title", "Document non lié")
            f.set_label("person", "Ce document n'est lié à aucun dossier.")
            for name in ("modele", "version", "save_hint", "state"):
                f.set_label(name, "")
        else:
            f.set_label("title", f"Lié au dossier n° {link.dossier}")
            header = state.header or {}
            f.set_label("person", person_label(header) if header else "")
            f.set_label("modele", "Modèle : " + (state.modele_nom or link.modele or "—"))
            f.set_label("version", "Version : " + (link.version or "—"))
            f.set_label("save_hint", save_hint(link.dossier))
            text, tone = session.describe(self.doc)
            f.set_label("state", text, TONES.get(tone, "text_body"))
        try:
            names = fill.remaining(self.doc, state.empty)
        except Exception:
            names = list(state.empty)
        self.labels_shown = names
        f.set_items("empty", [f"{state.labels.get(n, n)}  ({n})" if state.labels.get(n, n) != n
                              else n for n in names])
        f.set_label("todo", f"À compléter ({len(names)})" if names else "À compléter : rien")
        entry = session.outbox.get(state.key) if state.key else None
        f.show("fill", link is None and bool(names))
        f.show("refresh", link is not None)
        f.show("conflict", entry is not None and entry.state == "conflit")
        f.show("retry", entry is not None and entry.state == "attente")
        f.show("copy", link is not None)
        interface = ((state.header or {}).get("_links") or {}).get("interface")
        f.show("open", bool(interface))
        text, tone, offer = session.session_line(self.doc)
        f.set_label("session", text, TONES.get(tone, "text_body"))
        f.show("reconnect", offer)

    def reconnect(self):
        self.ui.reconnect(self.doc)

    def fill_from_dossier(self):
        self.ui.fill_flow_for(self.doc)

    def go_to(self):
        picked = self.form.selected("empty")
        if picked and picked[0] < len(self.labels_shown):
            fill.go_to(self.doc, self.labels_shown[picked[0]])

    def refresh_values(self):
        self.form.set_label("state", "Lecture des valeurs du dossier…", "text_mention")
        call_tool(self.session, self.doc, "eloignement_lire_ecarts", {}, self._changes)

    def _changes(self, result):
        if not result.ok:
            self.form.set_label("state", "Actualisation impossible : " + result.error, "error")
            return
        changes = result.data.get("ecarts") or []
        if not changes:
            self.session.set_status(self.doc, "Le document est à jour avec le dossier.", "success")
            return
        accepted = RefreshDialog(self.session, changes, result.data.get("libelles") or {}).run()
        if not accepted:
            self.render()
            return
        call_tool(self.session, self.doc, "eloignement_appliquer_ecarts", {"ecarts": accepted},
                  lambda r: self.session.set_status(
                      self.doc, r.content if r.ok else "Actualisation impossible : " + r.error,
                      "success" if r.ok else "error"))

    def resolve(self):
        self.ui.show_conflict(self.doc)

    def retry(self):
        state = self.session.attach(self.doc)
        if state.key:
            self.session.outbox.keep_mine(state.key)
        self.session.kick()
        self.render()

    def save_copy(self):
        """Copie sur le poste : rien n'est envoyé, la copie garde le lien."""
        try:
            ctx = self.session.shell.uno_ctx
            picker = ctx.getServiceManager().createInstanceWithContext(
                "com.sun.star.ui.dialogs.FilePicker", ctx)
            picker.initialize((1,))   # FILESAVE_SIMPLE
            picker.appendFilter("Texte ODF (.odt)", "*.odt")
            try:
                title = self.doc.getDocumentProperties().Title or ""
            except Exception:
                title = ""
            picker.setDefaultName((title or "acte") + ".odt")
            if picker.execute() != 1:
                return
            url = picker.getSelectedFiles()[0]
            if not url.lower().endswith(".odt"):
                url += ".odt"
            args = ()
            if PropertyValue is not None:
                prop = PropertyValue()
                prop.Name, prop.Value = "FilterName", "writer8"
                args = (prop,)
            self.doc.storeToURL(url, args)
            self.session.set_status(
                self.doc, "Copie enregistrée sur le poste (elle garde le lien).", "success")
        except Exception as exc:
            self.form.set_label("state", f"Copie impossible : {exc}", "error")

    def open_dossier(self):
        state = self.session.attach(self.doc)
        url = ((state.header or {}).get("_links") or {}).get("interface")
        if url:
            try:
                self.session.shell.open_link(url)
            except Exception as exc:
                self.form.set_label("state", f"Ouverture impossible : {exc}", "error")

    def close(self):
        for key in [k for k, panel in self.ui.panels.items() if panel is self]:
            del self.ui.panels[key]
        if not self.floating:
            return                    # le volet latéral dispose de sa fenêtre
        try:
            self.form.dialog.setVisible(False)
            self.form.dialog.dispose()
        except Exception:
            pass


# -- contrôleur -------------------------------------------------------------------------

RENEWAL_FAILED = ("La session MirAI n'a pas pu être renouvelée : le service de connexion "
                  "ne répond pas, ou il a refusé.\n\nOuvrir la connexion dans votre "
                  "navigateur ? Sans réseau, mieux vaut réessayer plus tard.")


class EloignementUI:
    """L'interface branchée sur la session (`session.ui`)."""

    def __init__(self, session):
        self.session = session
        self.panels = {}
        self._renewing = False

    def panel_of(self, model):
        """Le volet de ce document. Deux mandataires UNO du même document sont
        égaux sans être le même objet Python : l'identité ne suffit pas."""
        panel = self.panels.get(id(model))
        if panel is None:
            for candidate in self.panels.values():
                try:
                    if candidate.doc == model:
                        return candidate
                except Exception:
                    continue
        return panel

    # appelés par la session -----------------------------------------------------
    def show_panel(self, model):
        panel = self.panel_of(model)
        if panel is not None:
            panel.render()
            panel.bring_to_front()
            return panel
        if deck.show_deck(model):
            return self.panel_of(model)          # posé par le volet de la fenêtre
        panel = Panel(self, model)
        self.panels[id(model)] = panel
        self.load_context(model)
        return panel

    def embed_panel(self, model, form):
        """Le document lié, dans l'onglet du volet latéral de sa fenêtre. Il
        y remplace le volet que ce document aurait déjà ailleurs."""
        shown = self.panel_of(model)
        if shown is not None:
            shown.close()
        panel = Panel(self, model, form)
        self.panels[id(model)] = panel
        self.load_context(model)
        return panel

    def refresh(self, model):
        panel = self.panel_of(model)
        if panel is not None:
            panel.render()
            return
        volet = deck.volet_of(model)       # document non lié : le parcours du volet
        if volet is not None:
            volet.rebuild()

    def document_closed(self, model):
        panel = self.panel_of(model)
        if panel is not None:
            panel.close()

    def offer_sign_in(self, model):
        """Ctrl+S d'un acte lié sans session : la connexion est proposée."""
        self.reconnect(model)

    def reconnect(self, model=None):
        """« Se reconnecter » : renouvelle la session en fond, ou ouvre la
        connexion quand il n'y a plus rien à renouveler, puis rafraîchit le
        volet (l'envoi en attente repart de la file)."""
        def finish(ok):
            if model is not None:
                self.refresh(model)
                if ok:
                    self.load_context(model)

        def renewed(ok, _error):
            self._renewing = False
            # Jeton refusé par le SSO : il a été effacé, reste le navigateur.
            # Jeton gardé : le SSO n'a pas répondu, ou pas par un refus. Le
            # navigateur reste possible, sur accord, pour ne laisser personne
            # sans issue si le renouvellement échoue à chaque fois.
            if not ok and (self.session.sign_in_state() == SESSION_SIGNED_OUT
                           or ask(self.session, TITLE, RENEWAL_FAILED)):
                ok = self.session.sign_in()
            finish(bool(ok))

        if self.session.sign_in_state() == SESSION_SIGNED_OUT:
            finish(self.session.sign_in())
        elif not self._renewing:
            # Un seul renouvellement à la fois, quel que soit le nombre de clics.
            self._renewing = True
            background(self.session, self.session.renew, renewed)

    def show_session(self, model=None):
        """Menu « Session MirAI » : l'état, et la reconnexion si elle manque."""
        text, _tone, offer = self.session.session_line(model)
        if not offer:
            message(self.session, TITLE, text + ".")
            return True
        if ask(self.session, TITLE, text + "\n\nSe reconnecter maintenant ? La connexion "
               "s'ouvre dans votre navigateur."):
            self.reconnect(model)
            return True
        return False

    def confirm_unknown_link(self, _model, link):
        return ask(self.session, TITLE,
                   f"Ce document est lié au dossier n° {link.dossier}, mais ce lien n'a pas "
                   "été créé sur ce poste.\n\nEnregistrer ce document dans ce dossier "
                   "d'Éloignement ?")

    def show_conflict(self, model):
        link = link_mod.read_link(model)
        if link is None:
            return
        state = self.session.attach(model)
        choice = ConflictDialog(self.session, link.dossier).run()
        if choice == "mine":
            key = state.key
            background(self.session,
                       lambda: self.session.keep_mine(key, link.dossier, link.document),
                       lambda _r, _err: self.refresh(model))
        elif choice == "theirs":
            self.open_dossier_version(model, link)
        self.refresh(model)

    # chargements -----------------------------------------------------------------
    def load_context(self, model):
        """En-tête du dossier et nom du modèle, pour le volet."""
        link = link_mod.read_link(model)
        if link is None:
            return

        def work():
            client = self.session.client_for(link.prefecture)
            header = client.dossier(link.dossier)
            modele_nom = ""
            if link.document:
                for acte in client.actes(link.dossier):
                    if str(acte.get("acte_id") or acte.get("id")) == link.document:
                        modele_nom = str((acte.get("modele") or {}).get("nom") or "")
            return header, modele_nom

        def done(result, error):
            if error is not None or not result:
                return
            state = self.session.attach(model)
            state.header = result[0] if isinstance(result[0], dict) else {}
            state.modele_nom = state.modele_nom or result[1]
            self.refresh(model)

        if self.session.enabled():
            background(self.session, work, done)

    def open_dossier_version(self, _model, link):
        def work():
            return self.session.download_act(link.dossier, link.document,
                                             "", suffix="(version du dossier)",
                                             prefecture=link.prefecture)

        def done(result, error):
            if error is not None:
                reason = getattr(error, "message", error)
                message(self.session, TITLE, f"Ouverture impossible : {reason}")
                return
            path, version = result
            self.session.open_linked(path, link_mod.Link(link.dossier, link.modele,
                                                          link.document, version,
                                                          link.prefecture))

        background(self.session, work, done)

    # parcours -------------------------------------------------------------------
    def start(self, model):
        """Point d'entrée de la commande « Éloignement »."""
        if not self.session.enabled():
            message(self.session, TITLE, DISABLED)
            return
        is_writer = model is not None and hasattr(model, "Text")
        if is_writer and link_mod.read_link(model) is not None:
            self.session.attach(model)
            self.show_panel(model)
            return
        self.new_act(model)

    def new_act(self, model):
        """Dossier, modèle, options, génération : dans le volet latéral quand
        la fenêtre l'a, sinon par les boîtes de dialogue."""
        is_writer = model is not None and hasattr(model, "Text")
        if is_writer and deck.show_deck(model):
            return
        can_fill = is_writer and bool(fill.find_placeholders(model))
        choice = ModeleDialog(self.session, model if is_writer else None, can_fill).run()
        if not choice:
            return
        kind, modele = choice
        if kind == "remplir":
            self.fill_flow_for(model)
            return
        dossier = DossierDialog(self.session, model, f"Acte : {modele_line(modele)}").run()
        if not dossier:
            return
        wanted = options_mod.required(modele)
        chosen = OptionsDialog(self.session, modele, wanted).run() if wanted else {}
        if chosen is None:
            return
        self.generate(model, modele, dossier, chosen)

    def generate(self, model, modele, dossier, chosen=None):
        progress = Progress(self.session, "Génération de l'acte dans Éloignement…")
        args = {"dossier": str(dossier.get("id")), "modele": str(modele.get("id")),
                "modele_nom": str(modele.get("nom") or ""), "_header": dossier}
        if chosen:
            args["options"] = chosen

        def done(result):
            progress.close()
            if not result.ok:
                if offer_reconnect(self.session, result.error):
                    self.generate(model, modele, dossier, chosen)
                    return
                message(self.session, TITLE, "Génération impossible : " + result.error
                        + "\n\nSi le dossier ne permet pas cette mesure, complétez-le dans "
                          "Éloignement, puis recommencez.")

        call_tool(self.session, model, "eloignement_generer_acte", args, done)

    def fill_flow_for(self, model):
        if model is None or not hasattr(model, "Text"):
            message(self.session, TITLE,
                    "Ouvrez le document Writer à remplir, puis recommencez.")
            return
        dossier = DossierDialog(self.session, model,
                                "Remplir ce document avec les valeurs d'un dossier",
                                pick_prefecture=True).run()
        if dossier:
            self.fill_from(model, dossier)

    def fill_from(self, model, dossier):
        """Remplit les balises du document avec les valeurs du dossier choisi."""
        progress = Progress(self.session, "Lecture des valeurs du dossier…")

        def done(result):
            progress.close()
            if not result.ok:
                message(self.session, TITLE, "Remplissage impossible : " + result.error)
                offer_reconnect(self.session, result.error)
                return
            self.show_panel(model)
            self.refresh(model)

        call_tool(self.session, model, "eloignement_remplir_depuis_dossier",
                  {"dossier": str(dossier.get("id")), "_header": dossier}, done)


class Progress:
    """Petite fenêtre non modale pendant une attente réseau."""

    def __init__(self, session, text):
        self.form = Form(session, TITLE, 380, 70)
        self.form.label("text", text, 16, 22, 348, 24)
        try:
            frame = session.shell.uno_ctx.getServiceManager().createInstanceWithContext(
                "com.sun.star.frame.Desktop", session.shell.uno_ctx).getCurrentFrame()
            parent = frame.getContainerWindow() if frame else None
            self.form.dialog.createPeer(session.shell.toolkit(), parent)
            self.form.dialog.setVisible(True)
        except Exception:
            pass

    def close(self):
        try:
            self.form.dialog.setVisible(False)
            self.form.dialog.dispose()
        except Exception:
            pass


def _center_on(dialog, parent):
    try:
        outer, own = parent.getPosSize(), dialog.getPosSize()
        dialog.setPosSize(outer.X + max(0, (outer.Width - own.Width) // 2),
                          outer.Y + max(0, (outer.Height - own.Height) // 3),
                          own.Width, own.Height, dsfr.POSSIZE)
    except Exception:
        pass


def _parent_window(session):
    try:
        frame = session.shell.uno_ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", session.shell.uno_ctx).getCurrentFrame()
        return frame.getContainerWindow() if frame else None
    except Exception:
        return None


def _message_box(session, kind, buttons, title, text):
    toolkit = session.shell.toolkit()
    box = toolkit.createMessageBox(_parent_window(session), kind, buttons, title, text)
    try:
        return box.execute()
    finally:
        try:
            box.dispose()
        except Exception:
            pass


def message(session, title, text):
    try:
        _message_box(session, INFOBOX, 1, title, text)   # BUTTONS_OK
    except Exception as exc:
        session.log(f"[eloignement] message non affiché : {exc}")


def ask(session, title, text):
    """Question oui/non ; non si la boîte ne peut pas s'afficher."""
    try:
        return _message_box(session, QUERYBOX, 3, title, text) == 2   # YES_NO → YES
    except Exception as exc:
        session.log(f"[eloignement] question non affichée : {exc}")
        return False


def offer_reconnect(session, error):
    """Une erreur dit la session perdue : la connexion est proposée (la
    coquille demande d'abord l'accord de l'agent). Vrai si reconnecté.

    Rien n'est proposé tant qu'il reste un jeton : valide, le relais le
    refuse pour une autre raison et réessayer tournerait en boucle ; à
    renouveler, le fil de travail vient d'échouer à le faire, et recommencer
    ici figerait LibreOffice le temps du réseau."""
    if not session_lost(error) or session.sign_in_state() != SESSION_SIGNED_OUT:
        return False
    return session.sign_in()


def ensure_signed_in(session):
    """Avant un parcours qui lit Éloignement : sans session, la connexion
    est proposée tout de suite plutôt qu'un « catalogue indisponible ».
    Vrai si le parcours peut continuer."""
    if session.sign_in_state() != SESSION_SIGNED_OUT:
        return True
    return session.sign_in()


TOOLBAR = "private:resource/toolbar/custom_mirai_eloignement"
TOOLBAR_COMMAND = "service:fr.gouv.interieur.mirai.do?Eloignement&src=toolbar"
# ItemStyle.ICON : icône seule (oxt/Addons.xcu, nœud Images), le libellé passe
# en infobulle. Sur macOS, le survol peint le bouton en noir : une icône d'un
# bleu clair, comme celles de Colibre, y reste lisible ; un libellé ou un bleu
# foncé disparaissent.
_TOOLBAR_STYLE = 128


def _prop(name, value):
    prop = PropertyValue()
    prop.Name, prop.Value = name, value
    return prop


def _toolbar_settings(manager):
    settings = manager.createSettings()
    settings.UIName = "MIrAI — Éloignement"
    button = (_prop("CommandURL", TOOLBAR_COMMAND), _prop("Label", TITLE),
              _prop("Tooltip", TITLE), _prop("Type", 0), _prop("Style", _TOOLBAR_STYLE))
    # Un tuple Python n'est pas reconnu comme séquence de PropertyValue.
    uno.invoke(settings, "insertByIndex",
               (0, uno.Any("[]com.sun.star.beans.PropertyValue", button)))
    return settings


def _stored_style(manager):
    try:
        item = manager.getSettings(TOOLBAR, False).getByIndex(0)
        return next((p.Value for p in item if p.Name == "Style"), None)
    except Exception:
        return None


def sync_toolbar(shell, enabled, frame=None):
    """Barre d'outils « Éloignement » de Writer, créée à l'exécution.

    Un bouton déclaré dans Addons.xcu serait visible de tous, interrupteur
    éteint compris : la barre n'existe donc que quand Éloignement est actif,
    et elle est retirée quand il ne l'est plus."""
    if PropertyValue is None:
        return False
    ctx = shell.uno_ctx
    supplier = ctx.getServiceManager().createInstanceWithContext(
        "com.sun.star.ui.ModuleUIConfigurationManagerSupplier", ctx)
    manager = supplier.getUIConfigurationManager("com.sun.star.text.TextDocument")
    present = bool(manager.hasSettings(TOOLBAR))
    if enabled and not present:
        manager.insertSettings(TOOLBAR, _toolbar_settings(manager))
        manager.store()
        shell.set_config("eloignement_toolbar", True)
    elif enabled and _stored_style(manager) != _TOOLBAR_STYLE:
        # Barre enregistrée dans le profil par une version qui la dessinait autrement.
        manager.replaceSettings(TOOLBAR, _toolbar_settings(manager))
        manager.store()
    elif not enabled and present:
        manager.removeSettings(TOOLBAR)
        manager.store()
        shell.set_config("eloignement_toolbar", False)
    if enabled and frame is not None:
        try:
            layout = frame.LayoutManager
            if layout.getElement(TOOLBAR) is None:
                layout.createElement(TOOLBAR)
            layout.showElement(TOOLBAR)
        except Exception:
            pass
    return enabled != present


MENUBAR = "private:resource/menubar/menubar"
MENU_NEW = "EloignementNew"
MENU_FILL = "EloignementFill"
MENU_SESSION = "EloignementSession"
MENU_COMMAND = "service:fr.gouv.interieur.mirai.do?EloignementMenu&src=menu"
# Un menu de la barre ne porte pas d'image (macOS les ignore) : l'emoji du
# titre fait l'icône, comme « 🤖 MIrAI », et reprend la chip de la palette.
MENU_TITLE = "🏛️ Éloignement"
MENU_ITEMS = ((MENU_NEW, "Nouvel acte…"), (MENU_FILL, "Remplir depuis un dossier"),
              (None, ""), (MENU_SESSION, "Session MirAI / Se reconnecter…"))
# Les menus des extensions (« 🤖 MIrAI ») se placent devant « Fenêtre » : y
# poser « Éloignement » le met à côté.
_MENU_BEFORE = ".uno:WindowList"
_SEPARATOR = 1   # ItemType.SEPARATOR_LINE


def menu_command(action):
    return f"service:fr.gouv.interieur.mirai.do?{action}&src=menu"


def _item_value(item, name):
    return next((p.Value for p in item if p.Name == name), None)


def menu_index(settings, command):
    """Position de l'entrée de commande `command` dans un conteneur de menu, ou -1."""
    for index in range(settings.getCount()):
        if _item_value(settings.getByIndex(index), "CommandURL") == command:
            return index
    return -1


def _insert_item(container, index, props):
    # Un tuple Python n'est pas reconnu comme séquence de PropertyValue.
    uno.invoke(container, "insertByIndex",
               (index, uno.Any("[]com.sun.star.beans.PropertyValue", props)))


def _menu_popup(settings, ctx):
    popup = settings.createInstanceWithContext(ctx)
    for index, (action, label) in enumerate(MENU_ITEMS):
        if action is None:
            props = (_prop("Type", _SEPARATOR),)
        else:
            props = (_prop("CommandURL", menu_command(action)), _prop("Label", label),
                     _prop("Type", 0))
        _insert_item(popup, index, props)
    return popup


def sync_menu(shell, enabled, frame):
    """Menu « Éloignement » de la fenêtre, à côté de « 🤖 MIrAI ».

    Comme la barre d'outils, il n'existe que quand Éloignement est actif : un
    menu d'Addons.xcu serait visible de tous. Il est posé sur le menu de CETTE
    fenêtre sans être enregistré (« Persistent » faux) : le profil de
    l'utilisateur garde son menu d'origine, et les mises à jour de LibreOffice
    restent visibles. Rend vrai si le menu a changé."""
    if PropertyValue is None or frame is None:
        return False
    element = frame.LayoutManager.getElement(MENUBAR)
    if element is None:
        return False
    settings = element.getSettings(True)
    index = menu_index(settings, MENU_COMMAND)
    if enabled == (index >= 0):
        return False
    if enabled:
        before = menu_index(settings, _MENU_BEFORE)
        _insert_item(settings, before if before >= 0 else settings.getCount(),
                     (_prop("CommandURL", MENU_COMMAND), _prop("Label", MENU_TITLE),
                      _prop("Type", 0),
                      _prop("ItemDescriptorContainer", _menu_popup(settings, shell.uno_ctx))))
    else:
        settings.removeByIndex(index)
    element.setPropertyValue("Persistent", False)
    element.setSettings(settings)
    _menu_shown[0] = _menu_shown[0] or enabled
    return True


_menu_shown = [False]   # un menu a été posé dans ce processus
_watching = [None]
_OPENED = ("OnNew", "OnLoad")


def _is_writer(model):
    try:
        return model is not None and hasattr(model, "Text")
    except Exception:
        return False


class _DocumentWatch(*_bases(_XDocumentEventListener)):
    """Tous les documents du processus, par le diffuseur global : les jobs
    onLoad et onNew de Jobs.xcu ne sont pas appelés de façon fiable.

    Un document ouvert ou créé passe par `opened` ; une fenêtre qui prend le
    focus met son menu « Éloignement » à jour, pour qu'il suive
    l'interrupteur même quand le DM a répondu après l'ouverture."""

    def __init__(self, shell, opened):
        self.shell = shell
        self.opened = opened

    def documentEventOccured(self, event):
        try:
            name, model = event.EventName, event.Source
            if name in _OPENED:
                self.opened(model)
            elif name == "OnFocus" and _is_writer(model):
                self.focused(model)
        except Exception as exc:
            self.shell.log(f"[eloignement] événement {getattr(event, 'EventName', '?')} : {exc}")

    def focused(self, model):
        state = self.shell.feature_state(FEATURE)
        _sync_deck(self.shell, state)
        if state is True or (state is False and _menu_shown[0]):
            sync_menu(self.shell, state, _frame_of(model))

    def disposing(self, _event):
        pass


def watch_documents(shell, opened):
    """Écoute les documents du processus, une fois. Thread principal."""
    if _watching[0] is not None:
        return False
    broadcaster = shell.uno_ctx.getValueByName(
        "/singletons/com.sun.star.frame.theGlobalEventBroadcaster")
    watch = _DocumentWatch(shell, opened)
    broadcaster.addDocumentEventListener(watch)
    _watching[0] = watch
    deck.rebuild_all()      # onglets que LibreOffice a créés avant cette écoute
    state = shell.feature_state(FEATURE)
    _sync_deck(shell, state)
    if state is None:
        _catch_up_when_known(shell, opened)
    return True


def known_switch():
    """L'interrupteur tel que le processus le connaît déjà : True, False, ou
    None tant que le DM n'a rien dit. Sans réseau ni attente.

    La réponse vient du shell qui suit les documents depuis le démarrage :
    c'est lui qui décide d'afficher le menu, une commande du menu doit donc
    lire la même chose."""
    watch = _watching[0]
    if watch is None:
        return None
    try:
        return watch.shell.feature_state(FEATURE)
    except Exception:
        return None


FEATURE_WAIT_S = 120


def _catch_up_when_known(shell, opened, wait_s=FEATURE_WAIT_S, step=1.0):
    """Au démarrage, le DM n'a pas encore dit si Éloignement est actif : le
    document déjà ouvert est repris quand il l'a dit (fil de travail pour
    attendre, thread principal pour le document)."""
    def wait():
        deadline = time.time() + wait_s
        while shell.feature_state(FEATURE) is None and time.time() < deadline:
            time.sleep(step)
        return shell.feature_state(FEATURE)

    def done(state, error):
        if error is not None or state is None:
            return
        _sync_deck(shell, state)
        ctx = shell.uno_ctx
        desktop = ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", ctx)
        model = desktop.getCurrentComponent()
        if _is_writer(model):
            opened(model)

    background(get_session(shell), wait, done)


def open_eloignement(shell, model, action="Eloignement"):
    """Commandes « Éloignement » (barre d'outils, menu) : volet du document
    lié ou nouvel acte, remplissage, état de la session."""
    session = get_session(shell)
    if session.ui is None:
        session.ui = EloignementUI(session)
    ui = session.ui
    if action == MENU_SESSION:
        linked = model is not None and link_mod.read_link(model) is not None
        ui.show_session(model if linked else None)
    elif not session.enabled():
        message(session, TITLE, DISABLED)
    elif action in (MENU_NEW, MENU_FILL):
        if ensure_signed_in(session):
            (ui.new_act if action == MENU_NEW else ui.fill_flow_for)(model)
    elif action == "Eloignement":
        linked = model is not None and link_mod.read_link(model) is not None
        if ensure_signed_in(session) or linked:
            ui.start(model)
    else:
        shell.log(f"[eloignement] commande ignorée : {action}")
    _sync_bars(shell, session.enabled(), model)


def _sync_deck(shell, state):
    """L'onglet du volet latéral suit l'interrupteur, dès qu'il est connu."""
    if state is None:
        return
    try:
        deck.sync_deck(shell, state)
    except Exception as exc:
        shell.log(f"[eloignement] onglet du volet latéral : {exc}")


def process_shell():
    """Le shell qui vit depuis le démarrage (écoute des documents, sinon
    session), pour un écran que LibreOffice crée sans passer par une action."""
    if _watching[0] is not None:
        return _watching[0].shell
    from ..core.eloignement import session as session_mod
    session = session_mod.current()
    return session.shell if session is not None else None


def _sync_bars(shell, enabled, model):
    """Barre d'outils de Writer ; menu de la fenêtre si c'est un document Writer."""
    _sync_deck(shell, enabled)
    frame = _frame_of(model)
    syncs = (sync_toolbar, sync_menu) if _is_writer(model) else (sync_toolbar,)
    for sync in syncs:
        try:
            sync(shell, enabled, frame)
        except Exception as exc:
            shell.log(f"[eloignement] {sync.__name__} : {exc}")


def _frame_of(model):
    try:
        return model.getCurrentController().getFrame()
    except Exception:
        return None


def on_document_loaded(shell, model):
    """Ouverture d'un document : s'il est lié (et la fonction active), on le suit."""
    if model is None or not hasattr(model, "getDocumentProperties"):
        return False
    if link_mod.read_link(model) is None:
        return False
    session = get_session(shell)
    if not session.enabled():
        return False
    if session.ui is None:
        session.ui = EloignementUI(session)
    return session.on_loaded(model)


def document_event(shell, model, enabled):
    """Tout document ouvert : la barre d'outils suit l'interrupteur, et un
    document lié est suivi."""
    _sync_bars(shell, enabled, model)
    return on_document_loaded(shell, model) if enabled else False


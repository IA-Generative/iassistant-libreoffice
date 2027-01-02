"""Onglet « Éloignement » du volet latéral de Writer.

LibreOffice crée un `SidebarPanel` par fenêtre de document, par la fabrique
déclarée dans oxt/Factories.xcu. Le panneau héberge un `Volet`, qui montre
selon le document :

- un document lié à un dossier : son état, ses balises, ses actions (le
  `Panel` de ui/eloignement.py, posé ici au lieu d'une fenêtre flottante) ;
- tout autre document : le parcours d'un nouvel acte, dans l'ordre du métier.
  Le dossier d'abord, puis le modèle, proposé d'après la mesure envisagée du
  dossier, puis la création.

Les contrôles sont ceux des boîtes de dialogue (`Form`), posés dans un
conteneur AWT enfant de la fenêtre que le volet latéral fournit.
"""

import unicodedata

import uno

from ..core.eloignement import fill
from ..core.eloignement import link as link_mod
from ..core.eloignement import options as options_mod
from ..core.eloignement import recents as recents_mod
from ..core.eloignement.session import get_session
from . import dsfr
from . import eloignement as ui
from . import eloignement_deck as deck
from . import eloignement_lot as lot

try:
    from com.sun.star.awt import XTextListener as _XTextListener
    from com.sun.star.awt import XWindowListener as _XWindowListener
    from com.sun.star.lang import XComponent as _XComponent
    from com.sun.star.lang import XServiceInfo as _XServiceInfo
    from com.sun.star.ui import XSidebarPanel as _XSidebarPanel
    from com.sun.star.ui import XToolPanel as _XToolPanel
    from com.sun.star.ui import XUIElement as _XUIElement
    from com.sun.star.ui import XUIElementFactory as _XUIElementFactory
except ImportError:  # hors LibreOffice (tests)
    _XTextListener = _XWindowListener = _XComponent = _XServiceInfo = _XSidebarPanel = None
    _XToolPanel = _XUIElement = _XUIElementFactory = None

try:
    from com.sun.star.ui.UIElementType import TOOLPANEL
except Exception:
    TOOLPANEL = 7

FACTORY = "fr.gouv.interieur.mirai.EloignementPanelFactory"
WIDTH = 330             # largeur de dessin, et largeur minimale demandée au volet
MARGIN = 16


# -- mesure envisagée du dossier → modèles proposés (pur) ------------------------------------

# Éloignement nomme les mesures qu'un modèle crée par un code (`natures`) ; la
# mesure envisagée d'un dossier est un texte libre. Ces libellés font le lien.
NATURES = {
    "OQTF": ("oqtf", "obligation de quitter"),
    "PLACEMENT_CRA": ("placement cra", "placement en cra", "cra", "retention"),
    "PROSECUTOR_INFORMATION": ("information procureur", "procureur"),
    "AAR": ("aar", "assignation a residence", "assignation"),
    "ADVERSARIAL_PROCEDURE": ("procedure contradictoire", "contradictoire"),
    "RETURN_BAN": ("irtf", "interdiction de retour"),
}


def _plain(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(text.lower().replace("_", " ").replace("-", " ").split())


def natures_of(mesure):
    """Codes de mesure que désigne le texte d'une mesure envisagée."""
    text = _plain(mesure)
    if not text:
        return set()
    words = f" {text} "
    return {code for code, names in NATURES.items()
            if _plain(code) == text or any(f" {name} " in words for name in names)}


# Les mesures que l'agent peut choisir pour un dossier, dites comme il les dit.
MESURES = ("OQTF", "Placement en CRA", "Assignation à résidence",
           "Interdiction de retour (IRTF)", "Procédure contradictoire",
           "Information du procureur")


def measures(current):
    """Ce que la liste « Mesure envisagée » offre, et la ligne choisie : les
    mesures usuelles, précédées de celle du dossier quand elle est écrite
    autrement (un texte libre, qu'on ne réécrit pas à la place de l'agent)."""
    current = str(current or "").strip()
    if not current:
        return list(MESURES), ()
    for index, mesure in enumerate(MESURES):
        if _plain(mesure) == _plain(current):
            return list(MESURES), (index,)
    return [current] + list(MESURES), (0,)


def proposed(modeles, mesure):
    """Les modèles qui créent la mesure envisagée ; vide si rien ne le dit."""
    wanted = natures_of(mesure)
    return [m for m in modeles if wanted & set(m.get("natures") or ())] if wanted else []


def filtered(modeles, text):
    """Les modèles dont le chemin ou le nom contient tous les mots saisis."""
    words = _plain(text).split()
    return [m for m in modeles if all(w in _plain(ui.modele_line(m)) for w in words)]


# Le statut d'un dossier, en un signe : une liste AWT n'affiche que du texte.
STATUS_SIGNS = {"brouillon": "□", "en_construction": "◐", "en_instruction": "●",
                "signe": "✓", "archive": "▣"}
HANDLED_SIGN = "★"
# L'étoile est dite en toutes lettres : la police des libellés ne la dessine pas.
LEGEND = "□ brouillon   ◐ en construction   ● en instruction   ✓ signé   étoile : traité par vous"


def dossier_line(dossier):
    """Une ligne de la liste, courte pour la largeur du volet : le signe du
    statut, « ★ » si l'agent a traité le dossier, puis « NOM Prénom ·
    JJ/MM/AAAA · mesure · n° X ». L'en-tête sous la liste dit le reste."""
    born = ui.fr_date((dossier.get("identite") or {}).get("date_naissance"))
    parts = [ui.person_label(dossier), born, ui.mesure_label(dossier),
             f"n° {dossier.get('id')}"]
    signs = [STATUS_SIGNS.get(str(dossier.get("statut_detaille") or ""), ""),
             HANDLED_SIGN if dossier.get(recents_mod.MARK) else ""]
    return " ".join([s for s in signs if s] + [" · ".join(p for p in parts if p)])


# -- contrôles dans la fenêtre du volet -------------------------------------------------------

def make_container(uno_ctx, parent):
    """Un conteneur AWT visible, enfant de la fenêtre `parent`."""
    smgr = uno_ctx.getServiceManager()
    container = smgr.createInstanceWithContext("com.sun.star.awt.UnoControlContainer", uno_ctx)
    model = smgr.createInstanceWithContext("com.sun.star.awt.UnoControlContainerModel", uno_ctx)
    try:
        model.BackgroundColor = dsfr.TOKENS["bg"]   # les textes DSFR sont sombres
    except Exception:
        pass
    container.setModel(model)
    container.createPeer(parent.getToolkit(), parent)
    container.setVisible(True)
    return container


class Host:
    """Un conteneur AWT enfant de la fenêtre du volet, vu par `dsfr` comme le
    couple (dialogue, modèle) d'une boîte : même façon d'y poser un contrôle.

    Une boîte reçoit tous ses contrôles avant d'être affichée ; ce conteneur
    l'est déjà. Un contrôle n'y entre donc qu'une fois ses propriétés posées
    (à l'arrivée du suivant, ou par `flush`) : liste déroulante et texte sur
    plusieurs lignes se décident à la création de la fenêtre du contrôle."""

    def __init__(self, uno_ctx, parent):
        self.ctx = uno_ctx
        self.smgr = uno_ctx.getServiceManager()
        self.container = make_container(uno_ctx, parent)
        self._service = ""
        self._pending = None

    def _make(self, service):
        return self.smgr.createInstanceWithContext(service, self.ctx)

    def createInstance(self, service):
        self._service = service
        return self._make(service)

    def insertByName(self, name, model):
        self.flush()
        control = self._make(self._service[:-len("Model")])
        control.setModel(model)
        self._pending = (name, control)

    def getControl(self, name):
        if self._pending is not None and self._pending[0] == name:
            return self._pending[1]
        return self.container.getControl(name)

    def flush(self):
        """Fait entrer dans le conteneur le dernier contrôle créé."""
        if self._pending is not None:
            name, control = self._pending
            self._pending = None
            self.container.addControl(name, control)


class PanelForm(ui.Form):
    """Les contrôles d'une boîte (`Form`), posés dans la fenêtre du volet."""

    def __init__(self, session, parent):
        self.session = session
        self.dialog = self.model = Host(session.shell.uno_ctx, parent)
        self.font = dsfr.probe_font(session.shell.toolkit())
        self.models = {}
        self.handlers = []
        self.result = None
        self.boxes = {}
        self._placed = {}
        self._grown = 0
        self._hidden = set()

    @property
    def window(self):
        return self.dialog.container

    def on_typing(self, name, on_change):
        handler = _Typing(on_change)
        self.control(name).addTextListener(handler)
        self.handlers.append(handler)

    def flush(self):
        self.dialog.flush()

    def row_height(self, name):
        """Hauteur à l'écran d'une ligne de cette liste : celle de sa première
        ligne, lue par l'accessibilité, seule à la connaître. None si la liste
        est vide ou si la mesure n'a pas de sens."""
        try:
            node = self.control(name).getAccessibleContext()
            for _ in range(4):                  # la liste, son cadre, puis la ligne
                if not node.getAccessibleChildCount():
                    break
                node = node.getAccessibleChild(0).getAccessibleContext()
            height = node.getSize().Height
        except Exception:
            return None
        return int(height) if 10 <= height <= 40 else None

    def place(self, name, x, y, w, h):
        try:
            self.control(name).setPosSize(x, y, w, h, dsfr.POSSIZE)
        except Exception:
            pass

    def dispose(self):
        try:
            self.window.dispose()
        except Exception:
            pass


class _Resized(*ui._bases(_XWindowListener)):
    def __init__(self, on_resize):
        self._on_resize = on_resize

    def windowResized(self, _event):
        self._on_resize()

    def windowMoved(self, _event):
        pass

    def windowShown(self, _event):
        pass

    def windowHidden(self, _event):
        pass

    def disposing(self, _event):
        pass


class _Typing(*ui._bases(_XTextListener)):
    def __init__(self, on_change):
        self._on_change = on_change

    def textChanged(self, _event):
        try:
            self._on_change()
        except Exception:
            pass

    def disposing(self, _event):
        pass


# -- nouvel acte : dossier, modèle, création ---------------------------------------------------

NO_DOSSIER = "Cherchez un dossier, puis choisissez-le dans la liste."
RECENTS = "Dossiers récents : choisissez-en un, ou cherchez-en un autre."
PICK_DOSSIER = "Choisissez d'abord le dossier."
PICK_MODELE = "Cochez au moins un modèle d'acte."
CHECKED, UNCHECKED = "☑", "☐"
CREATE_ONE = "③ Créer l'acte"
ALL_MODELES = "Voir tous les modèles"
ONLY_PROPOSED = "Voir les modèles proposés"


BASE_HEIGHT = 772       # hauteur du parcours quand ses listes ont leur taille de base
LIST_MIN = 56           # hauteur en dessous de laquelle une liste ne se lit plus
ROW = 19                # hauteur d'une ligne de liste tant qu'elle n'a pas été mesurée
STEP_LINES = 3          # lignes qu'un clic sur « Agrandir » ou « Réduire » ajoute ou retire
D_BASE, M_BASE = 92, 124    # hauteur de base des listes : dossiers, modèles
FILL_ROOM, SESSION_ROOM = 40, 76    # place des boutons du bas quand ils sont montrés


def _wanted(lines, base, row):
    """Ce qu'une liste de `lines` lignes gagnerait à dépasser sa taille de
    base : rien si tout s'y lit déjà. Sans compte de lignes, sans limite."""
    if lines is None:
        return 10 ** 6
    return max(0, lines * row + 26 - base)      # 26 : bordure et ascenseur horizontal


def room(height, tail=(True, True)):
    """Hauteur que les listes peuvent se partager : ce que l'onglet offre
    au-delà du minimum, plus la place des boutons du bas quand ils sont
    cachés (`tail` : « Remplir » montré, session à reconnecter)."""
    spare = (0 if tail[0] else FILL_ROOM) + (0 if tail[1] else SESSION_ROOM)
    return max(0, height - BASE_HEIGHT) + spare


def shares(more, grow=None, lines=None, row=ROW):
    """Ce que chaque liste (dossiers, modèles) gagne sur sa taille de base,
    quand `more` est à partager.

    Le partage se fait par moitié, mais une liste ne grandit pas au-delà de
    ses lignes : ce qu'elle laisse va à l'autre. `grow` est le réglage fait à
    la main (« Agrandir », « Réduire ») : il fixe la part des dossiers, qui
    peut alors prendre sur la liste des modèles sans la rendre illisible."""
    want_d, want_m = (_wanted(n, base, row)
                      for n, base in zip(lines or (None, None), (D_BASE, M_BASE), strict=True))
    if grow is not None:
        d = max(LIST_MIN - D_BASE, min(int(grow), more + M_BASE - LIST_MIN))
        return d, min(more - d, want_m)
    d = min(want_d, more // 2)
    m = min(want_m, more - d)
    return min(want_d, more - m), m


def layout(width, height, grow=None, lines=None, tail=(True, True), row=ROW):
    """Place (x, y, largeur, hauteur) de chaque contrôle du parcours dans un
    onglet de cette taille : tout suit la largeur de l'onglet, et la hauteur
    disponible va aux deux listes, dans la limite de leurs lignes (`lines` :
    nombre de dossiers, de modèles ; `row` : hauteur d'une ligne)."""
    x, w = MARGIN, max(width, WIDTH) - 2 * MARGIN
    d, m = shares(room(height, tail), grow, lines, row)
    a = 116 + D_BASE + d                # sous la liste des dossiers
    b = a + 214 + M_BASE + m            # sous la liste des modèles
    c = b + 104 + (FILL_ROOM if tail[0] else 0)     # sous « Créer », et « Remplir » s'il est là
    return {
        "pref_label": (x, 13, 70, 20), "pref": (x + 72, 8, w - 72, 26),
        "d_title": (x, 44, w, 18), "d_hint": (x, 64, w, 16),
        "q": (x, 82, w - 90, 28), "go": (x + w - 84, 82, 84, 28),
        "dossiers": (x, 116, w, D_BASE + d),
        "grow": (x + w - 190, a + 2, 110, 18), "shrink": (x + w - 76, a + 2, 76, 18),
        "header": (x, a + 22, w, 84),
        "mesure_label": (x, a + 113, 112, 18), "mesure": (x + 114, a + 108, w - 114, 26),
        "m_title": (x, a + 142, w, 18), "m_hint": (x, a + 162, w, 16),
        "filter_label": (x, a + 187, 50, 18), "filter": (x + 52, a + 182, w - 52, 26),
        "modeles": (x, a + 214, w, M_BASE + m),
        "scope": (x, b + 4, w, 20), "status": (x, b + 28, w, 34),
        "create": (x, b + 68, w, 32), "fill": (x, b + 108, w, 28),
        "session": (x, c + 4, w, 36), "reconnect": (x, c + 44, w, 28),
    }


class _Picker(ui.PrefecturePicker):
    WIDTH = WIDTH - 2 * MARGIN      # toute la largeur du volet : le nom se lit en entier


class NewAct:
    """Le parcours d'un nouvel acte dans le volet : ① dossier ② modèle ③ création.

    `form` offre les contrôles (`Form`), `ui_` les parcours déjà écrits
    (génération, remplissage), `tool(nom, arguments, suite)` un tool Éloignement
    joué en fond."""

    HEIGHT = BASE_HEIGHT

    def __init__(self, form, ui_, model, tool):
        self.form, self.ui, self.doc, self.tool = form, ui_, model, tool
        self.session = form.session
        self.dossiers, self.header = [], {}
        self.catalogue, self.shown, self.everything = [], [], False
        self.checked = []           # identifiants des modèles cochés, dans l'ordre des coches
        self.measures = []          # ce que la liste « Mesure envisagée » offre
        self.creating = False       # un lot d'actes est en cours : « Créer » attend sa fin
        self.size, self.grow = (WIDTH, self.HEIGHT), None    # `grow` : partage réglé à la main
        self.tail = (True, True)    # boutons du bas montrés : « Remplir », session à reconnecter
        self.row = None             # hauteur mesurée d'une ligne de liste
        self._awaited, self.closed = {}, False
        self._build()
        self.picker = _Picker(form, MARGIN, 8, self._prefecture)
        self.render()

    def _build(self):
        f, at = self.form, layout(WIDTH, self.HEIGHT)
        f.label("d_title", "① Dossier", *at["d_title"], bold=True, size=9)
        f.label("d_hint", "Nom et prénom, numéro étranger ou numéro de dossier.",
                *at["d_hint"], tone="text_mention", size=7)
        f.edit("q", *at["q"], on_enter=self.search)
        f.button("go", "Chercher", *at["go"], self.search)
        f.listbox("dossiers", *at["dossiers"], on_select=self.dossier_picked)
        f.link("grow", "+ Agrandir la liste", *at["grow"], lambda: self.step(STEP_LINES))
        f.link("shrink", "– Réduire", *at["shrink"], lambda: self.step(-STEP_LINES))
        f.label("header", NO_DOSSIER, *at["header"], multiline=True, tone="text_mention")
        f.label("mesure_label", "Mesure envisagée :", *at["mesure_label"])
        f.listbox("mesure", *at["mesure"], on_select=self.measure_picked, dropdown=True)
        f.label("m_title", "② Modèle d'acte", *at["m_title"], bold=True, size=9)
        f.label("m_hint", "", *at["m_hint"], tone="text_mention", size=7)
        f.label("filter_label", "Filtrer :", *at["filter_label"])
        f.edit("filter", *at["filter"])
        f.on_typing("filter", self.show_modeles)
        f.listbox("modeles", *at["modeles"], on_select=self.modele_clicked)
        f.link("scope", ALL_MODELES, *at["scope"], self.toggle_scope)
        f.label("status", "", *at["status"], multiline=True, tone="text_mention")
        f.button("create", CREATE_ONE, *at["create"], self.create, primary=True)
        f.button("fill", "Remplir ce document depuis le dossier", *at["fill"],
                 self.fill_document)
        f.label("session", "", *at["session"], multiline=True)
        f.button("reconnect", "Se reconnecter", *at["reconnect"], self.reconnect)
        f.show("scope", False)
        self._show_measure()

    def _layout(self, grow):
        lines = (len(self.dossiers), len(self.shown))
        return layout(*self.size, grow, lines, self.tail, self._row())

    def _row(self):
        """Hauteur d'une ligne de liste : elle dépend du système et de la
        police, on la mesure sur la première liste qui a des lignes."""
        if self.row is None:
            for name in ("modeles", "dossiers"):
                self.row = self.row or self.form.row_height(name)
        return self.row or ROW

    def resize(self, width, height):
        """L'onglet a changé de taille : chaque contrôle prend sa nouvelle place."""
        self.size = (width, height)
        for name, place in self._layout(self.grow).items():
            self.form.place(name, *place)

    def step(self, lines):
        """« Agrandir » ou « Réduire » : la liste des dossiers gagne ou rend
        quelques lignes, à partir de sa taille du moment. Elle ne grandit pas
        au-delà de ses dossiers : il n'y aurait que du vide à montrer."""
        row = self._row()
        now = self._layout(self.grow)["dossiers"][3] - D_BASE
        target = now + lines * row
        if lines > 0:
            target = min(target, _wanted(len(self.dossiers), D_BASE, row))
            if target <= now:
                return
        self.grow = shares(room(self.size[1], self.tail), target)[0]
        self.resize(*self.size)

    def _has_placeholders(self):
        try:
            return bool(fill.find_placeholders(self.doc))
        except Exception:
            return False

    def status(self, text, tone="text_mention"):
        self.form.set_label("status", text, tone)

    def render(self):
        """Ce qui dépend de la session et du document, relu à chaque retour."""
        text, tone, offer = self.session.session_line()
        self.form.set_label("session", text if offer else "", ui.TONES.get(tone, "text_body"))
        self.form.show("reconnect", offer)
        fill_offered = self._has_placeholders()
        self.form.show("fill", fill_offered)
        self.tail = (fill_offered, bool(offer))
        self.resize(*self.size)         # la place des boutons cachés revient aux listes

    def reconnect(self):
        self.ui.reconnect(self.doc)

    def close(self):
        """Le contenu quitte l'onglet : plus aucune réponse n'y est écrite."""
        self.closed = True

    def _ask(self, kind, name, args, then):
        """Appelle Éloignement en fond. La réponse n'est écoutée que si elle
        est encore attendue : une demande plus récente du même genre, un
        changement de préfecture ou la fermeture du contenu la périment."""
        ticket = self._awaited[kind] = object()

        def answered(result):
            if not self.closed and self._awaited.get(kind) is ticket:
                del self._awaited[kind]
                then(result)

        self.tool(name, args, answered)

    # préfecture -------------------------------------------------------------------
    def _prefecture(self, chosen):
        """Dossiers et modèles sont ceux de la préfecture : tout repart du choix."""
        self.dossiers, self.header, self.catalogue, self.checked = [], {}, [], []
        self._awaited.clear()
        self.form.set_items("dossiers", [])
        self.form.set_label("header", NO_DOSSIER, "text_mention")
        self._show_measure()
        self.show_modeles()
        if not chosen:
            self.status(ui.CHOOSE_PREFECTURE, "warning")
            return
        self.status("")
        self._ask("modeles", "eloignement_lister_modeles", {"q": ""}, self._catalogue)
        self.show_recents()

    def _catalogue_again(self):
        """Les modèles n'ont pas pu être lus (service injoignable à
        l'ouverture) : chaque recherche les redemande, sans rouvrir la fenêtre."""
        if not self.catalogue and "modeles" not in self._awaited:
            self._ask("modeles", "eloignement_lister_modeles", {"q": ""}, self._catalogue)

    def _failed(self, what, result):
        self.status(f"{what} : {result.error}", "error")
        self.render()

    def _catalogue(self, result):
        if not result.ok:
            self._failed("Modèles indisponibles", result)
            return
        self.catalogue = [m for m in result.data.get("modeles", []) if isinstance(m, dict)]
        self.show_modeles()

    # ① dossier ---------------------------------------------------------------------
    def search(self):
        if self.picker.missing():
            self.status(ui.CHOOSE_PREFECTURE, "warning")
            return
        q = self.form.text("q").strip()
        if not q:
            self.show_recents()
            return
        if len(q) < 2:
            self.status("Saisissez au moins deux caractères.", "warning")
            return
        self.status("Recherche du dossier…")
        self._awaited.pop("dossier", None)      # la liste change : sa lecture en cours aussi
        self._catalogue_again()
        self._ask("recherche", "eloignement_rechercher_dossier", {"q": q},
                  lambda result: self._found(result, q))

    def show_recents(self):
        """Sans texte cherché, la liste montre les dossiers récents : ceux que
        l'agent a traités d'abord. Une recherche lancée entre-temps prime."""
        self._awaited.pop("dossier", None)
        self._ask("recherche", "eloignement_dossiers_recents", {}, self._recents)
        self._catalogue_again()

    def _recents(self, result):
        """Proposés sans avoir été demandés : un échec ne s'affiche pas."""
        if result.ok:
            self._list(result.data.get("dossiers", []), RECENTS + "\n" + LEGEND)

    def _list(self, dossiers, invitation):
        self.dossiers = [d for d in dossiers if isinstance(d, dict)]
        self.header = {}
        self.form.set_items("dossiers", [dossier_line(d) for d in self.dossiers])
        self.form.set_label("header", invitation if self.dossiers else NO_DOSSIER, "text_mention")
        self._show_measure()
        self.show_modeles()             # qui refait aussi le partage de la hauteur

    def _found(self, result, q):
        if not result.ok:
            self._failed("Recherche impossible", result)
            return
        self._list(result.data.get("dossiers", []), NO_DOSSIER + "\n" + LEGEND)
        self.status(f"{len(self.dossiers)} dossier(s)." if self.dossiers
                    else f"Aucun dossier ne correspond à « {q} ».")

    def _current(self):
        picked = self.form.selected("dossiers")
        if picked and picked[0] < len(self.dossiers):
            return self.dossiers[picked[0]]
        return None

    def dossier_picked(self):
        dossier = self._current()
        if dossier is None or dossier.get("id") == self.header.get("id"):
            return                       # rien de choisi, ou le dossier déjà montré
        self._show_dossier(dict(dossier))
        wanted = dossier.get("id")
        self._ask("dossier", "eloignement_lire_dossier", {"dossier": str(wanted)},
                  lambda result: self._read(result, wanted))

    def _read(self, result, wanted):
        current = self._current()
        if not result.ok or current is None or current.get("id") != wanted:
            return
        full = dict(current)
        full.update(result.data.get("dossier") or {})
        self._show_dossier(full)

    def _show_dossier(self, dossier):
        if dossier.get("id") != self.header.get("id"):
            self.checked = []           # autre dossier : ses modèles sont à choisir
        self.header = dossier
        self.everything = False
        suggested = proposed(self.catalogue, ui.mesure_label(dossier))
        if not self.checked and len(suggested) == 1:
            self.checked = [str(suggested[0].get("id"))]    # seul à répondre à la mesure
        self.form.set_label("header", ui.header_text(dossier), "text_body")
        self._show_measure()
        reason = ui.blocked_reason(dossier)
        self.status(reason, "warning" if reason else "text_mention")
        self.show_modeles()

    # mesure envisagée ---------------------------------------------------------------
    def _show_measure(self):
        """La liste dit la mesure du dossier choisi ; sans dossier, elle n'a
        rien à dire et ne se montre pas."""
        current = ui.mesure_label(self.header)
        self.measures, selected = measures(current) if self.header else ([], ())
        self.form.set_items("mesure", self.measures, selected)
        for name in ("mesure_label", "mesure"):
            self.form.show(name, bool(self.header))

    def measure_picked(self):
        """Une autre mesure choisie dans la liste est écrite dans le dossier."""
        picked = self.form.selected("mesure")
        if not self.header or not picked or picked[0] >= len(self.measures):
            return
        if "mesure" in self._awaited:
            return                       # une écriture à la fois : deux se croiseraient
        wanted, dossier_id = self.measures[picked[0]], self.header.get("id")
        if _plain(wanted) == _plain(ui.mesure_label(self.header)):
            return                       # la mesure du dossier, ou l'écho de son affichage
        self.status("Enregistrement de la mesure dans le dossier…")
        self._awaited.pop("dossier", None)      # sa lecture en cours dirait l'ancienne mesure
        self._ask("mesure", "eloignement_changer_mesure",
                  {"dossier": str(dossier_id), "mesure": wanted},
                  lambda result: self._measure_saved(result, dossier_id, wanted))

    def _measure_saved(self, result, dossier_id, wanted):
        if not result.ok:
            self._show_measure()         # la liste revient à ce que dit le dossier
            self._failed("Mesure non enregistrée", result)
            return
        saved = result.data.get("dossier") or {}
        if any(d.get("id") == dossier_id for d in self.dossiers):
            self.dossiers = [{**d, **saved} if d.get("id") == dossier_id else d
                             for d in self.dossiers]
            self.form.set_items("dossiers", [dossier_line(d) for d in self.dossiers],
                                self.form.selected("dossiers"))
        if self.header.get("id") != dossier_id:
            return                       # un autre dossier a été choisi depuis
        full = {**self.header, **saved}
        if natures_of(ui.mesure_label(full)) != natures_of(ui.mesure_label(self.header)):
            self.checked = []            # autres actes : les modèles sont à choisir
        self._show_dossier(full)
        if _plain(ui.mesure_label(full)) != _plain(wanted):
            # Éloignement a répondu sans la mesure demandée : on dit ce qu'il garde.
            kept = ui.mesure_label(full) or "aucune"
            self.status(f"Mesure gardée par Éloignement : {kept}.", "warning")
        elif not ui.blocked_reason(self.header):
            self.status("Mesure envisagée enregistrée dans le dossier.", "success")

    # ② modèle ----------------------------------------------------------------------
    def toggle_scope(self):
        self.everything = not self.everything
        self.show_modeles()

    def show_modeles(self):
        """La liste : les modèles de la mesure envisagée du dossier quand elle
        en désigne, tous sinon ou sur demande ; puis le filtre saisi."""
        mesure = ui.mesure_label(self.header) if self.header else ""
        suggested = proposed(self.catalogue, mesure)
        narrowed = bool(suggested) and not self.everything
        base = suggested if narrowed else self.catalogue
        self.shown = filtered(base, self.form.text("filter"))
        self.form.set_items("modeles", [self._modele_line(m) for m in self.shown])
        self.resize(*self.size)         # une liste plus courte ou plus longue : autre partage
        count = len(self._checked_modeles())
        self.form.set_label("create", f"③ Créer les {count} actes" if count > 1 else CREATE_ONE)
        self.form.set_label("m_hint", self._hint(mesure, suggested, narrowed))
        self.form.set_label("scope", ONLY_PROPOSED if self.everything else ALL_MODELES)
        self.form.show("scope", bool(suggested))

    def _hint(self, mesure, suggested, narrowed):
        if not self.catalogue:
            return ""
        if narrowed:
            return f"Proposés pour la mesure envisagée ({mesure}) : {len(suggested)}."
        if mesure and not suggested:
            return f"Aucun modèle propre à « {mesure} » : tous les modèles."
        return f"Tous les modèles : {len(self.catalogue)}."

    def _modele_line(self, modele):
        mark = CHECKED if str(modele.get("id")) in self.checked else UNCHECKED
        return f"{mark} {ui.modele_line(modele)}"

    def modele_clicked(self):
        """Un clic sur une ligne coche ou décoche son modèle. La liste est
        redessinée sans ligne choisie : l'écho du même clic ne trouve rien."""
        picked = self.form.selected("modeles")
        if not picked or picked[0] >= len(self.shown):
            return
        key = str(self.shown[picked[0]].get("id"))
        if key in self.checked:
            self.checked.remove(key)
        else:
            self.checked.append(key)
        self.show_modeles()

    def _checked_modeles(self):
        """Les modèles cochés, dans l'ordre des coches ; un modèle que le
        filtre cache reste coché."""
        by_id = {str(m.get("id")): m for m in self.catalogue}
        return [by_id[key] for key in self.checked if key in by_id]

    # ③ création ---------------------------------------------------------------------
    def _dossier_ready(self):
        if not self.header:
            self.status(PICK_DOSSIER, "warning")
            return None
        reason = ui.blocked_reason(self.header)
        if reason:
            self.status(reason, "warning")
            return None
        return self.header

    def create(self):
        if self.creating:
            return
        dossier = self._dossier_ready()
        if dossier is None:
            return
        modeles = self._checked_modeles()
        if not modeles:
            self.status(PICK_MODELE, "warning")
            return
        jobs = self._with_options(modeles)
        if jobs is None:
            return
        self.status("")
        if len(jobs) == 1:
            self.ui.generate(self.doc, jobs[0][0], dossier, jobs[0][1])
            return
        self.creating = True
        lot.Lot(self.session, self.doc, dossier, jobs,
                lambda text: self._lot_done(dossier, text)).start()

    def _with_options(self, modeles):
        """Chaque modèle avec les options qu'il exige, demandées l'une après
        l'autre avant toute création ; None si l'agent renonce à l'une d'elles."""
        jobs = []
        for modele in modeles:
            wanted = options_mod.required(modele)
            chosen = ui.OptionsDialog(self.session, modele, wanted).run() if wanted else {}
            if chosen is None:
                return None
            jobs.append((modele, chosen))
        return jobs

    def _lot_done(self, dossier, text):
        """Vrai si le compte rendu a pu être montré dans l'onglet."""
        self.creating = False
        if self.closed:
            return False
        if self.header.get("id") == dossier.get("id"):
            self.checked = []           # les coches d'un autre dossier, choisi depuis, restent
        self.show_modeles()
        self.status(text.split("\n")[0], "success")
        return True

    def fill_document(self):
        dossier = self._dossier_ready()
        if dossier is not None:
            self.ui.fill_from(self.doc, dossier)


# -- un volet par fenêtre ----------------------------------------------------------------------

class Volet:
    """Le contenu de l'onglet dans une fenêtre : il suit l'état du document.

    `window` est la fenêtre que le volet latéral affiche, la même toute la vie
    de l'onglet ; le contenu, lui, est remplacé quand le document devient lié."""

    def __init__(self, uno_ctx, frame, parent, on_resized=None):
        self.ctx, self.parent = uno_ctx, parent
        self.on_resized = on_resized or (lambda: None)
        self.doc = frame.getController().getModel()
        self.window = make_container(uno_ctx, parent)
        self._resized = _Resized(self.fit)
        try:
            parent.addWindowListener(self._resized)     # le volet latéral change de taille
        except Exception:
            pass
        self.form = self.content = None
        self.linked = None
        self.height = NewAct.HEIGHT
        self.disposed = False
        self._fitted = None         # dernière taille posée : la reposer ne sert à rien
        deck.volets.append(self)
        self.rebuild()

    def rebuild(self):
        """Pose le contenu qui convient au document, ou le met à jour s'il est
        déjà le bon. Sans shell (LibreOffice crée parfois l'onglet avant la fin
        du démarrage de l'extension), l'onglet reste vide : l'écoute des
        documents rappelle `rebuild` dès qu'elle est en place."""
        shell = ui.process_shell()
        if shell is None or self.disposed:
            return
        linked = link_mod.read_link(self.doc) is not None
        if self.form is not None and linked == self.linked:
            self.content.render()
            return
        session = get_session(shell)
        if session.ui is None:
            session.ui = ui.EloignementUI(session)
        self._clear()
        self.form = PanelForm(session, self.window.getPeer())
        self.linked = linked
        if linked:
            self.content = session.ui.embed_panel(self.doc, self.form)
            self.height = ui.Panel.HEIGHT
        else:
            self.content = NewAct(self.form, session.ui, self.doc, self._tool(session))
            self.height = NewAct.HEIGHT
        self.form.flush()
        self.fit()
        self.on_resized()

    def _tool(self, session):
        return lambda name, args, then: ui.call_tool(session, self.doc, name, args, then)

    def _clear(self):
        if self.content is not None:
            self.content.close()
        if self.form is not None:
            self.form.dispose()
        self.form = self.content = None

    @property
    def stretches(self):
        """Le parcours d'un nouvel acte prend toute la hauteur offerte : ses
        listes en profitent. Le volet d'un acte lié garde sa hauteur."""
        return hasattr(self.content, "resize")

    def fit(self):
        """Fenêtre et contenu occupent la place que le volet latéral donne."""
        if self.disposed:
            return
        try:
            given = self.parent.getPosSize()
            width = max(given.Width, WIDTH)
            height = max(given.Height, self.height) if self.stretches else self.height
            if (width, height, id(self.form)) == self._fitted:
                return
            self._fitted = (width, height, id(self.form))
            self.window.setPosSize(0, 0, width, height, dsfr.POSSIZE)
            if self.form is not None:
                self.form.window.setPosSize(0, 0, width, height, dsfr.POSSIZE)
            if self.stretches:
                self.content.resize(width, height)
        except Exception:
            pass

    def dispose(self):
        self.disposed = True
        try:
            self.parent.removeWindowListener(self._resized)
        except Exception:
            pass
        if self in deck.volets:
            deck.volets.remove(self)
        self._clear()
        try:
            self.window.dispose()
        except Exception:
            pass


# -- ce que LibreOffice instancie --------------------------------------------------------------

class SidebarPanel(*ui._bases(_XUIElement, _XToolPanel, _XSidebarPanel, _XComponent)):
    """Le panneau que le volet latéral affiche : une fenêtre, et sa hauteur."""

    def __init__(self, uno_ctx, url, args):
        self.ResourceURL, self.Type = url, TOOLPANEL
        self.Frame = args.get("Frame")
        self.sidebar = args.get("Sidebar")
        self.volet = Volet(uno_ctx, self.Frame, args["ParentWindow"], self._resized)
        self.Window = self.volet.window

    def _resized(self):
        try:
            self.sidebar.requestLayout()
        except Exception:
            pass

    # XUIElement
    def getRealInterface(self):
        return self

    # XToolPanel
    def createAccessible(self, _parent):
        return None

    # XSidebarPanel
    def getHeightForWidth(self, _width):
        self.volet.fit()
        height = self.volet.height
        most = -1 if self.volet.stretches else height      # -1 : autant que le volet en offre
        return uno.createUnoStruct("com.sun.star.ui.LayoutSize", height, most, height)

    def getMinimalWidth(self):
        return WIDTH

    # XComponent
    def dispose(self):
        self.volet.dispose()

    def addEventListener(self, _listener):
        pass

    def removeEventListener(self, _listener):
        pass


class PanelFactory(*ui._bases(_XUIElementFactory, _XServiceInfo)):
    def __init__(self, uno_ctx):
        self.ctx = uno_ctx

    def createUIElement(self, url, args):
        return SidebarPanel(self.ctx, url, {a.Name: a.Value for a in args})

    def getImplementationName(self):
        return FACTORY

    def supportsService(self, name):
        return name == FACTORY

    def getSupportedServiceNames(self):
        return (FACTORY,)


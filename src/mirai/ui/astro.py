"""Volet « Astro » de Calc : mettre à jour le tableau de suivi, pas à pas.

Le parcours s'affiche dans l'onglet « Astro » du volet latéral de Calc
(ui/astro_volet.py), ou, dans une fenêtre de classeur ouverte avant que
l'onglet soit autorisé, dans une fenêtre non modale posée dessus. Il s'adresse
à un agent peu à l'aise avec l'outil : trois étapes numérotées, dans
l'ordre où les faire, ce qui protège son tableau toujours sous les yeux, et un
code d'assistance qu'il peut dicter au téléphone.

Le réseau et la macro tournent dans un thread de travail (`core/astro_run.py`) ;
ce qui touche UNO revient par le dispatcher. Pendant une mise à jour, la fenêtre
du classeur ne reçoit plus la souris ni le clavier : la macro écrit des lignes
dont elle a relevé le rang, un tri de l'agent au milieu les décalerait.
"""

import re
import threading
import time
from datetime import datetime, timedelta

import uno
import unohelper

from ..core import astro_agent, astro_run, astro_synchro
from ..core.burst import Burst
from ..core.shell_facade import SESSION_SIGNED_OUT
from ..core.ui_thread import MainThreadDispatcher
from . import astro_deck as deck
from . import dsfr
from .eloignement import Form, _Closer, ask, background

try:
    from com.sun.star.awt import XKeyHandler as _XKeyHandler
    from com.sun.star.frame import XDispatch as _XDispatch
    from com.sun.star.frame import XDispatchProviderInterceptor as _XInterceptor
except ImportError:  # hors LibreOffice
    _XKeyHandler = _XDispatch = _XInterceptor = None

try:
    from com.sun.star.datatransfer import DataFlavor
    from com.sun.star.datatransfer import XTransferable as _XTransferable
except ImportError:  # hors LibreOffice
    DataFlavor = _XTransferable = None

TITLE = "Astro · tableau de suivi"
DANGER = 0xB10000         # rouge sombre du bouton « Arrêter »
DANGER_HOVER = 0x8A0000
# Au-delà, la dernière synchro d'Astro avec Télérecours est signalée comme ancienne.
STALE = timedelta(hours=36)
# Astro dit jusqu'à quand il est à jour : après une synchro d'une période
# passée, qui s'arrête exprès deux jours ouvrés plus tôt, quatre jours de
# retard (week-end compris) sont normaux.
BEHIND = timedelta(days=5)
LINE = 18               # hauteur d'une ligne de texte du parcours
LINE_CHARS = 52         # ce qu'une ligne du parcours contient de caractères
RESULT_LINES = 7        # le plus long des comptes rendus, à la largeur du parcours
PREVIEW = "Astro · simulation"
_ADDRESS = re.compile(r"https?://\S+$")

STEP_1 = ("Dans Astro, en haut de la page, la synchro avec Télérecours doit être récente. "
          "Sinon votre tableau recevrait des données anciennes.")
STEP_2 = (f"Un essai : rien n'est écrit dans votre tableau. Le détail s'affiche dans "
          f"l'onglet « {PREVIEW} ».")
STEP_3 = ("Astro ajoute les dossiers nouveaux et reporte les changements. "
          "Ce que vous avez saisi vous-même est gardé.")
TRUST = (
    "✓ Vos saisies ne sont jamais remplacées.",
    "✓ Une copie du classeur est faite avant d'écrire.",
    "✓ Édition > Annuler défait toute la mise à jour.",
    "✓ Astro est seulement lu : rien ne lui est envoyé.",
)
LEGEND = ("Jaune : mis à jour par Astro. Orange : à arbitrer, votre saisie est gardée et la "
          "valeur d'Astro est notée dans la colonne « Astro · changement ».")
BUSY = ("Ne touchez pas au tableau pendant la mise à jour : il est verrouillé le temps "
        "qu'elle finisse.")
READ_ONLY = ("Ce classeur est ouvert en lecture seule (un collègue l'a peut-être ouvert). "
             "Ouvrez-le en écriture pour le mettre à jour.")
NO_ACCESS = "Il manque l'accès à Astro pour ce classeur : cliquez sur « Enregistrer mon accès »."
SIGN_IN = ("Votre connexion MIrAI est fermée : cliquez sur « Me connecter à MIrAI ». "
           "Elle sert aussi à lire Astro, vous n'avez rien d'autre à saisir.")
CHOOSE = ("Dites de quelle préfecture ce tableau suit les dossiers : cliquez sur "
          "« Vérifier Astro » et choisissez-la.")
UNEXPECTED = "Une erreur inattendue s'est produite. Donnez le code d'assistance à votre support."

# Ce que chaque arrêt veut dire pour l'agent, et quoi faire. Les arrêts absents
# d'ici gardent le message de la macro, écrit pour lui.
REASONS = {
    astro_agent.SIGNED_OUT: ("Astro n'a pas reconnu votre connexion MIrAI. Cliquez sur "
                             "« Me connecter à MIrAI », puis réessayez."),
    astro_agent.FORBIDDEN: ("Votre compte ne donne pas accès, dans Astro, à la préfecture de ce "
                            "tableau. Donnez le code d'assistance à votre support."),
    astro_agent.NONE: ("Votre compte n'est rattaché à aucune préfecture dans Astro. Demandez "
                       "ce rattachement à votre référent Astro."),
    "JETON_REFUSE": ("Astro refuse le jeton d'accès de ce classeur. Demandez-en un nouveau à "
                     "votre référent Astro, puis cliquez sur « Enregistrer mon accès »."),
    "INJOIGNABLE": ("Astro ne répond pas. Vérifiez que le poste est bien sur le réseau du "
                    "ministère, puis réessayez. Rien n'est perdu : la mise à jour reprendra "
                    "où elle s'est arrêtée."),
    "CERTIFICAT": ("Ce poste ne reconnaît pas le certificat d'Astro. C'est un réglage du "
                   "poste : donnez le code d'assistance à votre support."),
    "TROP_DE_LECTURES": ("Astro demande d'attendre avant de le relire. "
                         "Réessayez dans quelques minutes."),
    "REPONSE": ("Astro a répondu autre chose que prévu. Réessayez plus tard ; si cela dure, "
                "donnez le code d'assistance à votre support."),
    "CORRESPONDANCE": ("Votre tableau n'a pas les mêmes colonnes qu'Astro. Astro propose de "
                       "relier vos colonnes aux siennes dans l'onglet « Astro », sous "
                       "« Colonnes reliées ». Vérifiez cette liste, corrigez-la au besoin, puis "
                       "refaites un essai (étape 2). Rien n'a été écrit dans votre tableau."),
}
# Un arrêt qui demande un geste de l'agent, sans que rien n'ait échoué.
EXPECTED = {"CORRESPONDANCE", astro_run.STOPPED, astro_run.NOT_STARTED}


def plural(count, singular, plural_form):
    return f"{count} {singular if count < 2 else plural_form}"


def counts_line(counts):
    """« 4 lignes nouvelles, 2 modifiées, 1 à arbitrer, 0 retirée »."""
    return ", ".join((
        plural(counts.get("nouvelles", 0), "ligne nouvelle", "lignes nouvelles"),
        plural(counts.get("modifiees", 0), "modifiée", "modifiées"),
        f"{counts.get('a_arbitrer', 0)} à arbitrer",
        plural(counts.get("retirees", 0), "retirée d'Astro", "retirées d'Astro"),
    ))


def explain(outcome):
    """Le résultat d'une mise à jour, en mots simples : (texte, ton)."""
    if not outcome.done:
        text = REASONS.get(outcome.motif) or outcome.message or UNEXPECTED
        return text, ("warning" if outcome.motif in EXPECTED else "error")
    counts = outcome.counts
    # Ce que la macro a remarqué dans le tableau (un dossier sur deux lignes,
    # une colonne d'Astro absente) : l'agent doit le lire ici aussi.
    extras = [f"{remark[0].upper()}{remark[1:]}." for remark in outcome.remarks if remark]
    if counts.get("en_double") and not any("en double" in remark for remark in outcome.remarks):
        extras.append(plural(counts["en_double"], "dossier en double n'a pas été touché",
                             "dossiers en double n'ont pas été touchés")
                      + " : voyez la note « Doublon ».")
    if outcome.counters.waiting:
        extras.append("Astro calculait encore des lignes : refaites une mise à jour plus tard.")
    if outcome.mode == astro_run.SIMULATION:
        text = (f"Essai terminé, rien n'a été écrit. Astro apporterait : {counts_line(counts)}. "
                f"Le détail est dans l'onglet « {PREVIEW} ». "
                "Si cela vous convient, passez à l'étape 3.")
        return " ".join([text] + extras), "success"
    text = " ".join([f"Tableau mis à jour : {counts_line(counts)}."] + extras)
    # La légende des couleurs passe après ce qui demande un geste, et seulement
    # si elle tient : un compte rendu coupé ne se lit plus.
    if len(text) + 1 + len(LEGEND) <= RESULT_LINES * LINE_CHARS:
        text = f"{text} {LEGEND}"
    return text, "success"


def _dated(moment):
    return f"le {moment:%d/%m/%Y} à {moment:%H} h {moment:%M}"


def explain_source(source, now=None):
    """D'où viennent les données et de quand elles datent : (phrase, vrai si la
    date est ancienne). ("", faux) quand Astro n'en dit rien."""
    if not source or not (source["name"] or source["known"]):
        return "", False
    name = source["name"] or "Astro"
    if not source["known"]:
        return f"Données de : {name}.", False
    now = now or datetime.now().astimezone()
    until, last = source.get("until"), source["last"]
    if until is not None:
        old = now - until > BEHIND
        return (f"{name} : à jour de Télérecours jusqu'au {_dated(until)[3:]}."
                + (" C'est ancien." if old else "")), old
    if last is None:
        return f"{name} : Astro n'a encore fini aucune synchro avec Télérecours.", True
    old = now - last > STALE
    return (f"{name} : dernière synchro avec Télérecours {_dated(last)}."
            + (" C'est ancien." if old else "")), old


def explain_check(status, waiting, source=None, now=None):
    """Le résultat de « Vérifier Astro » : (texte, ton)."""
    if status != "ok":
        return REASONS.get(status, REASONS["REPONSE"]), "error"
    where, old = explain_source(source, now)
    if waiting:
        return (f"Astro répond, mais calcule encore {plural(waiting, 'ligne', 'lignes')}. "
                "Attendez quelques minutes, puis vérifiez à nouveau. " + where).strip(), "warning"
    if old:
        return (f"Astro répond. {where} Lancez d'abord la synchro dans Astro "
                "(bouton « Ouvrir Astro »)."), "warning"
    return f"✓ Astro répond et a fini ses calculs. {where}".strip() + (
        "" if where else " Vous pouvez continuer."), "success"


def _bases(*interfaces):
    return (unohelper.Base,) + tuple(i for i in interfaces if isinstance(i, type))


class _Deaf(*_bases(_XKeyHandler)):
    """Avale les frappes destinées au classeur. Couper ses fenêtres arrête la
    souris, pas le clavier : Calc sert encore la frappe à la grille."""

    def keyPressed(self, _event):
        return True

    def keyReleased(self, _event):
        return True

    def disposing(self, event):
        pass


OWN = "service:fr.gouv.interieur.mirai."     # les commandes du menu MIrAI


class _Held(*_bases(_XDispatch)):
    """Une commande du menu MIrAI, sans effet tant que la mise à jour dure.
    Le menu garde ainsi ses entrées actives : rendu sans commande, il reste
    grisé une fois la mise à jour finie."""

    def __init__(self, gate):
        self.gate = gate

    def dispatch(self, url, arguments):
        real = self.gate.real(url)
        if real is not None:
            real.dispatch(url, arguments)

    def addStatusListener(self, _listener, _url):
        pass

    def removeStatusListener(self, _listener, _url):
        pass


class _NoCommand(*_bases(_XInterceptor)):
    """Refuse toute commande de Calc (menus, barres d'outils, raccourcis) :
    une ligne supprimée en cours de route décale ce que la mise à jour écrit."""

    def __init__(self, frame):
        self.frame = frame
        self.closed = True
        self.slave = self.master = None

    def real(self, url):
        """La vraie commande, une fois la mise à jour finie ; None avant."""
        return None if self.closed else self.frame.queryDispatch(url, "_self", 0)

    def queryDispatch(self, url, _target, _flags):
        return _Held(self) if str(getattr(url, "Complete", "")).startswith(OWN) else None

    def queryDispatches(self, requests):
        return tuple(self.queryDispatch(request.FeatureURL, "", 0) for request in requests)

    def getSlaveDispatchProvider(self):
        return self.slave

    def setSlaveDispatchProvider(self, provider):
        self.slave = provider

    def getMasterDispatchProvider(self):
        return self.master

    def setMasterDispatchProvider(self, provider):
        self.master = provider


class _Text(*_bases(_XTransferable)):
    """Un texte à poser dans le presse-papiers."""

    MIME = "text/plain;charset=utf-16"

    def __init__(self, text):
        self._text = text

    def getTransferData(self, _flavor):
        return self._text

    def getTransferDataFlavors(self):
        return (DataFlavor(self.MIME, "Unicode-Text", uno.getTypeByName("string")),)

    def isDataFlavorSupported(self, flavor):
        return flavor.MimeType == self.MIME


def copy_text(shell, text):
    ctx = shell.uno_ctx
    clipboard = ctx.getServiceManager().createInstanceWithContext(
        "com.sun.star.datatransfer.clipboard.SystemClipboard", ctx)
    clipboard.setContents(_Text(text), None)


class AstroSession:
    """Ce que les volets Astro du processus partagent : la coquille et le dispatcher."""

    def __init__(self, shell):
        self.shell = shell
        self.dispatcher = MainThreadDispatcher(shell.uno_ctx, log=shell.log)
        self.panels = {}

    def log(self, message):
        self.shell.log(message)


_session = [None]


SWITCH_WAIT_S = 120
_waiting = [False]      # une attente de la réponse du DM est déjà en cours


def sync_when_known(shell, wait_s=SWITCH_WAIT_S, step=1.0, sleep=time.sleep):
    """L'entrée de menu et l'onglet suivent l'interrupteur. À l'ouverture du
    premier document, le DM n'a pas encore dit s'il est allumé : ils sont posés
    quand il l'a dit (fil de travail pour attendre, thread principal pour poser)."""
    def apply():
        astro_synchro.sync_menu(shell)
        deck.sync(shell, shell.feature_state(astro_synchro.FEATURE))

    if shell.feature_state(astro_synchro.FEATURE) is not None:
        apply()
        return
    if _waiting[0]:
        return
    _waiting[0] = True

    def wait():
        deadline = time.monotonic() + wait_s
        while shell.feature_state(astro_synchro.FEATURE) is None \
                and time.monotonic() < deadline:
            sleep(step)
        return shell.feature_state(astro_synchro.FEATURE)

    def done(state, error):
        _waiting[0] = False
        if error is None and state is not None:
            apply()
            shell.log(f"[astro] interrupteur connu après l'ouverture : {state}")

    background(get_session(shell), wait, done)


def get_session(shell):
    if _session[0] is None:
        _session[0] = AstroSession(shell)
    return _session[0]


def reset_for_tests():
    _session[0] = None
    _waiting[0] = False


class OrganisationDialog(Form):
    """Un agent de plusieurs préfectures dit laquelle ce tableau suit. Rend son code."""

    fits_text = True

    def __init__(self, session, choices):
        super().__init__(session, "Quelle préfecture pour ce tableau ?", 440, 300)
        self.codes = [code for code, _name in choices]
        self.label("intro", "Vous avez accès à plusieurs préfectures dans Astro. Choisissez "
                   "celle dont ce tableau suit les dossiers : il ne lira plus qu'elle.",
                   16, 12, 408, 34, multiline=True)
        self.listbox("list", 16, 52, 408, 170)
        self.set_items("list", [f"{name} ({code})" for code, name in choices])
        self.label("error", "", 16, 228, 408, 18, tone="error")
        self.button("save", "Choisir", 16, 252, 150, 28, self.validate, primary=True)
        self.button("cancel", "Annuler", 176, 252, 100, 28, self.close)

    def validate(self):
        picked = self.selected("list")
        if not picked:
            self.set_label("error", "Cliquez sur une préfecture de la liste.")
            return
        self.close(self.codes[picked[0]])


class AccessDialog(Form):
    """Premier usage : le jeton d'accès, et l'adresse d'Astro si le DM ne la donne pas."""

    fits_text = True

    def __init__(self, session, address, need_address):
        super().__init__(session, "Mon accès à Astro", 440, 250 if need_address else 190)
        self.need_address = need_address
        self.label("intro", "Collez ici le jeton d'accès que votre référent Astro vous a remis. "
                   "Il est gardé dans ce classeur, et ne sert qu'à lire Astro.",
                   16, 12, 408, 34, multiline=True)
        self.label("token_label", "Jeton d'accès", 16, 52, 408, 16, bold=True)
        self.edit("token", 16, 70, 408, 24, on_enter=self.validate)
        y = 102
        if need_address:
            self.label("address_label", "Adresse d'Astro (elle commence par https://)",
                       16, y, 408, 16, bold=True)
            self.edit("address", 16, y + 18, 408, 24, on_enter=self.validate)
            if address:
                self.models["address"].Text = address
            y += 54
        self.label("error", "", 16, y, 408, 18, tone="error")
        self.button("save", "Enregistrer", 16, y + 24, 150, 28, self.validate, primary=True)
        self.button("cancel", "Annuler", 176, y + 24, 100, 28, self.close)

    def validate(self):
        token = self.text("token").strip()
        address = self.text("address").strip().rstrip("/") if self.need_address else ""
        if not token:
            self.set_label("error", "Collez le jeton d'accès avant d'enregistrer.")
            return
        if self.need_address and not _ADDRESS.match(address):
            self.set_label("error", "L'adresse d'Astro doit commencer par https://")
            return
        self.close((token, address))


def danger_button(form, name, text, x, y, w, h, on_click):
    """Un bouton plein, rouge sombre à texte blanc : le geste qui interrompt."""
    control, model = dsfr.add_control(form.dialog, form.model, name, "FixedText", x, y, w, h, {
        "Label": text, "BackgroundColor": DANGER, "TextColor": dsfr.TOKENS["text_inverted"],
        "FontName": form.font, "FontHeight": 9, "FontWeight": 150.0,
        "Align": 1, "VerticalAlign": 1,
    })
    handler = dsfr.ClickHandler(model, on_click=on_click, bg=DANGER, bg_hover=DANGER_HOVER)
    control.addMouseListener(handler)
    form.models[name] = model
    form.boxes[name] = (x, y, w, h)
    form.handlers.append(control)


def place_in(parent, panel):
    """La place de `panel` dans la fenêtre `parent` : (x, y), ou None.

    Une fenêtre ne dit sa place que dans sa fenêtre mère, et ne nomme pas cette
    mère. La chaîne d'accessibilité du panneau, elle, remonte : on y additionne
    les décalages jusqu'à l'ancêtre qui a la taille de `parent`. Les fenêtres
    enfants de `parent` ne sont pas interrogées : sous Windows elles n'ont pas
    d'accessibilité."""
    size = parent.getPosSize()
    node = panel.getAccessibleContext()
    x = y = 0
    for _ in range(16):
        spot = node.getLocation()
        x, y = x + spot.X, y + spot.Y
        node = node.getAccessibleParent().getAccessibleContext()
        reached = node.getSize()
        if (reached.Width, reached.Height) == (size.Width, size.Height):
            return x, y
    return None


def windows_beside(parent, panel):
    """Les fenêtres enfants de `parent` autres que celle qui porte `panel`,
    reconnue à sa place. None si elle ne se reconnaît pas."""
    try:
        x, y = place_in(parent, panel)
        beside, holders = [], 0
        for child in parent.getWindows():
            box = child.getPosSize()
            if box.X <= x < box.X + box.Width and box.Y <= y < box.Y + box.Height:
                holders += 1
            else:
                beside.append(child)
    except Exception:
        return None
    return beside if holders == 1 else None


def _why_unknown(parent, panel):
    """Des nombres pour l'assistance : rien du classeur."""
    try:
        place = place_in(parent, panel)
    except Exception as exc:
        place = type(exc).__name__
    try:
        size = parent.getPosSize()
        boxes = [child.getPosSize() for child in parent.getWindows()]
        shapes = " ".join(f"{b.X},{b.Y},{b.Width}x{b.Height}" for b in boxes)
        return f"place {place} ; document {size.Width}x{size.Height} ; enfants {shapes}"
    except Exception as exc:
        return f"place {place} ; {type(exc).__name__}"


class Panel:
    WIDTH = 364
    HEIGHT = 840
    # Ces textes changent : leur zone suit ce qu'ils disent, sans blanc ni coupure.
    ELASTIC = ("note", "s1_state", "result")

    def __init__(self, session, doc, form=None):
        """`form` : les contrôles de l'onglet du volet latéral ; sans lui, le
        parcours ouvre sa propre fenêtre."""
        self.session = session
        self.doc = doc
        self.embedded = form is not None
        self.workbook = astro_run.workbook_of(doc)
        self.running = False
        self.stop = threading.Event()
        self._locked = ()          # fenêtres coupées le temps d'une mise à jour
        self._deaf = None          # ce qui avale la frappe pendant ce temps
        self._no_command = None    # ce qui refuse les commandes de Calc
        self.outcome = None
        self.check = None          # (texte, ton) de la dernière vérification
        self.note = ""
        self.form = form or Form(session, TITLE, self.WIDTH, self.HEIGHT)
        self.form.elastic = self.ELASTIC
        self.height = self.HEIGHT
        self.on_height = lambda: None       # l'onglet redemande sa place au volet latéral
        self._build()
        if not self.embedded:
            self._place()
        session.panels[id(doc)] = self
        try:
            astro_synchro.prefill_address(self.workbook,
                                          astro_synchro.default_address(session.shell))
        except Exception as exc:
            session.log(f"[astro] adresse par défaut : {type(exc).__name__}")
        self.render()
        if not self.embedded:
            self.form.dialog.setVisible(True)

    # -- construction -----------------------------------------------------------
    def _build(self):
        f, w = self.form, self.WIDTH - 32
        half = (w - 8) // 2
        at = [12]           # ordonnée de la prochaine zone

        def row(height, gap=4):
            y = at[0]
            at[0] += height + gap
            return y

        def text(name, content, lines, **style):
            f.label(name, content, 16, row(lines * LINE + 2), w, lines * LINE + 2,
                    multiline=True, **style)

        def heading(name, content, tone="primary"):
            f.label(name, content, 16, row(18, 2), w, 18, bold=True, tone=tone,
                    multiline=True)

        f.label("title", "Mettre à jour mon tableau avec Astro", 16, row(22, 2), w, 22,
                bold=True, size=10, multiline=True)
        # Le code d'assistance en tête : la place que LibreOffice laisse à l'onglet
        # dépend de la fenêtre et des barres d'outils de chacun, et c'est le bas qui
        # sort de l'écran. Au téléphone, l'agent doit le lire sans faire défiler.
        heading("assist", "Besoin d'aide ? Au téléphone, donnez ce code :", tone="text_body")
        y = row(26)
        f.label("code", "", 16, y + 2, half, 20, bold=True, size=11, tone="primary")
        f.button("copy", "Copier le diagnostic", 24 + half, y, half, 26, self.copy_diagnostic)
        # Ce que le clic a fait se lit sous le bouton, pas en bas de l'onglet.
        text("note", "", 2, tone="text_mention")
        text("intro", "Astro recopie ses dossiers dans votre tableau de suivi. "
             "Suivez les trois étapes, de haut en bas.", 2)
        heading("s1", "1 · D'abord : Astro est-il à jour ?")
        text("s1_text", STEP_1, 3)
        y = row(26)
        f.button("check", "Vérifier Astro", 16, y, half, 26, self.check_astro)
        f.button("access", "Enregistrer mon accès", 16, y, half, 26, self.ask_access)
        f.button("signin", "Me connecter à MIrAI", 16, y, half, 26, self.sign_in)
        f.button("open", "Ouvrir Astro", 24 + half, y, half, 26, self.open_astro)
        text("s1_state", "", 5)
        heading("s2", "2 · Voir ce qui va changer")
        text("s2_text", STEP_2, 3)
        f.button("simulate", "Faire un essai (rien n'est écrit)", 16, row(26, 8), w, 26,
                 self.simulate)
        heading("s3", "3 · Mettre à jour mon tableau")
        text("s3_text", STEP_3, 3)
        y = row(30)
        f.button("write", "Mettre à jour mon tableau", 16, y, w, 30, self.write, primary=True)
        danger_button(f, "stop", "Arrêter la mise à jour", 16, y, w, 30, self.ask_stop)
        text("result", "", RESULT_LINES)
        at[0] += 4
        heading("trust", "Ce qui protège votre tableau", tone="text_body")
        for index, line in enumerate(TRUST):
            f.label(f"trust_{index}", line, 16, row(LINE, 0), w, LINE, tone="success",
                    multiline=True)

    def _place(self):
        f = self.form
        closer = _Closer(self.close)
        f.handlers.append(closer)
        parent = self.doc.getCurrentController().getFrame().getContainerWindow()
        f.dialog.createPeer(self.session.shell.toolkit(), parent)
        try:
            f.dialog.addTopWindowListener(closer)
            ps = parent.getPosSize()
            if ps.Width > 0 and ps.Height > 0:
                f.dialog.setPosSize(ps.X + max(0, ps.Width - self.WIDTH - 24), ps.Y + 60, 0, 0,
                                    dsfr.POS)
        except Exception:
            pass

    def bring_to_front(self):
        if self.embedded:
            return
        try:
            self.form.dialog.setVisible(True)
            self.form.dialog.getPeer().toFront()
        except Exception:
            pass

    # -- affichage --------------------------------------------------------------
    def state(self):
        try:
            return astro_run.workbook_state(self.workbook)
        except Exception as exc:
            self.session.log(f"[astro] état du classeur illisible : {type(exc).__name__}")
            return {"read_only": False, "settings": False, "token": False, "address": False,
                    "synced": False, "last": "", "result": ""}

    def render(self):
        f, state = self.form, self.state()
        agent = self.agent()
        signed_out = agent and self.signed_out()
        ready = ((agent and not signed_out) or (state["token"] and state["address"])) \
            and not state["read_only"]
        idle = not self.running
        # Pendant une mise à jour les boutons restent à leur place, grisés : un
        # écran dont les boutons disparaissent laisse croire à une panne. Seul le
        # bouton de l'étape 3 cède sa place au lien « Arrêter ».
        self._offer("access", not ready and not agent and not state["read_only"], idle)
        self._offer("signin", signed_out and not state["read_only"], idle)
        self._offer("check", ready, idle)
        self._offer("open", bool(self.address()), idle)
        self._offer("simulate", ready, idle)
        self._offer("copy", True, idle)
        f.show("write", idle and ready)
        f.show("stop", self.running)
        if state["read_only"]:
            f.set_label("s1_state", READ_ONLY, "error")
        elif signed_out:
            f.set_label("s1_state", SIGN_IN, "warning")
        elif not ready:
            f.set_label("s1_state", NO_ACCESS, "warning")
        elif self.check is not None:
            f.set_label("s1_state", self.check[0], self.check[1])
        elif state["synced"]:
            f.set_label("s1_state", "Ce tableau a déjà été mis à jour depuis Astro.",
                        "text_mention")
        else:
            f.set_label("s1_state", "Ce tableau n'a pas encore été mis à jour depuis Astro.",
                        "text_mention")
        if idle and self.outcome is not None:
            text, tone = explain(self.outcome)
            f.set_label("result", text, tone)
        elif idle:
            f.set_label("result", "")
        f.set_label("code", self.outcome.code if self.outcome else "—")
        f.set_label("note", self.note)
        self.settle()

    def settle(self):
        """Donne à chaque texte la place qu'il prend vraiment sur ce poste."""
        try:
            if not self.embedded:
                self.form.fit_dialog()
                return
            height = self.form.settle() + 12
        except Exception as exc:
            self.session.log(f"[astro] mise en place des textes : {type(exc).__name__}")
            return
        if height != self.height:
            self.height = height
            self.on_height()

    def _offer(self, name, shown, usable):
        """Montre un bouton, et le grise quand il ne peut pas servir."""
        self.form.show(name, shown)
        try:
            model = self.form.models[name]
            model.Enabled = bool(usable)
            # Un texte cliquable ne se grise pas seul : ses couleurs le disent.
            model.TextColor = dsfr.TOKENS["primary" if usable else "text_mention"]
            model.BackgroundColor = dsfr.TOKENS["chip_bg" if usable else "bg_alt"]
        except Exception:
            pass

    def progress(self, text):
        if self.running:
            self.form.set_label("result", f"{text.lstrip('⏳ ')}\n{BUSY}", "primary")
            self.settle()

    # -- accès à Astro ----------------------------------------------------------
    def address(self):
        """L'adresse d'Astro de ce classeur, sinon celle que le DM fournit."""
        try:
            written = astro_run.access(self.workbook)[0]
        except Exception:
            written = ""
        return written or astro_synchro.default_address(self.session.shell)

    def agent(self):
        """Vrai si ce classeur se lit avec la connexion MIrAI de l'agent : il n'a
        alors ni jeton ni adresse à saisir."""
        try:
            token = astro_run.access(self.workbook)[1]
        except Exception:
            token = ""
        return astro_agent.offered(self.session.shell, token)

    def signed_out(self):
        try:
            return self.session.shell.session_state() == SESSION_SIGNED_OUT
        except Exception:
            return False        # sans information, ne pas crier à la déconnexion

    def sign_in(self):
        if self.running:
            return
        self.session.shell.sign_in()
        self.check = None
        self.render()

    def _connection(self):
        return astro_agent.Connection(self.session.shell,
                                      astro_agent.stored_organisation(self.doc))

    def _adopt(self, code):
        """Attache la préfecture lue à ce classeur. Vrai si elle y est."""
        try:
            if code and astro_agent.stored_organisation(self.doc) != code:
                astro_agent.store_organisation(self.doc, code)
                self.session.log("[astro] préfecture attachée au classeur")
        except Exception as exc:
            self.session.log(f"[astro] préfecture non attachée : {type(exc).__name__}")
        return bool(code) and astro_agent.stored_organisation(self.doc) == code

    def _check_with_session(self, then=None):
        """« Vérifier Astro » avec la connexion de l'agent ; `then` suit une
        vérification réussie."""
        connection = self._connection()
        self.form.set_label("s1_state", "Vérification en cours…", "primary")
        self.settle()

        def done(result, error):
            status, waiting, head, choices = (
                result if error is None else ("REPONSE", None, None, []))
            self.session.shell.telemetry("AstroCheck", {"astro.status": status})
            self.session.log(f"[astro] vérification : {status}")
            if status == astro_agent.CHOOSE:
                picked = OrganisationDialog(self.session, choices).run()
                if picked and self._adopt(picked):
                    self._check_with_session(then)
                    return
                self.check = (CHOOSE, "warning")
                self.render()
                return
            attached = status == "ok" and self._adopt(connection.organisation)
            source = astro_run.source_of(head) if head else None
            self.check = explain_check(status, waiting, source)
            self.render()
            if attached and then is not None:
                then()

        background(self.session, lambda: astro_agent.check(connection), done)

    def open_astro(self):
        if self.running:
            return
        address = self.address()
        if address:
            self.session.shell.open_link(address)

    def ask_access(self):
        if self.running:
            return
        default = astro_synchro.default_address(self.session.shell)
        picked = AccessDialog(self.session, default, need_address=not default).run()
        if not picked:
            return
        token, address = picked
        try:
            astro_run.save_access(self.workbook, token, address or default)
        except Exception as exc:
            self.session.log(f"[astro] accès non enregistré : {type(exc).__name__}")
            self.note = "L'accès n'a pas pu être enregistré dans ce classeur."
        else:
            self.note = "Accès à Astro enregistré dans ce classeur."
        self.check = None
        self.render()

    def check_astro(self):
        if self.running:
            return
        if self.agent():
            self._check_with_session()
            return
        address, token = astro_run.access(self.workbook)
        if not _ADDRESS.match(address):
            self.check = ("L'adresse d'Astro de ce classeur (onglet « Astro · technique ») "
                          "doit commencer par https://", "error")
            self.render()
            return
        self.form.set_label("s1_state", "Vérification en cours…", "primary")
        self.settle()

        def done(result, error):
            status, waiting, source = result if error is None else ("REPONSE", None, None)
            self.check = explain_check(status, waiting, source)
            self.session.shell.telemetry("AstroCheck", {"astro.status": status})
            self.session.log(f"[astro] vérification : {status}")
            self.render()

        background(self.session, lambda: astro_run.check_access(address, token), done)

    # -- mise à jour ------------------------------------------------------------
    def simulate(self):
        self.start(astro_run.SIMULATION)

    def write(self):
        tried = self.outcome is not None and self.outcome.done
        question = ("Astro va écrire dans votre tableau. Une copie du classeur est faite avant, "
                    "et Édition > Annuler défait toute la mise à jour.")
        if not tried and not self.state()["synced"]:
            question += ("\n\nVous n'avez pas encore fait d'essai (étape 2) : il montre ce qui "
                         "va changer sans rien écrire.")
        if ask(self.session, "Mettre à jour mon tableau", question + "\n\nContinuer ?"):
            self.start(astro_run.WRITE)

    def start(self, mode):
        if self.running:
            return
        agent = self.agent()
        if agent and not astro_agent.stored_organisation(self.doc):
            # Le classeur ne sait pas encore quelle préfecture il lit : la
            # vérification le lui apprend, puis la mise à jour part.
            self._check_with_session(then=lambda: self.start(mode))
            return
        connection = self._connection() if agent else None
        if agent and not self._mark_session():
            return
        self.running = True
        self.stop.clear()
        self.note = ""
        code = astro_run.assist_code()
        self.form.set_label("code", code)
        self.render()
        self.progress("Préparation…")
        self._lock(True)
        dispatcher = self.session.dispatcher
        on_main_thread = Burst(dispatcher.post, timeout=astro_run.CALL_TIMEOUT_S,
                               before_yield=self._hold_lock)

        def work():
            return astro_run.run(
                self.workbook, mode, code=code, stop=self.stop, call=on_main_thread,
                create_client=connection.client if agent else astro_run.vendor.ClientAstro,
                progress=lambda text: dispatcher.post(lambda: self.progress(text)))

        def done(outcome, error):
            self._lock(False)
            self.running = False
            if outcome is None:
                outcome = astro_run.Outcome(code=code, mode=mode,
                                            motif=type(error).__name__, message=UNEXPECTED)
            if agent and outcome.motif == "JETON_REFUSE":
                outcome.motif = astro_agent.SIGNED_OUT
            self.outcome = outcome
            self.session.shell.telemetry("AstroSynchro", outcome.telemetry())
            self.session.log(
                f"[astro] {code} {mode} : {'faite' if outcome.done else outcome.motif}"
                f" en {outcome.duration_ms} ms")
            self.render()
            self.bring_to_front()

        background(self.session, work, done)

    def _mark_session(self):
        """Écrit dans les réglages de la macro que ce classeur se lit avec la connexion
        de l'agent : elle refuse de partir sans jeton. Vrai si c'est fait."""
        try:
            address, token = astro_run.access(self.workbook)
            default = astro_synchro.default_address(self.session.shell)
            if not token or not address:
                astro_run.save_access(self.workbook, "" if token else astro_agent.MARK,
                                      "" if address else default)
            return True
        except Exception as exc:
            self.session.log(f"[astro] connexion non notée dans le classeur : {type(exc).__name__}")
            self.note = "Ce classeur n'a pas pu être préparé pour Astro."
            self.render()
            return False

    def ask_stop(self):
        if self.running:
            self.stop.set()
            self.session.log("[astro] arrêt demandé")
            self.progress("Arrêt demandé : la mise à jour finit ce qu'elle écrit…")

    def _lock(self, locked):
        """Coupe la souris et le clavier du classeur pendant la mise à jour."""
        try:
            if locked:
                self._locked = self._to_lock()
                self.session.log(f"[astro] verrou posé sur {len(self._locked)} fenêtres")
            for window in self._locked:
                window.setEnable(not locked)
            if not locked:
                self._locked = ()
            self._mute_keyboard(locked)
            self._refuse_commands(locked)
        except Exception as exc:
            self.session.log(f"[astro] verrou de la fenêtre : {type(exc).__name__}")

    def _mute_keyboard(self, muted):
        """Le classeur n'entend plus le clavier, ou l'entend à nouveau."""
        controller = self.doc.getCurrentController()
        if muted and self._deaf is None:
            self._deaf = _Deaf()
            controller.addKeyHandler(self._deaf)
        elif not muted and self._deaf is not None:
            deaf, self._deaf = self._deaf, None
            controller.removeKeyHandler(deaf)

    def _refuse_commands(self, refused):
        """Menus, barres d'outils et raccourcis de Calc n'agissent plus sur le
        classeur, ou agissent à nouveau."""
        frame = self.doc.getCurrentController().getFrame()
        if refused and self._no_command is None:
            self._no_command = _NoCommand(frame)
            frame.registerDispatchProviderInterceptor(self._no_command)
        elif not refused and self._no_command is not None:
            gate, self._no_command = self._no_command, None
            frame.releaseDispatchProviderInterceptor(gate)
            gate.closed = False

    def _hold_lock(self):
        """Recoupe ce que Calc a rallumé de lui-même (il rallume ses fenêtres en
        enregistrant la copie de sauvegarde). Appelé chaque fois que la mise à
        jour rend la main à l'écran : aucun clic ne passe entre les deux."""
        try:
            # Sans regarder leur état : Calc rallume aussi des fenêtres plus
            # profondes (la grille), que couper la fenêtre mère recoupe avec elle.
            for window in self._locked:
                window.setEnable(False)
            if self.embedded:
                # Les autres onglets du volet (Styles, Propriétés) agissent sur
                # le classeur sans passer par ses commandes.
                deck.keep_front(self.doc)
        except Exception as exc:
            self.session.log(f"[astro] verrou à reposer : {type(exc).__name__}")

    def _to_lock(self):
        """Les fenêtres à couper. La barre latérale vit dans la fenêtre du
        document, et une fenêtre coupée rend sourdes toutes celles qu'elle
        contient : couper le document entier rendrait « Arrêter » sourd. Dans
        l'onglet, ce sont donc ses voisines (grille, barre de formule) qui sont
        coupées ; les menus de Calc restent actifs."""
        frame = self.doc.getCurrentController().getFrame()
        if not self.embedded:
            return (frame.getContainerWindow(),)
        component = frame.getComponentWindow()
        beside = windows_beside(component, self.form.window)
        if beside is None:
            self.session.log("[astro] verrou : onglet non reconnu, fenêtre entière coupée ("
                             + _why_unknown(component, self.form.window) + ")")
            return (component,)
        return tuple(beside)

    # -- assistance -------------------------------------------------------------
    def diagnostic(self):
        return astro_run.diagnostic(self.outcome, self.state(), self.session.shell.versions(),
                                    session=self.agent())

    def copy_diagnostic(self):
        if self.running:
            return
        try:
            copy_text(self.session.shell, self.diagnostic())
            self.note = ("Diagnostic copié : collez-le (Ctrl+V) dans un courriel à votre "
                         "support. Il ne contient rien de votre tableau.")
        except Exception as exc:
            self.session.log(f"[astro] presse-papiers : {type(exc).__name__}")
            self.note = "Le diagnostic n'a pas pu être copié : dictez le code au téléphone."
        self.render()

    def close(self):
        if self.running:
            # Fermer maintenant laisserait la fenêtre du classeur verrouillée.
            self.progress("La mise à jour est en cours : attendez sa fin pour fermer ce volet.")
            return
        self.forget()
        try:
            self.form.dialog.setVisible(False)
            self.form.dialog.dispose()
        except Exception:
            pass

    def forget(self):
        """Le parcours quitte l'écran : la session ne le rend plus."""
        if self.session.panels.get(id(self.doc)) is self:
            del self.session.panels[id(self.doc)]


def open_panel(shell, doc):
    """Commande « Synchroniser avec Astro » : ouvre l'onglet du classeur dans le
    volet latéral ; à défaut, la fenêtre du parcours, ou la ramène devant."""
    session = get_session(shell)
    deck.sync(shell, True)
    volet = deck.show(doc)
    if volet is not None and volet.panel is not None:
        return volet.panel
    panel = session.panels.get(id(doc))
    if panel is None:
        panel = Panel(session, doc)
    else:
        panel.render()
        panel.bring_to_front()
    return panel

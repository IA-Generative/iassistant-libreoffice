"""Onglet « Éloignement » du volet latéral de Writer : sa présence et son ouverture.

L'onglet est déclaré dans oxt/Sidebar.xcu sans contexte : LibreOffice ne le
montre à personne. `sync_deck` lui donne son contexte quand le Device
Management allume Éloignement, et le lui retire quand il l'éteint. LibreOffice
lit cette liste à la création de chaque fenêtre : le changement vaut pour les
fenêtres ouvertes ensuite, celles déjà ouvertes gardent les boîtes de dialogue.

Ce module ne connaît ni les écrans ni la session : `ui/eloignement.py` s'en
sert pour décider entre le volet et ses boîtes, `ui/eloignement_volet.py` y
inscrit les volets ouverts.
"""

import uno

try:
    from com.sun.star.beans import PropertyValue
except ImportError:  # hors LibreOffice (tests)
    PropertyValue = None

DECK = "MiraiEloignementDeck"
PANEL = "MiraiEloignementPanel"
VISIBLE = ("WriterVariants, any, visible",)

_ROOT = "/org.openoffice.Office.UI.Sidebar/Content/"
_NODES = (f"DeckList/{DECK}", f"PanelList/{PANEL}")
_PROVIDER = "com.sun.star.configuration.ConfigurationProvider"
_UPDATE = "com.sun.star.configuration.ConfigurationUpdateAccess"

_written = [None]   # dernier état écrit dans ce processus : une écriture par bascule
volets = []         # volets ouverts, un par fenêtre de document


def sync_deck(shell, enabled):
    """Autorise ou retire l'onglet selon l'interrupteur. Thread principal.
    Rend vrai si la configuration a été relue (première fois ou bascule)."""
    enabled = bool(enabled)
    if _written[0] is enabled or PropertyValue is None:
        return False
    ctx = shell.uno_ctx
    provider = ctx.getServiceManager().createInstanceWithContext(_PROVIDER, ctx)
    wanted = VISIBLE if enabled else ()
    for node in _NODES:
        path = PropertyValue()
        path.Name, path.Value = "nodepath", _ROOT + node
        access = provider.createInstanceWithArguments(_UPDATE, (path,))
        if tuple(access.getPropertyValue("ContextList") or ()) != wanted:
            # Un tuple Python n'est pas reconnu comme séquence de chaînes.
            uno.invoke(access, "setPropertyValue",
                       ("ContextList", uno.Any("[]string", wanted)))
            access.commitChanges()
    _written[0] = enabled
    return True


def volet_of(model):
    """Le volet ouvert dans la fenêtre de ce document, ou None. Deux mandataires
    UNO du même document sont égaux sans être le même objet Python."""
    for volet in volets:
        try:
            if volet.doc == model:
                return volet
        except Exception:
            continue
    return None


def show_deck(model):
    """Ouvre l'onglet dans la fenêtre du document et le met à jour.

    Rend faux si cette fenêtre ne l'a pas (créée avant que l'onglet soit
    autorisé, ou autre module que Writer) : l'appelant garde ses boîtes."""
    try:
        sidebar = model.getCurrentController().getSidebar()
        decks = sidebar.getDecks()
        if not decks.hasByName(DECK):
            return False
        sidebar.setVisible(True)
        tab = decks.getByName(DECK)
        if not tab.isActive():
            tab.activate(True)      # sur un onglet déjà ouvert, `activate` le referme
    except Exception:
        return False
    volet = volet_of(model)
    if volet is not None:
        volet.rebuild()
    return True


def rebuild_all():
    """Remet à jour chaque onglet ouvert. Thread principal."""
    for volet in list(volets):
        try:
            volet.rebuild()
        except Exception:
            continue

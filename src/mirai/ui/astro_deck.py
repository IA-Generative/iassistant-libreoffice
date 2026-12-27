"""Onglet « Astro » du volet latéral de Calc : sa présence et son ouverture.

L'onglet est déclaré dans oxt/Sidebar.xcu sans contexte : LibreOffice ne le
montre à personne. `sync` lui donne son contexte quand l'interrupteur
`astro_synchro` s'allume, et le lui retire quand il s'éteint. LibreOffice lit
cette liste à la création de chaque fenêtre : le changement vaut pour les
classeurs ouverts ensuite, ceux déjà ouverts gardent la fenêtre flottante.

Ce module ne connaît pas l'écran : `ui/astro.py` s'en sert pour choisir entre
l'onglet et la fenêtre, `ui/astro_volet.py` y inscrit les onglets ouverts.
"""

import uno

try:
    from com.sun.star.beans import PropertyValue
except ImportError:  # hors LibreOffice (tests)
    PropertyValue = None

DECK = "MiraiAstroDeck"
PANEL = "MiraiAstroPanel"
VISIBLE = ("Calc, any, visible",)

_ROOT = "/org.openoffice.Office.UI.Sidebar/Content/"
_NODES = (f"DeckList/{DECK}", f"PanelList/{PANEL}")
_PROVIDER = "com.sun.star.configuration.ConfigurationProvider"
_UPDATE = "com.sun.star.configuration.ConfigurationUpdateAccess"

_written = [None]   # dernier état écrit dans ce processus : une écriture par bascule
_shell = [None]     # la coquille, pour un onglet que LibreOffice crée sans passer par le menu
volets = []         # onglets ouverts, un par fenêtre de classeur


def shell():
    return _shell[0]


def sync(shell_, enabled):
    """Autorise ou retire l'onglet selon l'interrupteur (`None` : le DM n'a pas
    encore répondu, rien ne bouge). Thread principal. Vrai si le registre a été relu."""
    if enabled is None:
        return False
    enabled = bool(enabled)
    if enabled:
        _shell[0] = shell_
    if _written[0] is enabled or PropertyValue is None:
        return False
    ctx = shell_.uno_ctx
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
    rebuild_all()
    return True


def volet_of(model):
    """L'onglet ouvert dans la fenêtre de ce classeur, ou None. Deux mandataires
    UNO du même document sont égaux sans être le même objet Python."""
    for volet in volets:
        try:
            if volet.doc == model:
                return volet
        except Exception:
            continue
    return None


def show(model):
    """Ouvre l'onglet dans la fenêtre du classeur et rend son volet.

    Rend None si cette fenêtre ne l'a pas (créée avant que l'onglet soit
    autorisé) : l'appelant garde la fenêtre flottante."""
    try:
        sidebar = model.getCurrentController().getSidebar()
        decks = sidebar.getDecks()
        if not decks.hasByName(DECK):
            return None
        sidebar.setVisible(True)
        tab = decks.getByName(DECK)
        if not tab.isActive():
            tab.activate(True)      # sur un onglet déjà ouvert, `activate` le referme
    except Exception:
        return None
    volet = volet_of(model)
    if volet is not None:
        volet.rebuild()
    return volet


def keep_front(model):
    """Ramène l'onglet devant si l'agent en a ouvert un autre. Thread principal."""
    tab = model.getCurrentController().getSidebar().getDecks().getByName(DECK)
    if not tab.isActive():
        tab.activate(True)


def rebuild_all():
    """Remet à jour chaque onglet ouvert. Thread principal."""
    for volet in list(volets):
        try:
            volet.rebuild()
        except Exception:
            continue


def reset_for_tests():
    _written[0] = _shell[0] = None
    del volets[:]

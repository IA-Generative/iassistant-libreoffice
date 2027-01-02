"""Onglet « Astro » du volet latéral de Calc.

LibreOffice crée un `SidebarPanel` par fenêtre de classeur, par la fabrique
déclarée dans oxt/Factories.xcu. Le panneau héberge un `Volet`, qui pose dans
la fenêtre du volet latéral le même parcours que la fenêtre flottante
(`Panel` de ui/astro.py) : l'onglet reste accroché au classeur, à droite, et
disparaît avec lui.
"""

from . import astro, dsfr
from . import astro_deck as deck
from . import eloignement_volet as base

FACTORY = "fr.gouv.interieur.mirai.AstroPanelFactory"
# Sur un écran bas, le volet latéral ajoute une barre de défilement : elle ne doit
# pas mordre sur le bord droit des boutons.
SCROLLBAR = 20


class Volet:
    """Le contenu de l'onglet dans une fenêtre de classeur."""

    stretches = False       # le parcours a la hauteur de ses textes

    def __init__(self, uno_ctx, frame, parent, on_resized=None):
        self.parent = parent
        self.on_resized = on_resized or (lambda: None)
        self.doc = frame.getController().getModel()
        self.window = base.make_container(uno_ctx, parent)
        self.form = self.panel = None
        self.height = astro.Panel.HEIGHT
        self.disposed = False
        deck.volets.append(self)
        self.rebuild()

    def rebuild(self):
        """Pose le parcours, ou le met à jour s'il est déjà là. Sans coquille
        (LibreOffice crée parfois l'onglet avant la fin du démarrage de
        l'extension), l'onglet reste vide : `deck.sync` rappelle `rebuild`."""
        shell = deck.shell()
        if shell is None or self.disposed:
            return
        if self.panel is not None:
            self.panel.render()
            return
        session = astro.get_session(shell)
        self.form = base.PanelForm(session, self.window.getPeer())
        self.panel = astro.Panel(session, self.doc, self.form)
        self.form.flush()
        self.panel.on_height = self._grown
        self.panel.settle()     # le dernier contrôle vient d'entrer : tous se mesurent
        self._grown()

    def _grown(self):
        """Le parcours a changé de hauteur : l'onglet, puis le volet latéral, suivent."""
        self.height = self.panel.height
        self.fit()
        self.on_resized()

    def fit(self):
        """La fenêtre occupe la largeur que le volet latéral donne."""
        if self.disposed:
            return
        try:
            width = max(self.parent.getPosSize().Width, astro.Panel.WIDTH)
            self.window.setPosSize(0, 0, width, self.height, dsfr.POSSIZE)
            if self.form is not None:
                self.form.window.setPosSize(0, 0, width, self.height, dsfr.POSSIZE)
        except Exception:
            pass

    def dispose(self):
        self.disposed = True
        if self in deck.volets:
            deck.volets.remove(self)
        if self.panel is not None:
            self.panel.forget()
        if self.form is not None:
            self.form.dispose()
        self.form = self.panel = None
        try:
            self.window.dispose()
        except Exception:
            pass


class SidebarPanel(base.SidebarPanel):
    """Le panneau que le volet latéral affiche : une fenêtre, et sa hauteur."""

    def __init__(self, uno_ctx, url, args):
        self.ResourceURL, self.Type = url, base.TOOLPANEL
        self.Frame = args.get("Frame")
        self.sidebar = args.get("Sidebar")
        self.volet = Volet(uno_ctx, self.Frame, args["ParentWindow"], self._resized)
        self.Window = self.volet.window

    def getMinimalWidth(self):
        return astro.Panel.WIDTH + SCROLLBAR


class PanelFactory(base.PanelFactory):
    def createUIElement(self, url, args):
        return SidebarPanel(self.ctx, url, {a.Name: a.Value for a in args})

    def getImplementationName(self):
        return FACTORY

    def supportsService(self, name):
        return name == FACTORY

    def getSupportedServiceNames(self):
        return (FACTORY,)

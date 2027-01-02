"""Doublures de la synchro Astro : un classeur en mémoire aux gestes que la
macro vendue demande, le registre des menus, le registre des extensions."""

import contextlib
from types import SimpleNamespace

from tests.stubs.fake_shell import FakeShell

SPREADSHEET = "com.sun.star.sheet.SpreadsheetDocument"


class AstroShell(FakeShell):
    """FakeShell avec les interrupteurs et le contexte UNO que la synchro lit."""

    def __init__(self, config=None, features=None, extensions=(), menu=None):
        super().__init__(config)
        self.features = features
        self.menu = menu if menu is not None else FakeMenuRegistry()
        self.uno_ctx = FakeContext(self.menu, extensions)

    def feature_state(self, name):
        if self.features is None:
            return None
        return self.features.get(name) is True

    def feature_enabled(self, name):
        return self.feature_state(name) is True


class FakeSheet:
    """Une feuille : des cellules par (rang, colonne), rangs comptés de 1."""

    def __init__(self):
        self.cells = {}

    def rangee(self, rang, largeur):
        return [self.cells.get((rang, colonne)) for colonne in range(largeur)]

    def ecrire(self, rang, colonne, valeur):
        self.cells[(rang, colonne)] = valeur

    def protegee(self):
        return False

    def masquer_valeur(self, rang, colonne):
        pass

    def elargir(self, colonne, caracteres):
        pass

    def colorer(self, rang, colonne, rvb):
        pass

    def presenter(self, rang, colonne, *, gras=False, a_la_ligne=False):
        pass

    visible = True

    def montrer(self, visible):
        self.visible = visible


class FakeWorkbook:
    """Un classeur : ses feuilles par leur nom."""

    def __init__(self):
        self.sheets = {}

    def feuilles(self):
        return list(self.sheets)

    def feuille(self, nom):
        return self.sheets.get(nom)

    def creer_feuille(self, nom, position=None):
        self.sheets[nom] = FakeSheet()
        return self.sheets[nom]

    def en_lecture_seule(self):
        return False

    @contextlib.contextmanager
    def annulation(self, _titre):
        yield


class FakeSpreadsheet:
    """Le document que le menu remet : un tableur sans onglet « Astro »."""

    def supportsService(self, name):
        return name == SPREADSHEET

    def getSheets(self):
        return SimpleNamespace(hasByName=lambda _name: False)


class FakeMenuNode:
    def __init__(self):
        self.values = {}

    def setPropertyValue(self, name, value):
        self.values[name] = value


class FakeMenuRegistry:
    """Le sous-menu MIrAI dans le registre de LibreOffice (Addons)."""

    def __init__(self, entries=None):
        self.entries = dict(entries or {})
        self.opened = []        # chemins ouverts en écriture
        self.commits = 0

    def hasByName(self, name):
        return name in self.entries

    def createInstance(self):
        return FakeMenuNode()

    def insertByName(self, name, node):
        self.entries[name] = node

    def removeByName(self, name):
        del self.entries[name]

    def commitChanges(self):
        self.commits += 1


class _Services:
    def __init__(self, menu, extensions):
        self._menu = menu
        self._extensions = extensions

    def createInstanceWithContext(self, name, _ctx):
        if name == "com.sun.star.configuration.ConfigurationProvider":
            return self
        raise RuntimeError(name)

    def createInstanceWithArguments(self, _name, arguments):
        self._menu.opened.append(arguments[0].Value)
        return self._menu


class FakeContext:
    def __init__(self, menu, extensions):
        self._services = _Services(menu, extensions)

    def getServiceManager(self):
        return self._services

    def getValueByName(self, name):
        # Le registre des extensions est un singleton : LibreOffice ne le rend que par ce nom.
        if name == "/singletons/com.sun.star.deployment.PackageInformationProvider":
            return SimpleNamespace(getExtensionList=lambda: tuple(self._services._extensions))
        return None

"""Synchro du tableau de suivi avec Astro, dans Calc : ce qui la branche au plug-in.

La synchro elle-même est la macro vendue (`vendor/astro_synchro.py`, copiée
telle quelle d'astree-tr-dn), jouée par `core/astro_run.py` et montrée par le
volet `ui/astro.py`. Ce module tient l'interrupteur du Device Management,
l'entrée de menu qui n'existe que quand il est allumé, l'adresse par défaut que
le DM fournit, et il refuse d'ouvrir le volet à côté de l'extension autonome de
la même macro.
"""

import re

from ..i18n import t as _t
from ..vendor import astro_synchro as vendor

try:
    from com.sun.star.beans import PropertyValue
except ImportError:  # hors LibreOffice (tests)
    PropertyValue = None

FEATURE = "astro_synchro"
# L'extension autonome de la même macro (postes sans MIrAI).
STANDALONE_EXTENSION = "fr.astree.synchro-suivi"
SPREADSHEET = "com.sun.star.sheet.SpreadsheetDocument"
EXTENSION_REGISTRY = "/singletons/com.sun.star.deployment.PackageInformationProvider"
# Mémoire du poste : l'entrée de menu a été posée dans le registre.
MENU_FLAG = "astro_synchro_menu"
MENU_PATH = ("/org.openoffice.Office.Addons/AddonUI/OfficeMenuBar/"
             "fr.gouv.interieur.mirai.menubar/Submenu")
# Un nom libre à côté de ceux d'oxt/Addons.xcu (M1 à M5, M35).
MENU_NODE = "M36"
MENU_COMMAND = "service:fr.gouv.interieur.mirai.do?AstroSynchro&src=menu"
# La règle de la macro pour l'adresse saisie en B4.
_ADDRESS = re.compile(r"https?://")


def refusal(shell, model):
    """Ce qui empêche d'ouvrir le volet « Astro » sur ce document : la phrase à
    montrer à l'agent, "" quand il n'y a rien à dire (interrupteur éteint), ou
    `None` si rien ne s'y oppose."""
    if not shell.feature_enabled(FEATURE):
        shell.log("[astro] commande ignorée : interrupteur éteint")
        return ""
    if not _is_spreadsheet(model):
        return _t("astro.need_spreadsheet")
    if standalone_installed(shell):
        shell.log("[astro] extension autonome installée : volet refusé")
        return _t("astro.standalone_installed")
    return None


def _is_spreadsheet(model):
    try:
        return bool(model.supportsService(SPREADSHEET))
    except Exception:
        return False


def default_address(shell):
    """L'adresse d'Astro que le DM fournit (`astro_url`), ou "" : aucune n'est
    écrite dans le paquet, le dépôt est public."""
    value = shell.get_config("astro_url", "")
    if not isinstance(value, str):
        return ""
    value = value.strip().rstrip("/")
    return value if _ADDRESS.match(value) else ""


def prefill_address(workbook, address):
    """Écrit l'adresse par défaut en B4 de l'onglet « Astro » si l'agent n'y a
    rien saisi. Vrai si elle a été écrite."""
    if not address:
        return False
    sheet = workbook.feuille(vendor.REGLAGES)
    if sheet is None:
        return False
    row, column = vendor.ADRESSE
    if sheet.rangee(row, column + 1)[column] not in (None, ""):
        return False
    sheet.ecrire(row, column, address)
    return True


def standalone_installed(shell):
    """Vrai si l'extension autonome de la macro est installée sur le poste :
    deux menus tiendraient alors le même tableau, avec deux versions du code."""
    try:
        # Un singleton, pas un service : le gestionnaire de services ne le crée pas.
        provider = shell.uno_ctx.getValueByName(EXTENSION_REGISTRY)
        return any(str(pair[0]) == STANDALONE_EXTENSION
                   for pair in provider.getExtensionList() or ())
    except Exception as exc:
        shell.log(f"[astro] registre des extensions illisible : {type(exc).__name__}")
        return False


_posed = [False]    # l'entrée a été vue ou posée dans le registre depuis le lancement


def sync_menu(shell):
    """Met l'entrée « Synchroniser avec Astro » du menu MIrAI de Calc en accord
    avec l'interrupteur. Vrai si le registre a changé.

    Déclarée dans Addons.xcu, l'entrée serait visible de tous, interrupteur
    éteint compris : elle est donc posée dans le registre de LibreOffice à
    l'exécution, et retirée quand l'interrupteur s'éteint. Tant que le DM n'a
    pas répondu, rien ne bouge. Thread principal seulement.

    Interrupteur allumé, le registre est relu une fois par lancement : le
    remplacement de l'extension par une mise à jour en retire l'entrée, et la
    mémoire du poste dirait encore qu'elle y est."""
    state = shell.feature_state(FEATURE)
    shown = bool(shell.get_config(MENU_FLAG, False))
    if state is None or PropertyValue is None:
        return False
    if (state and _posed[0]) or (not state and not shown):
        return False
    menu = _menu_registry(shell.uno_ctx)
    present = bool(menu.hasByName(MENU_NODE))
    if state and not present:
        menu.insertByName(MENU_NODE, _menu_entry(menu))
    elif not state and present:
        menu.removeByName(MENU_NODE)
    if state != present:
        menu.commitChanges()
    _posed[0] = state
    if state != shown:
        shell.set_config(MENU_FLAG, state)
    return state != present


def _menu_registry(ctx):
    provider = ctx.getServiceManager().createInstanceWithContext(
        "com.sun.star.configuration.ConfigurationProvider", ctx)
    path = PropertyValue()
    path.Name = "nodepath"
    path.Value = MENU_PATH
    return provider.createInstanceWithArguments(
        "com.sun.star.configuration.ConfigurationUpdateAccess", (path,))


def _menu_entry(menu):
    entry = menu.createInstance()
    entry.setPropertyValue("Title", _t("addon.astro_synchro"))
    entry.setPropertyValue("URL", MENU_COMMAND)
    entry.setPropertyValue("Target", "_self")
    entry.setPropertyValue("Context", SPREADSHEET)
    return entry

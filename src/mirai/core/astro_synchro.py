"""Synchro du tableau de suivi avec Astro, dans Calc.

La synchro elle-même est la macro vendue (`vendor/astro_synchro.py`, copiée
telle quelle d'astree-tr-dn) : ce module ne fait que la brancher au plug-in.
Il tient l'interrupteur du Device Management, l'entrée de menu qui n'existe
que quand il est allumé, l'adresse par défaut que le DM fournit, et il refuse
de tourner à côté de l'extension autonome de la même macro.

La macro lit Astro et écrit le tableau dans le fil qui l'appelle : `run` ne
s'appelle que sur le thread principal (ses accès UNO l'exigent), et Calc ne
répond pas tant qu'elle n'a pas fini. Ni le jeton ni une valeur de cellule ne
sont journalisés : une erreur ne laisse que son nom.
"""

import re
import time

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


def run(shell, model):
    """Commande « Synchroniser avec Astro ». Rend le message à montrer à
    l'agent quand la synchro n'a pas pu partir, `None` sinon : la macro dit
    elle-même son résultat (onglet « Astro », boîte de message)."""
    if not shell.feature_enabled(FEATURE):
        shell.log("[astro] commande ignorée : interrupteur éteint")
        return None
    if not _is_spreadsheet(model):
        return _t("astro.need_spreadsheet")
    if standalone_installed(shell):
        shell.log("[astro] extension autonome installée : synchro refusée")
        return _t("astro.standalone_installed")
    started = time.monotonic()
    message, status = None, "done"
    try:
        _synchronize(shell, model)
    except Exception as exc:
        # Le texte d'une erreur peut citer une cellule : son nom seul.
        status = type(exc).__name__
        shell.log(f"[astro] ÉCHEC : {status}")
        message = _t("astro.failed", error=status)
    shell.telemetry("AstroSynchro", {
        "astro.duration_ms": int((time.monotonic() - started) * 1000),
        "astro.status": status,
    })
    return message


def _synchronize(shell, model):
    address = default_address(shell)
    workbook = vendor.ClasseurUno(model)
    # Avant : la macro lit B4. Après : elle vient peut-être de créer l'onglet.
    prefill_address(workbook, address)
    vendor.synchroniser(model)
    prefill_address(workbook, address)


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


def sync_menu(shell):
    """Met l'entrée « Synchroniser avec Astro » du menu MIrAI de Calc en accord
    avec l'interrupteur. Vrai si le registre a changé.

    Déclarée dans Addons.xcu, l'entrée serait visible de tous, interrupteur
    éteint compris : elle est donc posée dans le registre de LibreOffice à
    l'exécution, et retirée quand l'interrupteur s'éteint. Tant que le DM n'a
    pas répondu, rien ne bouge. Thread principal seulement."""
    state = shell.feature_state(FEATURE)
    shown = bool(shell.get_config(MENU_FLAG, False))
    if state is None or state == shown or PropertyValue is None:
        return False
    menu = _menu_registry(shell.uno_ctx)
    present = bool(menu.hasByName(MENU_NODE))
    if state and not present:
        menu.insertByName(MENU_NODE, _menu_entry(menu))
    elif not state and present:
        menu.removeByName(MENU_NODE)
    if state != present:
        menu.commitChanges()
    shell.set_config(MENU_FLAG, state)
    return True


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

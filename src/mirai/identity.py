"""Identité de l'extension, lue dans le description.xml du paquet installé.

Le Device Management peut servir le même paquet sous un autre objet de son
catalogue : il réécrit alors l'identifiant dans description.xml et dans les .xcu,
jamais dans le code. Tout ce qui doit être propre à une extension installée (noms
des services UNO, dossier de données, entrée du trousseau) en dérive donc ici.

Bibliothèque standard seulement : importé au chargement par la coquille et par
l'add-in Calc.
"""
import os
import re

DEFAULT_IDENTIFIER = "fr.gouv.interieur.mirai"

_IDENTIFIER_RE = re.compile(r"<identifier\s+value=\"([A-Za-z0-9][A-Za-z0-9._-]{0,63})\"")
# src/mirai/identity.py → racine du paquet, où se trouve description.xml.
_PACKAGE_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def read_identifier(package_root):
    """Identifiant déclaré par description.xml, ou l'identifiant par défaut s'il est illisible."""
    try:
        with open(os.path.join(package_root, "description.xml"), encoding="utf-8") as fh:
            match = _IDENTIFIER_RE.search(fh.read())
    except OSError:
        return DEFAULT_IDENTIFIER
    return match.group(1) if match else DEFAULT_IDENTIFIER


def storage_suffix(identifier):
    """« » pour l'extension générale, « -<variante> » sinon (fr.gouv.interieur.mirai.eloignement → -eloignement).

    Les données de l'extension générale gardent leurs noms historiques : une mise à
    jour ne doit rien déplacer.
    """
    if identifier == DEFAULT_IDENTIFIER:
        return ""
    prefix = DEFAULT_IDENTIFIER + "."
    variant = identifier[len(prefix):] if identifier.startswith(prefix) else identifier
    return "-" + (re.sub(r"[^A-Za-z0-9]+", "-", variant).strip("-") or "variante")


IDENTIFIER = read_identifier(_PACKAGE_ROOT)
STORAGE_SUFFIX = storage_suffix(IDENTIFIER)


def implementation_name(name):
    """Nom d'un service UNO de l'extension, tel que les .xcu le déclarent."""
    return f"{IDENTIFIER}.{name}"

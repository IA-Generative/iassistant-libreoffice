"""Dossiers récents de l'onglet Éloignement.

Deux sources : ce qu'Éloignement rend sans texte cherché (les dossiers ouverts
aux actes de la préfecture, et ceux que l'agent y a créés), et les dossiers
pour lesquels l'agent a produit un acte depuis ce poste. De ces derniers, le
poste ne garde que le numéro : identité et statut viennent d'Éloignement à
chaque affichage.
"""

import json
import os
import threading

from . import outbox as outbox_mod

FILE = "recents.json"
KEPT = 5            # numéros gardés par préfecture : autant de relectures au plus
_writing = threading.Lock()     # deux actes produits en même temps : aucun numéro perdu
SHOWN = 20          # lignes de la liste
MARK = "traite_par_agent"


def _number(value):
    return "" if value is None else str(value).strip()


def _load(root):
    try:
        with open(os.path.join(root, FILE), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def handled(root, prefecture):
    """Numéros des dossiers traités depuis ce poste, du plus récent au plus ancien."""
    ids = _load(root).get(str(prefecture or ""))
    return [str(i) for i in ids if str(i).strip()][:KEPT] if isinstance(ids, list) else []


def remember(root, prefecture, dossier_id):
    """Note qu'un acte vient d'être produit pour ce dossier."""
    dossier_id = _number(dossier_id)
    if not dossier_id:
        return
    key = str(prefecture or "")
    with _writing:
        data = _load(root)
        data[key] = ([dossier_id] + [i for i in handled(root, key) if i != dossier_id])[:KEPT]
        try:
            outbox_mod.atomic_write(os.path.join(root, FILE), json.dumps(data).encode("utf-8"))
        except OSError:
            pass


def merged(handled_here, mine, others, limit=SHOWN):
    """Une seule liste, sans doublon : les dossiers traités depuis ce poste,
    puis ceux que l'agent a créés, puis les autres. Les deux premiers groupes
    portent la marque `traite_par_agent`."""
    out, seen = [], set()
    for group, marked in ((handled_here, True), (mine, True), (others, False)):
        for dossier in group:
            key = _number(dossier.get("id"))
            if not key or key in seen:
                continue
            seen.add(key)
            out.append({**dossier, MARK: True} if marked else dict(dossier))
    return out[:limit]

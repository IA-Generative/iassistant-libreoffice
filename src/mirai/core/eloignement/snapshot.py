"""Actualiser un acte généré par Éloignement, qui ne porte aucune marque de balise.

À l'ouverture de l'acte, les valeurs du dossier telles qu'Éloignement les a
insérées sont gardées dans une propriété du document (`PROPERTY`). Pour
actualiser, l'ancienne valeur est cherchée dans le texte et ne compte que là
où rien n'y est collé (lettre, chiffre, trait d'union, apostrophe, souligné) :
« Karim » est remplacé dans « Prénom : Karim », pas dans « Karimou ». Une
valeur qu'on ne retrouve plus a été retouchée à la main : elle n'est pas
remplacée. C'est la règle du complément Word.

Une balise sans valeur à la génération est gardée vide dans l'instantané :
quand le dossier lui donne enfin une valeur, « Actualiser » la propose. Elle
est écrite là où le texte `<balise>` est resté ; ailleurs rien ne dit où elle
va (un accord « » devenu « e »), elle est signalée et l'agent la reporte.

Les fonctions qui touchent au document sont à appeler sur le thread principal.
"""

import json
import re

from . import fill

PROPERTY = "MirAI.Eloignement.Valeurs"
_REMOVEABLE = 128          # com.sun.star.beans.PropertyAttribute.REMOVEABLE
_EDGE = r"\p{L}\p{N}_'’\-"
_ICU_SPECIAL = re.compile(r"([\\.^$|?*+()\[\]{}/-])")


def bounded_pattern(value):
    """Expression régulière (ICU, celle de la recherche LibreOffice) qui trouve
    `value` telle quelle, sans rien de collé avant ni après."""
    literal = _ICU_SPECIAL.sub(r"\\\1", value)
    return f"(?<![{_EDGE}]){literal}(?![{_EDGE}])"


def as_snapshot(values):
    """{balise: texte inséré}, "" pour une balise sans valeur."""
    return {str(name): fill.as_text(value).strip()
            for name, value in (values or {}).items() if fill.balise_name(str(name))}


def _searched(balise, old):
    """Ce qu'on cherche dans le document : l'ancienne valeur, ou la balise
    restée telle quelle quand il n'y en avait pas."""
    return old or f"<{balise}>"


def text_plan(snapshot, values, occurrences):
    """Écarts entre l'instantané et le dossier.

    `occurrences` : {balise: nombre d'endroits où l'ancienne valeur (ou la
    balise restée vide) est retrouvée}. Zéro : retouchée à la main, ou sans
    emplacement connu ; signalée mais non remplacée."""
    changes = []
    for balise, old in snapshot.items():
        if balise not in values:
            continue
        new = fill.as_text(values[balise])
        if new == old:
            continue
        changes.append(fill.Change(balise, "", old, new, occurrences.get(balise, 0) == 0))
    return changes


# -- document ---------------------------------------------------------------------

def _props(model):
    return model.getDocumentProperties().getUserDefinedProperties()


def read_snapshot(model):
    try:
        props = _props(model)
        if not props.getPropertySetInfo().hasPropertyByName(PROPERTY):
            return {}
        data = json.loads(str(props.getPropertyValue(PROPERTY) or "{}"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


def write_snapshot(model, snapshot):
    """Le document devient modifié."""
    props = _props(model)
    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    if props.getPropertySetInfo().hasPropertyByName(PROPERTY):
        props.setPropertyValue(PROPERTY, raw)
    else:
        props.addProperty(PROPERTY, _REMOVEABLE, raw)


def _find_all(model, value):
    descriptor = model.createSearchDescriptor()
    descriptor.SearchString = bounded_pattern(value)
    descriptor.SearchRegularExpression = True
    descriptor.SearchCaseSensitive = True
    found = model.findAll(descriptor)
    return [found.getByIndex(i) for i in range(found.getCount())] if found else []


def count_occurrences(model, snapshot):
    return {balise: len(_find_all(model, _searched(balise, old)))
            for balise, old in snapshot.items()}


def apply_text_changes(model, changes):
    """Remplace chaque occurrence bornée de l'ancienne valeur, en un seul
    Ctrl+Z, et met l'instantané à jour. Rend le nombre de passages écrits."""
    if not changes:
        return 0
    snapshot = read_snapshot(model)
    undo = model.getUndoManager()
    undo.enterUndoContext(fill.UNDO_LABEL)
    written = 0
    try:
        for change in changes:
            ranges = _find_all(model, _searched(change.balise, change.current))
            for found in ranges:
                found.setString(change.new)
            if ranges:
                written += len(ranges)
                snapshot[change.balise] = change.new
        write_snapshot(model, snapshot)
    finally:
        undo.leaveUndoContext()
    return written

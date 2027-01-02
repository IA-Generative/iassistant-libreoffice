# FICHIER VENDU : ne pas le modifier ici.
#
# Copie à l'identique de macros/libreoffice/astro_synchro.py du dépôt astree-tr-dn, où vivent
# sa source et les tests de ses parties pures (fusion, déroulé, correspondance, sûreté). On le
# corrige là-bas, on le recopie ici, jamais l'inverse. Tout ce qui suit la ligne « début de la
# copie » est la source, octet pour octet : tests/unit/core/test_astro_synchro_vendor.py le
# vérifie.
#
# Source : astree-tr-dn, commit 906d0f8c324875b4531501c1bc567eb6bf65aa5c
# sha256 de la source : 2482ad1079ec99609cfed9cfafc5f40f902e916056bf7b5d806f2789cee2eea0
#
# Le plug-in ne l'appelle que par core/astro_synchro.py, core/astro_run.py et
# core/astro_agent.py.
# --- début de la copie ---
"""PROTOTYPE (17/12/2026) : synchroniser le tableau de suivi avec Astro, dans LibreOffice Calc.

Un seul fichier, à déposer dans ``Scripts/python`` du profil (voir README.md), en quatre parties :

1. la fusion d'une ligne reçue et le déroulé d'une synchro : le portage de ``commun/fusion.js``,
   fonction par fonction, sans tableur ni réseau (sections 3 et 4 de ``macros/CONTRAT.md``) ;
2. les trois lectures d'Astro par ``urllib`` (section 1) ;
3. le tableur : ce que la synchro demande au classeur (onglet « Astro », colonnes, lignes,
   couleurs, liens), écrit contre quelques gestes simples d'une feuille, puis ces gestes pour
   Calc (UNO) ;
4. ``synchroniser``, la macro que l'agent lance.

Rien n'importe ``uno`` au chargement : les parties 1 à 3 s'importent et se testent avec un Python
ordinaire. Ni le jeton ni la valeur d'une cellule ne sont jamais journalisés, ni repris dans un
message.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import http.client
import json
import math
import re
import secrets
import ssl
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Any

# ---------------------------------------------------------------------------------------------
# 1. La fusion (portage de commun/fusion.js)
# ---------------------------------------------------------------------------------------------

CHANGEMENT = "Astro · changement"
MEMOIRE = "Astro · mémoire"
JAUNE = (255, 242, 204)
ORANGE = (252, 228, 214)
# Les marques qu'Astro pose à la fin d'une valeur : 🤖 (lue par IA) et ⚠️ (à vérifier), ce
# dernier avec ou sans son sélecteur de variante.
MARQUES = re.compile("\U0001f916|\u26a0\ufe0f?")
# Les espaces sont nommés un par un (insécables compris), comme dans fusion.js : « \s » ne dit
# pas la même chose en JavaScript, en Python et en VBA.
ESPACES = re.compile("[ \t\r\n\u00a0\u202f]+")
# Un nombre et son texte sont égaux, mais « 0123 » n'est pas le texte de 123 : un zéro en tête
# garde le texte tel quel (un n° de dossier, un code postal).
NOMBRE = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")
DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})")
RANG = re.compile(r"0|[1-9][0-9]*")
HORS_FUSION = "date d'enregistrement"
JOUR_ZERO = datetime.date(1899, 12, 30)

RECONSTRUIT = (
    "Astro a été reconstruit : vider B10 à B12 pour repartir, les lignes du tableau restent."
)


def est_nombre(valeur) -> bool:
    """Un nombre, au sens de JavaScript : ``True`` n'en est pas un."""
    return isinstance(valeur, (int, float)) and not isinstance(valeur, bool)


def texte_de(valeur) -> str:
    """Le texte d'une valeur tel que JavaScript l'écrit (``String``) : 1100.0 donne « 1100 ».

    Les quatre macros comparent et gardent en mémoire le même texte : celui de fusion.js.
    """
    if valeur is None:
        return ""
    if isinstance(valeur, str):
        return valeur
    if isinstance(valeur, bool):
        return "true" if valeur else "false"
    if isinstance(valeur, int):
        return str(valeur)
    if isinstance(valeur, float):
        if math.isnan(valeur):
            return "NaN"
        if math.isinf(valeur):
            return "Infinity" if valeur > 0 else "-Infinity"
        if valeur == math.floor(valeur) and abs(valeur) < 1e21:
            return str(int(valeur))
        texte = repr(valeur)
        if "e" not in texte:
            return texte
        if 1e-6 <= abs(valeur) < 1e21:
            return format(Decimal(texte), "f")
        mantisse, exposant = texte.split("e")
        return f"{mantisse}e{'-' if int(exposant) < 0 else '+'}{abs(int(exposant))}"
    return str(valeur)


def nettoyer(valeur) -> str:
    if valeur is None:
        return ""
    return ESPACES.sub(" ", MARQUES.sub("", texte_de(valeur))).strip(" ")


def est_vide(valeur) -> bool:
    return nettoyer(valeur) == ""


def nombre(valeur) -> float | None:
    if est_nombre(valeur):
        try:
            return float(valeur) if math.isfinite(valeur) else None
        except OverflowError:
            return None
    texte = nettoyer(valeur)
    return float(texte) if NOMBRE.fullmatch(texte) else None


def egal(a, b) -> bool:
    """Deux vides sont égaux : Astro qui n'a toujours rien n'a pas changé."""
    a_vide, b_vide = est_vide(a), est_vide(b)
    if a_vide or b_vide:
        return a_vide and b_vide
    na, nb = nombre(a), nombre(b)
    if na is not None and nb is not None:
        return na == nb
    return nettoyer(a).lower() == nettoyer(b).lower()


def est_formule(cellule) -> bool:
    return isinstance(cellule, dict) and "formule" in cellule


def est_date(cellule) -> bool:
    return isinstance(cellule, dict) and "date" in cellule


def normer(cellule):
    """La valeur d'une cellule reçue telle que la mémoire la garde.

    Une date par son n° de série, rien (``None``) pour une formule ou une valeur vide.
    """
    if cellule is None or est_formule(cellule):
        return None
    if est_date(cellule):
        return cellule["date"]
    return None if est_vide(cellule) else cellule


def date_de_serie(serie) -> str:
    """« 46358 » devient « 02/12/2026 » : le n° 1 est le 31/12/1899, comme dans les tableurs."""
    try:
        jour = JOUR_ZERO + datetime.timedelta(days=math.floor(serie))
    except (OverflowError, ValueError):
        # Hors du calendrier : le nombre lui-même, plutôt qu'une date inventée.
        return texte_de(serie)
    return f"{jour.day:02d}/{jour.month:02d}/{jour.year}"


def serie_de_date(texte) -> int | None:
    """« 02/12/2026 » devient 46358 ; autre chose qu'une vraie date rend ``None``."""
    trouve = DATE.fullmatch(nettoyer(texte))
    if not trouve:
        return None
    jour, mois, annee = int(trouve[1]), int(trouve[2]), int(trouve[3])
    # JavaScript lit une année de 0 à 99 comme 19xx : fusion.js n'y voit donc jamais une date.
    if annee < 100:
        return None
    try:
        return (datetime.date(annee, mois, jour) - JOUR_ZERO).days
    except ValueError:
        return None


def date_iso(texte) -> str | None:
    """« 01/12/2026 » devient « 2026-12-01 » ; vide rend '', autre chose rend ``None``."""
    if est_vide(texte):
        return ""
    serie = serie_de_date(texte)
    if serie is None:
        return None
    jour = date_de_serie(serie)
    return f"{jour[6:]}-{jour[3:5]}-{jour[0:2]}"


def jour_de(date) -> str:
    return f"{date.day:02d}/{date.month:02d}"


def cle(juridiction, numero) -> str:
    return texte_de(juridiction).strip().upper() + "|" + texte_de(numero).strip()


def hors_fusion(intitule) -> bool:
    return nettoyer(intitule).replace("’", "'").lower().startswith(HORS_FUSION)


def _rangs_en_ordre(valeurs: dict) -> list[str]:
    """Les clés de ``v`` dans l'ordre où JavaScript les rend : les rangs croissants d'abord.

    La mémoire s'écrit ainsi à l'identique dans les quatre macros.
    """
    rangs = [r for r in valeurs if RANG.fullmatch(r) and int(r) < 2**32 - 1]
    autres = [r for r in valeurs if r not in rangs]
    return sorted(rangs, key=int) + autres


def _refuser(constante):
    raise ValueError(constante)


def lire_memoire(texte) -> dict | None:
    """Une mémoire que la macro ne sait pas lire vaut une ligne sans mémoire.

    Jamais d'exception : la cellule est à la portée de l'agent.
    """
    if not isinstance(texte, str) or est_vide(texte):
        return None
    try:
        lu = json.loads(texte, parse_constant=_refuser)
    except (ValueError, RecursionError):
        return None
    if not isinstance(lu, dict):
        return None
    g, n = lu.get("g"), lu.get("n")
    if not isinstance(g, str) or not est_nombre(n) or not math.isfinite(n):
        return None
    memoire: dict = {"g": g, "n": n, "v": {}}
    valeurs = lu.get("v")
    if isinstance(valeurs, dict):
        for rang in _rangs_en_ordre(valeurs):
            valeur = valeurs[rang]
            if isinstance(valeur, str) or est_nombre(valeur):
                memoire["v"][rang] = valeur
    couleurs = lu.get("c")
    if isinstance(couleurs, list):
        rangs = [int(c) for c in couleurs if est_nombre(c) and c >= 0 and c == math.floor(c)]
        if rangs:
            memoire["c"] = rangs
    if est_nombre(lu.get("s")) and lu["s"] == 1:
        memoire["s"] = 1
    # La clé de la ligne que cette mémoire décrit (section 7 du contrat) : LibreOffice seulement,
    # les autres macros ne la lisent ni ne la gardent.
    if isinstance(lu.get("k"), str) and lu["k"]:
        memoire["k"] = lu["k"]
    return memoire


def _nombre_json(valeur):
    """1100.0 s'écrit « 1100 », comme ``JSON.stringify`` : Calc rend tout nombre en flottant."""
    if isinstance(valeur, float) and math.isfinite(valeur) and valeur == math.floor(valeur):
        return int(valeur)
    return valeur


def ecrire_memoire(memoire: dict) -> str:
    """Sur une ligne, toujours dans le même ordre : g, n, v, c, s."""
    valeurs = memoire.get("v") or {}
    ordonnee: dict = {
        "g": memoire["g"],
        "n": _nombre_json(memoire["n"]),
        "v": {rang: _nombre_json(valeurs[rang]) for rang in _rangs_en_ordre(valeurs)},
    }
    if memoire.get("c"):
        ordonnee["c"] = list(memoire["c"])
    if memoire.get("s") == 1:
        ordonnee["s"] = 1
    if memoire.get("k"):
        ordonnee["k"] = memoire["k"]
    return json.dumps(ordonnee, ensure_ascii=False, separators=(",", ":"))


def empiler(nouveau: str, en_place) -> str:
    """Le nouveau texte devant ceux que l'agent n'a pas effacés, les trois plus récents gardés."""
    if est_vide(en_place):
        return nouveau
    anciens = [t for t in texte_de(en_place).split(" | ") if not est_vide(t)]
    return " | ".join([nouveau, *anciens][:3])


def montrer(cellule) -> str:
    valeur = normer(cellule)
    if valeur is None:
        return "vide"
    return date_de_serie(valeur) if est_date(cellule) else texte_de(valeur)


def rangs_unis(anciens, nouveaux) -> list[int]:
    return sorted({*(anciens or []), *nouveaux})


def resultat(action: str) -> dict:
    return {
        "action": action,
        "ecritures": [],
        "effacements": [],
        "memoire": None,
        "changement": None,
        "couleurs": {"modifiees": [], "a_arbitrer": []},
    }


def fusionner(*, colonnes, ligne, en_place, memoire, changement_en_place, generation, jour) -> dict:
    """La fusion d'une ligne reçue (section 3 du contrat).

    ``memoire`` et ``changement`` à ``None`` dans le résultat : la cellule ne se touche pas.
    """
    cellules = ligne.get("cellules") or []
    g = texte_de(generation)[:8]
    memoire = memoire if isinstance(memoire, dict) else None
    meme_generation = memoire is not None and memoire.get("g") == g
    presente = en_place is not None
    couleurs_gardees = (memoire.get("c") if memoire is not None else None) or []
    anciennes = (memoire.get("v") or {}) if meme_generation else {}

    def recue(c):
        return cellules[c] if c < len(cellules) else None

    # R0 : un lot rejoué après une panne ne change rien.
    if meme_generation and ligne["numero"] <= memoire["n"]:
        return resultat("ignoree")
    # R1
    if not presente and ligne.get("supprimee"):
        return resultat("ignoree")

    # R2
    if not presente:
        r = resultat("creee")
        r["memoire"] = {"g": g, "n": ligne["numero"], "v": {}}
        for c, intitule in enumerate(colonnes):
            cellule = recue(c)
            if est_formule(cellule):
                r["ecritures"].append({"colonne": c, "cellule": cellule})
                continue
            if normer(cellule) is None:
                continue
            r["ecritures"].append({"colonne": c, "cellule": cellule})
            if not hors_fusion(intitule):
                r["memoire"]["v"][str(c)] = normer(cellule)
        r["changement"] = "Nouvelle · " + jour
        return r

    # R3 : aucune cellule ne change. Une ligne déjà dite retirée ne se redit pas.
    if ligne.get("supprimee"):
        deja_dite = meme_generation and memoire.get("s") == 1
        r = resultat("inchangee" if deja_dite else "retiree")
        r["memoire"] = {"g": g, "n": ligne["numero"], "v": {}}
        for rang in _rangs_en_ordre(anciennes):
            r["memoire"]["v"][rang] = anciennes[rang]
        if couleurs_gardees:
            r["memoire"]["c"] = rangs_unis(couleurs_gardees, [])
        r["memoire"]["s"] = 1
        if not deja_dite:
            r["changement"] = empiler("Retirée d'Astro · " + jour, changement_en_place)
        return r

    # R4, colonne par colonne.
    r = resultat("inchangee")
    r["memoire"] = {"g": g, "n": ligne["numero"], "v": {}}
    modifiees: list[int] = []
    a_arbitrer: list[int] = []
    for c, intitule in enumerate(colonnes):
        cellule = recue(c)
        x = en_place[c] if c < len(en_place) else None
        if est_formule(cellule):
            if est_vide(x):
                r["ecritures"].append({"colonne": c, "cellule": cellule})
            continue
        if hors_fusion(intitule):
            continue
        a = normer(cellule)
        if a is not None:
            r["memoire"]["v"][str(c)] = a
        m = anciennes.get(str(c))
        if meme_generation and egal(a, m):  # a
            continue
        if est_vide(x) and a is not None and est_vide(m):  # b
            r["ecritures"].append({"colonne": c, "cellule": cellule})
            modifiees.append(c)
            continue
        if egal(x, a):  # c
            continue
        if not est_vide(m) and egal(x, m):  # d
            if a is not None:
                r["ecritures"].append({"colonne": c, "cellule": cellule})
            else:
                r["effacements"].append(c)
            modifiees.append(c)
            continue
        if est_vide(x) and a is None:  # e
            continue
        a_arbitrer.append(c)  # f
    couleurs = rangs_unis(couleurs_gardees, modifiees + a_arbitrer)
    if couleurs:
        r["memoire"]["c"] = couleurs
    r["couleurs"] = {"modifiees": modifiees, "a_arbitrer": a_arbitrer}
    if not modifiees and not a_arbitrer:
        return r

    les_modifiees = ", ".join(colonnes[rang] for rang in modifiees)
    les_arbitrages = ", ".join(
        f"{colonnes[rang]} (Astro : {montrer(recue(rang))})" for rang in a_arbitrer
    )
    if not a_arbitrer:
        texte = f"Modifiée · {jour} : {les_modifiees}"
    else:
        texte = f"À arbitrer · {jour} : {les_arbitrages}"
        if modifiees:
            texte += " ; modifiée : " + les_modifiees
    r["action"] = "a_arbitrer" if a_arbitrer else "modifiee"
    r["changement"] = empiler(texte, changement_en_place)
    return r


def _reprenable(en_place: list, ecriture: dict, cellules: list) -> bool:
    """Sur une ligne dont la création a été coupée : la cellule est encore vide, ou porte déjà
    ce que la création y écrit."""
    c = ecriture["colonne"]
    x = en_place[c] if c < len(en_place) else None
    return est_vide(x) or est_formule(cellules[c]) or egal(x, normer(cellules[c]))


def dater_en_place(valeurs, ligne, memoire) -> list:
    """Une date que le tableur rend en texte ou en objet date vaut son n° de série.

    Seulement là où Astro tient une date : la colonne reçue en est une, ou la mémoire y garde un
    nombre.
    """
    cellules = ligne.get("cellules") or []
    gardees = (memoire.get("v") or {}) if memoire is not None else {}
    datees = []
    for c, valeur in enumerate(valeurs):
        if isinstance(valeur, datetime.date):
            jour = valeur.date() if isinstance(valeur, datetime.datetime) else valeur
            datees.append((jour - JOUR_ZERO).days)
            continue
        if not isinstance(valeur, str):
            datees.append(valeur)
            continue
        recue = cellules[c] if c < len(cellules) else None
        attendue = est_date(recue) or est_nombre(gardees.get(str(c)))
        serie = serie_de_date(valeur) if attendue else None
        datees.append(valeur if serie is None else serie)
    return datees


class Arret(Exception):
    """Ce que le tableur lève pour arrêter la synchro en le disant à l'agent."""

    def __init__(self, message: str, motif: str = "ERREUR"):
        super().__init__(message)
        self.a_dire = message
        self.motif = motif


class ErreurAstro(Exception):
    """Une réponse d'Astro qui n'est pas celle attendue, par son code (jamais par son contenu)."""

    def __init__(self, code: str, statut: int | None = None, attendre: str | None = None):
        super().__init__(code)
        self.code = code
        self.statut = statut
        self.attendre = attendre


def message_de(erreur: Exception, tableur) -> str:
    if isinstance(erreur, Arret):
        return erreur.a_dire
    if not isinstance(erreur, ErreurAstro):
        # Le nom de l'erreur seulement : son texte pourrait citer la valeur d'une cellule.
        return "Erreur de la macro : " + type(erreur).__name__
    if erreur.code == "JETON_REFUSE":
        return getattr(tableur, "message_jeton_refuse", None) or "Jeton refusé par Astro."
    if erreur.code == "TROP_DE_LECTURES":
        return f"Trop de lectures : réessayer dans {erreur.attendre or 'quelques'} secondes."
    if erreur.code == "CURSEUR_PERIME":
        return getattr(tableur, "message_reconstruit", None) or RECONSTRUIT
    if erreur.code == "INJOIGNABLE":
        return "Astro injoignable (réseau, ou origine non acceptée). Relancer pour reprendre."
    if erreur.code == "CERTIFICAT":
        return "Certificat d'Astro non reconnu par ce poste : voir le README de la macro."
    return f"Astro a répondu {erreur.statut or 'autre chose que prévu'}."


# Le témoin « synchro en cours » (section 5 du contrat) : l'heure du poste et l'identifiant de
# la synchro qui tient le tableau, « 2026-12-17 14:03:22 · a3f9c1 ».
DUREE_DU_TEMOIN = datetime.timedelta(minutes=10)
FORME_DU_TEMOIN = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) · ([0-9a-z]{1,16})"
)
AUTRE_SYNCHRO = "Une autre synchro tourne sur ce tableau : arrêt. Relancer plus tard."


def composer_temoin(quand: datetime.datetime, identifiant: str) -> str:
    return f"{quand:%Y-%m-%d %H:%M:%S} · {identifiant}"


def decomposer_temoin(texte) -> tuple[datetime.datetime, str] | None:
    """L'heure et l'identifiant d'un témoin ; ``None`` pour une cellule vide ou illisible."""
    lu = FORME_DU_TEMOIN.fullmatch(texte_de(texte).strip())
    if not lu:
        return None
    try:
        return datetime.datetime(*(int(n) for n in lu.groups()[:6])), lu[7]
    except ValueError:
        return None


def temoin_vivant(temoin, maintenant: datetime.datetime) -> bool:
    """Un témoin de plus de dix minutes est celui d'une synchro interrompue.

    Une heure dans le futur (deux postes mal réglés) compte comme la même distance dans le
    passé.
    """
    return temoin is not None and abs(maintenant - temoin[0]) < DUREE_DU_TEMOIN


def deja_en_cours(temoin) -> str:
    return (
        f"Une synchro est déjà en cours sur ce tableau depuis {temoin[0]:%H:%M} : relancer plus"
        " tard. Si elle a été interrompue, la main se libère à "
        f"{temoin[0] + DUREE_DU_TEMOIN:%H:%M}."
    )


def pluriel(n: int, mot: str) -> str:
    return f"{n} {mot}{'s' if n > 1 else ''}"


def _instant(iso) -> str:
    """« 17/12/2026 à 09 h 05 », à l'heure du poste ; vide si Astro ne dit rien de lisible."""
    try:
        le = datetime.datetime.fromisoformat(iso).astimezone()
    except (TypeError, ValueError):
        return ""
    return f"{le:%d/%m/%Y à %H h %M}"


def nom_de_l_organisation(tete: dict) -> str:
    organisation = tete.get("organisation") or {}
    if not organisation.get("code"):
        return ""
    return organisation.get("nom") or f"Organisation {organisation['code']}"


def source_de(tete: dict) -> str:
    """« Préfecture X : Astro à jour jusqu'au 17/12/2026 à 09 h 05 » : de qui viennent les lignes,
    et jusqu'où Astro a relu Télérecours, ce que dit aussi la barre du haut d'Astro.

    La fin d'une synchro n'en dit rien (elle a pu relire une période passée) : elle ne sert que si
    Astro ne dit pas mieux. Vide quand Astro ne dit pas l'organisation (un Astro d'avant ces
    champs).
    """
    nom = nom_de_l_organisation(tete)
    if not nom:
        return ""
    jusqu_au = _instant(tete.get("a_jour_jusqu_au"))
    if jusqu_au:
        return f"{nom} : Astro à jour jusqu'au {jusqu_au}"
    derniere = _instant(tete.get("derniere_synchro"))
    if not derniere:
        return f"{nom} : Astro n'a encore fini aucune synchro"
    return f"{nom} : dernière synchro d'Astro le {derniere}"


def derouler(tableur, astro, *, maintenant=None, attendre=None, identifiant=None) -> dict:
    """Le déroulé d'une synchro (section 4 du contrat) : ``synchroniser`` de fusion.js.

    ``astro`` : ``tete()``, ``delta(apres, generation)``, ``remontee(suite, generation, depuis)``,
    qui rendent le corps JSON d'Astro ou lèvent ``ErreurAstro``.
    ``tableur`` : ``lire_etat()`` rend generation, curseur, remontee, depuis ; ``ecrire_etat(…)``
    n'écrit que ce qu'on lui nomme ; ``lire_curseur()`` relit le curseur dans le tableau ;
    ``lire_temoin()`` et ``ecrire_temoin(texte)`` lisent et écrivent le témoin « synchro en
    cours » ;
    ``preparer(colonnes, feuille)`` retrouve les colonnes et les lignes ; ``rang_de(cle)`` rend le
    rang de la première ligne de cette clé, ou ``None`` ; ``lire_ligne(rang)`` rend valeurs,
    memoire, changement ; ``appliquer(rang ou None, resultat, ligne)`` écrit et rend le rang ;
    ``nettoyer_les_vus()`` retire les couleurs des lignes vues ; ``fin_de_lot()`` pose ce qui
    restait à écrire ; ``dire(message, reussie)`` et ``avancer(message)`` parlent à l'agent.
    """
    maintenant = maintenant or datetime.datetime.now
    attendre = attendre or (lambda ms: time.sleep(ms / 1000))
    bilan: dict[str, Any] = {
        "etat": "arretee",
        "motif": None,
        "nouvelles": 0,
        "modifiees": 0,
        "a_arbitrer": 0,
        "retirees": 0,
        "absentes": 0,
        "en_double": 0,
        "prefecture": "",
        "message": "",
    }
    compteurs = {
        "creee": "nouvelles",
        "modifiee": "modifiees",
        "a_arbitrer": "a_arbitrer",
        "retiree": "retirees",
    }
    jour = jour_de(maintenant())
    etat: dict = {}
    suivi: dict[str, Any] = {"pret": False, "lues": 0, "tenu": False}
    # Par leur clé : le rattrapage relit des lignes déjà comptées.
    absentes: set[str] = set()
    en_double: set[str] = set()
    moi = identifiant or secrets.token_hex(3)

    def est_le_mien(texte) -> bool:
        temoin = decomposer_temoin(texte)
        return temoin is not None and temoin[1] == moi

    def garder_le_temoin() -> None:
        """Avant chaque lot : le témoin est encore le nôtre, et son heure repart de maintenant."""
        if not est_le_mien(tableur.lire_temoin()):
            raise Arret(AUTRE_SYNCHRO, "CONCURRENTE")
        tableur.ecrire_temoin(composer_temoin(maintenant(), moi))

    def rendre_le_temoin() -> None:
        """Le témoin d'une autre synchro ne s'efface jamais."""
        if not suivi["tenu"]:
            return
        suivi["tenu"] = False
        # Un classeur qui ne s'écrit plus ne doit pas cacher le message de fin : le témoin
        # laissé s'éteint seul en dix minutes.
        with contextlib.suppress(Exception):
            if est_le_mien(tableur.lire_temoin()):
                tableur.ecrire_temoin("")

    def finir(message: str, reussie: bool, motif: str | None = None) -> dict:
        bilan["message"] = message
        bilan["motif"] = motif
        # À part du message aussi : le panneau du plug-in MIrAI compose sa propre phrase.
        bilan["remarques"] = list(tableur.remarques)
        if reussie:
            bilan["etat"] = "terminee"
        rendre_le_temoin()
        tableur.dire(message, reussie)
        return bilan

    def fusionner_le_lot(lot: dict) -> None:
        if lot["generation"] != etat["generation"]:
            raise ErreurAstro("CURSEUR_PERIME")
        garder_le_temoin()
        if not suivi["pret"]:
            tableur.preparer(lot["colonnes"], lot.get("feuille"), lot["lignes"])
            # Avant toute fusion : les couleurs qu'elle va poser ne sont pas celles d'hier.
            tableur.nettoyer_les_vus()
            suivi["pret"] = True
        for ligne in lot["lignes"]:
            # Une ligne qui n'a pas une cellule par colonne viderait celles qui manquent.
            if not ligne.get("supprimee") and len(ligne.get("cellules") or []) != len(
                lot["colonnes"]
            ):
                raise ErreurAstro("REPONSE")
            if tableur.est_gelee(ligne["cle"]):
                # L'affaire est sur plusieurs lignes du tableau : aucune n'est touchée.
                suivi["lues"] += 1
                en_double.add(ligne["cle"])
                bilan["en_double"] = len(en_double)
                continue
            rang = tableur.rang_de(ligne["cle"])
            if rang is None and not tableur.cree_les_absentes:
                # Un tableau existant qui ne veut que ses lignes : l'absente est seulement comptée.
                suivi["lues"] += 1
                if not ligne.get("supprimee"):
                    absentes.add(ligne["cle"])
                    bilan["absentes"] = len(absentes)
                continue
            en_place, memoire, changement_en_place, lues = None, None, "", None
            lu = tableur.lire_ligne(rang) if rang is not None else None
            # Une ligne que la macro n'a pas fini de créer (une panne) se crée de nouveau, sur
            # place : elle n'est pas encore « déjà là ».
            if lu is not None and not lu["en_cours"]:
                lues = lu["valeurs"]
                memoire = lire_memoire(lu["memoire"])
                if memoire is not None and tableur.relit_tout:
                    memoire["n"] = -1
                changement_en_place = lu["changement"]
            # La ligne telle que ce tableau l'écrit (section 6 du contrat) ; la même, dans le
            # tableau d'Astro.
            ligne = tableur.recevoir(ligne, lues, memoire)
            if lues is not None:
                en_place = dater_en_place(lues, ligne, memoire)
            r = fusionner(
                colonnes=tableur.intitules_de_fusion(),
                ligne=ligne,
                en_place=en_place,
                memoire=memoire,
                changement_en_place=changement_en_place,
                generation=etat["generation"],
                jour=jour,
            )
            suivi["lues"] += 1
            tableur.garder_les_absentes(r, memoire)
            if r["action"] == "ignoree":
                continue
            if lu is not None and lu["en_cours"]:
                # Ce que l'agent a saisi depuis la panne sur cette ligne inachevée reste.
                r["ecritures"] = [
                    e for e in r["ecritures"] if _reprenable(lu["valeurs"], e, ligne["cellules"])
                ]
            tableur.appliquer(rang, r, ligne)
            if r["action"] in compteurs:
                bilan[compteurs[r["action"]]] += 1
        tableur.fin_de_lot()

    try:
        en_place = decomposer_temoin(tableur.lire_temoin())
        if temoin_vivant(en_place, maintenant()):
            return finir(deja_en_cours(en_place), False, "CONCURRENTE")
        tableur.ecrire_temoin(composer_temoin(maintenant(), moi))
        suivi["tenu"] = True
        # Deux synchros lancées au même instant ont chacune écrit le sien : la dernière écrite
        # garde la main, l'autre le voit en relisant.
        if not est_le_mien(tableur.lire_temoin()):
            return finir(AUTRE_SYNCHRO, False, "CONCURRENTE")

        tableur.avancer("⏳ 1/3 Appel d'Astro")
        tete = astro.tete()
        essais = 0
        while tete["en_attente"] > 0 and essais < 30:
            tableur.avancer("⏳ 1/3 Astro recalcule " + pluriel(tete["en_attente"], "ligne"))
            attendre(2000)
            tete = astro.tete()
            essais += 1
        encore = tete["en_attente"] > 0
        # De qui viennent les lignes, et jusqu'à quand : dit avant toute écriture, puis avec le
        # bilan.
        source = source_de(tete)
        bilan["prefecture"] = nom_de_l_organisation(tete)
        if source:
            tableur.avancer("⏳ 1/3 " + source)

        etat.update(tableur.lire_etat())
        if not etat["generation"]:
            # La tête se note avant toute lecture des lignes : ce qui change pendant la remontée
            # porte un numéro plus grand, et le delta le rendra.
            etat.update(generation=tete["generation"], curseur=tete["tete"], remontee="debut")
            tableur.ecrire_etat(
                generation=etat["generation"], curseur=etat["curseur"], remontee="debut"
            )
        elif etat["generation"] != tete["generation"]:
            return finir(
                getattr(tableur, "message_reconstruit", None) or RECONSTRUIT, False, "GENERATION"
            )

        def remonter(suite: str) -> None:
            while suite != "terminee":
                lues = suivi["lues"]
                tableur.avancer(
                    f"⏳ 2/3 Remontée, {pluriel(lues, 'ligne')} lue{'s' if lues > 1 else ''}"
                )
                lot = astro.remontee(suite, etat["generation"], etat["depuis"] or None)
                fusionner_le_lot(lot)
                # Une suite qui ne bouge pas ferait relire le même lot sans fin.
                if lot.get("suite") == suite:
                    raise ErreurAstro("REPONSE")
                suite = "terminee" if lot.get("suite") is None else lot["suite"]
                tableur.ecrire_etat(remontee=suite)

        remontee_faite = (etat["remontee"] or "debut") != "terminee"
        remonter(etat["remontee"] or "debut")

        apres = tableur.lire_curseur()
        while True:
            tableur.avancer("⏳ 3/3 Changements depuis la dernière synchro")
            delta = astro.delta(apres, etat["generation"])
            fusionner_le_lot(delta)
            # Le curseur a bougé pendant le lot : une autre macro l'a avancé, à elle de finir.
            if tableur.lire_curseur() != apres:
                return finir(AUTRE_SYNCHRO, False, "CONCURRENTE")
            if delta.get("reste") and not delta["curseur"] > apres:
                raise ErreurAstro("REPONSE")
            tableur.ecrire_etat(curseur=delta["curseur"])
            apres = delta["curseur"]
            if not delta.get("reste"):
                break

        # Une ligne que l'agent a ajoutée, ou un doublon qu'il a levé, attend peut-être une
        # ligne qu'Astro a déjà rendue : le delta ne la rendra plus, la remontée si (section 7).
        empreinte = tableur.empreinte()
        if empreinte != tableur.lire_empreinte() or tableur.a_rattraper:
            if not remontee_faite:
                tableur.ecrire_etat(remontee="debut")
                remonter("debut")
                empreinte = tableur.empreinte()
            tableur.ecrire_empreinte(empreinte)
            tableur.rattrapage_fini()

        return finir(
            f"{pluriel(bilan['nouvelles'], 'nouvelle')}, {pluriel(bilan['modifiees'], 'modifiée')}"
            f", {bilan['a_arbitrer']} à arbitrer, {pluriel(bilan['retirees'], 'retirée')}"
            + (f", {pluriel(bilan['absentes'], 'absente')} du tableau" if bilan["absentes"] else "")
            + "".join(f". {remarque[0].upper()}{remarque[1:]}" for remarque in tableur.remarques)
            + (". Astro recalculait encore des lignes : relancer plus tard" if encore else "")
            + "."
            + (f" {source}." if source else ""),
            True,
        )
    # Tout s'arrête en le disant dans l'onglet « Astro » : une macro qui lève n'apprend rien à
    # l'agent, et laisserait « ⏳ » dans le résultat.
    except Exception as erreur:
        code = getattr(erreur, "motif", "ERREUR")
        if isinstance(erreur, ErreurAstro):
            code = erreur.code
        return finir(message_de(erreur, tableur), False, code)


# ---------------------------------------------------------------------------------------------
# 2. Les lectures d'Astro
# ---------------------------------------------------------------------------------------------

# Astro rend 500 lignes en quelques secondes ; au-delà d'une minute, le réseau est tombé.
DELAI = 60


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    """Une redirection n'est pas suivie : ``urllib`` y reporterait le jeton, où qu'elle mène."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ouvrir(requete, timeout):
    return urllib.request.build_opener(_SansRedirection).open(requete, timeout=timeout)


class ClientAstro:
    """Les trois lectures d'Astro (section 1 du contrat), le portage de ``commun/client.js``.

    Une réponse qui n'est pas celle attendue se lève en ``ErreurAstro``, que le déroulé traduit
    en une phrase pour l'agent.
    """

    def __init__(self, adresse: str, jeton: str, *, limite: int = 500, ouvrir=_ouvrir):
        self._adresse = adresse.rstrip("/")
        self._jeton = jeton
        self._limite = limite
        self._ouvrir = ouvrir

    def tete(self) -> dict:
        return self._lire("/api/v1/suivi/tete", ("generation", "tete", "en_attente"))

    def delta(self, apres, generation) -> dict:
        parametres = {"apres": texte_de(apres), "generation": generation, "limite": self._limite}
        return self._lire_les_lignes(parametres, "curseur")

    def remontee(self, suite, generation, depuis) -> dict:
        parametres = {"remontee": suite, "generation": generation}
        if depuis:
            parametres["depuis"] = depuis
        parametres["limite"] = self._limite
        return self._lire_les_lignes(parametres)

    def _lire_les_lignes(self, parametres: dict, *attendus: str) -> dict:
        chemin = "/api/v1/suivi/lignes?" + urllib.parse.urlencode(parametres)
        lot = self._lire(chemin, ("generation", "colonnes", "lignes", *attendus))
        if not isinstance(lot["colonnes"], list) or not isinstance(lot["lignes"], list):
            raise ErreurAstro("REPONSE")
        return lot

    def _lire(self, chemin: str, attendus: tuple[str, ...]) -> dict:
        requete = urllib.request.Request(
            self._adresse + chemin,
            headers={"Authorization": "Bearer " + self._jeton, "Accept": "application/json"},
        )
        try:
            with self._ouvrir(requete, timeout=DELAI) as reponse:
                corps = reponse.read()
        except urllib.error.HTTPError as erreur:
            raise self._refus(erreur) from None
        except (OSError, http.client.HTTPException) as erreur:
            # ``from None`` : l'erreur d'origine cite l'adresse appelée, jamais utile à l'agent.
            certificat = isinstance(getattr(erreur, "reason", erreur), ssl.SSLCertVerificationError)
            raise ErreurAstro("CERTIFICAT" if certificat else "INJOIGNABLE") from None
        try:
            lu = json.loads(corps.decode("utf-8"))
        except ValueError:
            # La réponse s'est coupée en route, ou ce n'est pas Astro qui a répondu.
            raise ErreurAstro("INJOIGNABLE") from None
        if not isinstance(lu, dict) or any(nom not in lu for nom in attendus):
            raise ErreurAstro("REPONSE")
        return lu

    @staticmethod
    def _refus(erreur: urllib.error.HTTPError) -> ErreurAstro:
        if erreur.code == 401:
            return ErreurAstro("JETON_REFUSE")
        if erreur.code == 429:
            return ErreurAstro("TROP_DE_LECTURES", attendre=erreur.headers.get("Retry-After"))
        if erreur.code == 409:
            try:
                code = json.loads(erreur.read().decode("utf-8"))["detail"]["code"]
            except (ValueError, KeyError, TypeError, OSError):
                code = None
            if code == "CURSEUR_PERIME":
                return ErreurAstro("CURSEUR_PERIME")
        return ErreurAstro("REPONSE", statut=erreur.code)


# ---------------------------------------------------------------------------------------------
# 3. Le tableur
# ---------------------------------------------------------------------------------------------

# Remplacée par le serveur si la macro est un jour recopiée depuis Astro ; sinon l'adresse se
# lit dans l'onglet « Astro · technique ».
ASTRO = "__ASTRO__"
# Les onglets de la macro (section 4 du contrat) : ce que l'agent lit et règle, une ligne par
# synchro, et ce que la macro note pour elle-même (masqué). Puis l'aperçu d'une simulation.
REGLAGES, JOURNAL, TECHNIQUE = "Astro", "Astro · journal", "Astro · technique"
APERCU = "Astro · simulation"
ONGLETS_DE_LA_MACRO = (REGLAGES, JOURNAL, TECHNIQUE, APERCU)
# Les intitulés de la ligne 1 sont cherchés jusqu'à la colonne GR.
COLONNES_LUES = 200
# Chaque réglage par son onglet, son rang et sa colonne : B3 de « Astro » est (REGLAGES, 3, 1).
PREFECTURE, QUAND, BILAN = (REGLAGES, 3, 1), (REGLAGES, 4, 1), (REGLAGES, 5, 1)
COPIE, SIMULATION, DEPUIS = (REGLAGES, 7, 1), (REGLAGES, 8, 1), (REGLAGES, 9, 1)
JETON, ADRESSE = (TECHNIQUE, 3, 1), (TECHNIQUE, 4, 1)
GENERATION, CURSEUR, REMONTEE = (TECHNIQUE, 6, 1), (TECHNIQUE, 7, 1), (TECHNIQUE, 8, 1)
TEMOIN, RATTRAPAGE = (TECHNIQUE, 9, 1), (TECHNIQUE, 10, 1)
# Ce que la macro note pour reconnaître un tableau ou un Astro qui a changé (section 7).
COLONNES_NOTEES, COLONNES_TENUES = (TECHNIQUE, 11, 1), (TECHNIQUE, 12, 1)
COLONNES_SUIVIES = (TECHNIQUE, 13, 1)
VERT, ROUGE, EN_COURS = (198, 239, 206), (255, 199, 206), (255, 235, 156)
LIBELLES = (
    (PREFECTURE, "Préfecture"),
    (QUAND, "Dernière mise à jour"),
    (BILAN, "Résultat"),
    (COPIE, "Copie du classeur avant d'écrire (oui / non)"),
    (SIMULATION, "Essai sans rien écrire dans le tableau (oui / non)"),
    (DEPUIS, "Remonter jusqu'au (JJ/MM/AAAA, vide : tout)"),
    (JETON, "Jeton (masqué une fois saisi)"),
    (ADRESSE, "Adresse d'Astro (https://…, sans / final)"),
    (GENERATION, "Génération"),
    (CURSEUR, "Curseur"),
    (REMONTEE, "Remontée"),
    (TEMOIN, "Synchro en cours"),
    (RATTRAPAGE, "Rattrapage"),
    (COLONNES_NOTEES, "Colonnes d'Astro"),
    (COLONNES_TENUES, "Colonnes tenues"),
    (COLONNES_SUIVIES, "Colonnes suivies"),
)
TITRES = {
    REGLAGES: "Synchronisation du tableau de suivi avec Astro",
    TECHNIQUE: "Repères de la macro : ne rien modifier ici, sauf le jeton et l'adresse",
}
# Le journal des synchros, la plus récente en haut, sous sa ligne de titres.
TITRES_DU_JOURNAL = ("Date", "Type", "Nouvelles", "Modifiées", "À arbitrer", "Retirées",
                     "Durée (s)", "Copie du classeur", "Résultat")  # fmt: skip
LARGEURS_DU_JOURNAL = (17, 12, 11, 11, 11, 11, 11, 42, 90)
# Comment l'agent retrouve l'onglet masqué.
AFFICHER_LA_TECHNIQUE = f"« {TECHNIQUE} » (masqué : clic droit sur un onglet, Afficher la feuille)"
# Ce que porte « Astro · changement » tant qu'une ligne nouvelle n'est pas écrite en entier.
CREATION_EN_COURS = "Nouvelle · écriture en cours"
ANNULATION = "Synchronisation avec Astro"
# Au-delà, l'aperçu d'une simulation ne détaille plus : le bilan par colonne reste entier.
LIGNES_DE_L_APERCU = 5000


# Les réglages d'un tableau aux colonnes différentes (section 6 du contrat), sous les autres de
# l'onglet « Astro » : l'onglet, la ligne des intitulés, la juridiction d'une ligne qui n'en dit
# pas, la création des lignes absentes, puis la correspondance, une ligne par colonne d'Astro.
ONGLET, LIGNE_DES_INTITULES = (REGLAGES, 12, 1), (REGLAGES, 13, 1)
JURIDICTION_PAR_DEFAUT, CREER_LES_ABSENTES = (REGLAGES, 14, 1), (REGLAGES, 15, 1)
TITRE_DES_COLONNES, ENTETE_DE_LA_CORRESPONDANCE = 11, 17
TITRE_DE_LA_CORRESPONDANCE = "Colonne d'Astro"
LIBELLES_DE_LA_CORRESPONDANCE = (
    (ONGLET, "Onglet du tableau"),
    (LIGNE_DES_INTITULES, "Ligne des intitulés"),
    (JURIDICTION_PAR_DEFAUT, "Juridiction d'une ligne qui n'en dit pas (TA13, TA83…)"),
    (CREER_LES_ABSENTES, "Créer les lignes absentes du tableau (oui / non)"),
)
ENTETES_DE_LA_CORRESPONDANCE = (
    TITRE_DE_LA_CORRESPONDANCE,
    "Colonne du tableau (vide : ignorée)",
    "Traductions (valeur d'Astro = valeur du tableau ; …)",
)
# Les autres feuilles à dossiers que le résultat nomme ; au-delà, il les compte.
AUTRES_FEUILLES_CITEES = 3
# Les intitulés cherchés dans les premières lignes d'un onglet, pour proposer la correspondance.
# Quinze : le tableau de la semaine du 93 les a en ligne 7, sous un titre (02/01/2027).
LIGNES_D_INTITULES_ESSAYEES = 15
# Les lignes lues au-delà des colonnes d'Astro : un agent qui en insère une ne perd pas la dernière.
LIGNES_EN_PLUS = 20

# Les intitulés connus d'un tableau de préfecture, par colonne d'Astro (le début de son
# intitulé), sous leur forme réduite (``forme_d_intitule``) : relevés le 20/12/2026 dans les
# tableaux du 93, du 13 (« n°req TA », « Date jugement TA ») et du 83 (« N° instance », « N°
# Agdref », « DATE » sous « JUGEMENT RENDU »). Un intitulé vaut s'il est égal à l'un d'eux ou s'il
# commence par lui suivi d'une espace ; l'intitulé d'Astro lui-même vaut toujours. Les dates
# d'audience n'y sont pas : Astro tient la date de l'avis d'audience, pas celle de l'audience.
SYNONYMES = (
    # Du plus précis au plus vague : « N° requête » (le 93, 31/12/2026) ne vaut que si aucune
    # colonne ne dit mieux.
    (
        "N° dossier TR",
        (
            "n dossier tr",
            "n req ta",
            "n requete ta",
            "n instance",
            "n decision",
            "n requete",
            "n de requete",
        ),
    ),
    # « TA / CAA » : le tableau de la semaine du 93. Sans elle, une cour d'appel passerait pour
    # le tribunal par défaut.
    ("Juridiction", ("juridiction", "ta caa")),
    ("Nationalité", ("nationalite",)),
    ("N° étrangers", ("n etranger", "n etrangers", "n agdref", "agdref", "numero etranger")),
    ("NOM Prénom", ("nom prenom",)),
    ("Avocat", ("avocat",)),
    (
        "Date Reception de requete",
        (
            "date reception de requete",
            "date de reception requete",
            "date reception requete",
            "date de reception de la requete",
            "date enregistrement requete",
        ),
    ),
    ("Date de cloture", ("date de cloture", "date cloture", "date ci")),
    (
        "Date décision",
        ("date decision", "date jugement", "date du jugement", "jugement rendu date"),
    ),
    ("Frais demandé", ("frais demande", "montant fir demandes")),
    ("Frais prononcé", ("frais prononce", "montant fir alloues", "frais alloues")),
)
# Un intitulé qui porte l'un de ces mots parle de l'appel.
COUR_D_APPEL = {"caa", "appel"}
# Les traductions proposées avec la correspondance : un tableau qui n'est pas celui d'Astro
# compte les frais en euros, sans le libellé de la liste du 93.
TRADUCTIONS_PROPOSEES = {"Frais prononcé": "Pas de frais = 0"}

# Les tribunaux administratifs par la ville de leur siège, sous la forme réduite, et leur code
# tel que le tableau l'écrit (``code_du_suivi`` d'Astro : « TA013 » s'écrit « TA13 ») ; d'après
# ``TRIBUNAUX_ADMINISTRATIFS`` (app/organisations/domain/juridictions.py). « Tribunal
# administratif de Toulon », « TA Nîmes » ou « TA NIMES » se reconnaissent.
VILLES = (
    ("nice", "TA6"),
    ("bastia", "TA2B"),
    ("marseille", "TA13"),
    ("caen", "TA14"),
    ("dijon", "TA21"),
    ("besancon", "TA25"),
    ("nimes", "TA30"),
    ("toulouse", "TA31"),
    ("bordeaux", "TA33"),
    ("montpellier", "TA34"),
    ("rennes", "TA35"),
    ("grenoble", "TA38"),
    ("nantes", "TA44"),
    ("orleans", "TA45"),
    ("chalons en champagne", "TA51"),
    ("nancy", "TA54"),
    ("lille", "TA59"),
    ("clermont ferrand", "TA63"),
    ("pau", "TA64"),
    ("strasbourg", "TA67"),
    ("lyon", "TA69"),
    ("paris", "TA75"),
    ("rouen", "TA76"),
    ("melun", "TA77"),
    ("versailles", "TA78"),
    ("amiens", "TA80"),
    ("toulon", "TA83"),
    ("poitiers", "TA86"),
    ("limoges", "TA87"),
    ("montreuil", "TA93"),
    ("cergy pontoise", "TA95"),
)
_CODE_DE_TRIBUNAL = re.compile(r"ta0*([0-9][0-9ab]*)")
# Un n° d'instance tel que les tableaux l'écrivent : « 2401234 », « 2401234-5 » ou « 2401234/5 »
# (la chambre), « n° 2401234 ». Cinq chiffres au moins avant le suffixe : « 2024-12 » n'en est pas
# un, et garde son texte.
_NUMERO_DE_DOSSIER = re.compile(r"(?:n[°ºo]?\.?)?([0-9]{5,})(?:[-/_.][0-9]{1,3})?", re.IGNORECASE)
_BLANCS = re.compile("[\\s\u00a0\u202f\u2007\u2009\u200b\ufeff]+")
# Ce qui peut entourer la ville d'un tribunal administratif sans dire une autre juridiction.
_MOTS_D_UN_TRIBUNAL = frozenset(
    {"ta", "t", "a", "tribunal", "administratif", "de", "d", "du", "la", "le"}
)

PROPOSEE = (
    "Ce tableau n'a pas les colonnes d'Astro : la correspondance proposée est dans l'onglet "
    "« Astro », lignes 12 à {fin}. La vérifier, puis relancer."
)

# Les dispositions d'avant, où tout tenait dans le seul onglet « Astro » : la place qu'y avait
# chaque réglage. La macro les lit, puis les range dans ses trois onglets.
ANCIENNE_COMMUNE = {
    JETON: (3, 1),
    ADRESSE: (4, 1),
    DEPUIS: (5, 1),
    QUAND: (7, 1),
    BILAN: (8, 1),
    GENERATION: (10, 1),
    CURSEUR: (11, 1),
    REMONTEE: (12, 1),
    TEMOIN: (13, 1),
}
ANCIENNE_DE_LIBREOFFICE = {
    **ANCIENNE_COMMUNE,
    SIMULATION: (3, 4),
    COPIE: (4, 4),
    COLONNES_NOTEES: (10, 4),
    COLONNES_TENUES: (11, 4),
    RATTRAPAGE: (12, 4),
    COLONNES_SUIVIES: (13, 4),
    ONGLET: (16, 1),
    LIGNE_DES_INTITULES: (17, 1),
    JURIDICTION_PAR_DEFAUT: (18, 1),
    CREER_LES_ABSENTES: (19, 1),
}
ANCIENNE_DE_RESANA = {
    **ANCIENNE_COMMUNE,
    ONGLET: (24, 1),
    LIGNE_DES_INTITULES: (25, 1),
    JURIDICTION_PAR_DEFAUT: (26, 1),
    CREER_LES_ABSENTES: (27, 1),
    RATTRAPAGE: (28, 1),
    COLONNES_NOTEES: (29, 1),
}


def forme_d_intitule(valeur) -> str:
    """Un intitulé ou une valeur réduits pour être comparés : en minuscules, sans accents, chaque
    suite de signes qui ne sont ni lettres ni chiffres ramenée à une espace (« N°Etranger » et
    « N° étranger » donnent « n etranger »)."""
    sans_accents = unicodedata.normalize("NFKD", texte_de(valeur).lower())
    lettres = "".join(c for c in sans_accents if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", lettres).split())


def code_de_juridiction(valeur, defaut: str = "") -> str | None:
    """Le code du tribunal d'une cellule « Juridiction », tel qu'Astro l'écrit (« TA83 »).

    Vide ou sans ville (« Tribunal administratif ») : ``defaut``. Une cour d'appel, ou un texte
    où aucun tribunal ne se reconnaît : ``None``, la ligne n'est pas celle d'une affaire d'Astro.
    """
    forme = forme_d_intitule(valeur)
    if not forme or forme in ("ta", "tribunal administratif"):
        return defaut or None
    compacte = forme.replace(" ", "")
    code = _CODE_DE_TRIBUNAL.fullmatch(compacte)
    if code:
        return "TA" + code[1].upper()
    if "caa" in forme.split() or "cour administrative" in forme or "appel" in forme:
        return None
    entouree = f" {forme} "
    for ville, code_de_la_ville in VILLES:
        if f" {ville} " in entouree:
            # La ville seule, ou avec « tribunal administratif » : « JLD Marseille », « Tribunal
            # judiciaire de Toulon » ou « Préfecture de Nice » ne sont pas un tribunal d'Astro.
            autour = entouree.replace(f" {ville} ", " ", 1).split()
            return code_de_la_ville if set(autour) <= _MOTS_D_UN_TRIBUNAL else None
    return None


def numero_de_dossier(valeur) -> str:
    """Le n° d'instance sans ce que le tableau y ajoute : « 2401234-5 » (la chambre) et
    « 2401234 » sont le même dossier."""
    compact = _BLANCS.sub("", texte_de(valeur))
    reconnu = _NUMERO_DE_DOSSIER.fullmatch(compact)
    return reconnu[1] if reconnu else compact


def cle_reconnue(juridiction, numero, defaut: str = "") -> str | None:
    """La clé d'une ligne d'un tableau aux colonnes différentes, comparable à celle d'Astro."""
    code = code_de_juridiction(juridiction, defaut)
    leur_numero = numero_de_dossier(numero)
    return f"{code}|{leur_numero}" if code and leur_numero else None


_DATE_SOUPLE = re.compile(r"([0-9]{1,2})[./-]([0-9]{1,2})[./-]([0-9]{2}|[0-9]{4})")
_DATE_ISO = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})(?:[T ].*)?")
_MONTANT = re.compile(r"(-?[0-9]+(?:[.,][0-9]+)?)(?:€|eur|euros?)?", re.IGNORECASE)


def _serie(annee: int, mois: int, jour: int) -> int | None:
    try:
        return (datetime.date(annee, mois, jour) - JOUR_ZERO).days
    except ValueError:
        return None


def date_ecrite(valeur) -> int | None:
    """Le n° de série d'une date telle qu'un agent l'écrit : « 2/12/26 », « 02.12.2026 »,
    « 2026-12-02 », ou une date et son heure. Autre chose rend ``None``."""
    if est_nombre(valeur):
        return math.floor(valeur) if math.isfinite(valeur) else None
    compact = _BLANCS.sub("", texte_de(valeur))
    lue = _DATE_SOUPLE.fullmatch(compact)
    if lue:
        annee = int(lue[3])
        return _serie(annee + 2000 if annee < 100 else annee, int(lue[2]), int(lue[1]))
    lue = _DATE_ISO.fullmatch(texte_de(valeur).strip())
    return _serie(int(lue[1]), int(lue[2]), int(lue[3])) if lue else None


def montant_ecrit(valeur) -> float | None:
    """« 1 100 € », « 1100,50 » ou « 1.100,00 euros » : le nombre qu'un agent a voulu écrire."""
    if est_nombre(valeur):
        return float(valeur) if math.isfinite(valeur) else None
    compact = _BLANCS.sub("", texte_de(valeur))
    # Un point suivi de trois chiffres avant une virgule sépare des milliers.
    compact = re.sub(r"\.(?=[0-9]{3}(?:[.,]|$|€|e))", "", compact) if "," in compact else compact
    lu = _MONTANT.fullmatch(compact)
    return float(lu[1].replace(",", ".")) if lu else None


def proches(en_place, recue) -> bool:
    """La saisie de l'agent dit la même chose que la cellule reçue, à l'écriture près : une date
    sous une autre forme, un montant avec son « € », un texte sans ses accents ni sa ponctuation.
    Ce n'est pas un désaccord à lui faire arbitrer (section 7 du contrat)."""
    a = normer(recue)
    if a is None or est_vide(en_place):
        return False
    if est_date(recue):
        return date_ecrite(en_place) == a
    if est_nombre(a):
        return montant_ecrit(en_place) == float(a)
    forme = forme_d_intitule(nettoyer(en_place))
    return bool(forme) and not est_nombre(en_place) and forme == forme_d_intitule(nettoyer(a))


def _liste_notee(texte) -> list[str] | None:
    """Une liste que la macro a notée dans l'onglet « Astro » ; illisible ou absente : ``None``."""
    if est_vide(texte):
        return None
    try:
        lue = json.loads(texte)
    except ValueError:
        return None
    if not isinstance(lue, list) or not all(isinstance(nom, str) for nom in lue):
        return None
    return lue


# Ce qu'il faut pour reconnaître une colonne renommée à ses valeurs (les seuils de Resana) : tant
# de cellules qu'Astro avait remplies, tant de valeurs différentes, cette part encore en place.
TEMOINS_AU_MOINS, VALEURS_AU_MOINS, PART_RETROUVEE = 5, 3, 0.8


def lire_les_suivies(texte) -> dict:
    """Ce que la macro a noté de ses colonnes : ``absentes``, celles d'Astro laissées de côté
    depuis qu'elles ont disparu ; ``intitules``, l'intitulé du tableau suivi pour chacune."""
    try:
        lu = json.loads(texte) if not est_vide(texte) else {}
    except ValueError:
        lu = {}
    lu = lu if isinstance(lu, dict) else {}
    absentes, intitules = lu.get("absentes"), lu.get("intitules")
    return {
        "absentes": [n for n in absentes if isinstance(n, str)]
        if isinstance(absentes, list)
        else [],
        "intitules": {n: i for n, i in intitules.items() if isinstance(i, str)}
        if isinstance(intitules, dict)
        else {},
    }


def porte_la_valeur(en_place, rendue) -> bool:
    """La cellule porte la valeur qu'Astro y avait mise, à l'écriture près (une date se garde en
    n° de série)."""
    return not est_vide(en_place) and (
        egal(en_place, rendue)
        or proches(en_place, rendue)
        or (est_nombre(rendue) and date_ecrite(en_place) == rendue)
    )


def lire_les_traductions(texte) -> list[tuple[str, Any]]:
    """« Pas de frais = 0 ; X = Y » : des paires (valeur d'Astro, valeur du tableau). Un nombre
    s'écrit en nombre ; rien après « = » vide la cellule."""
    paires = []
    for morceau in texte_de(texte).split(";"):
        if "=" not in morceau:
            continue
        astro, tableau = (partie.strip() for partie in morceau.split("=", 1))
        if not astro:
            continue
        valeur: Any = tableau or None
        if tableau and NOMBRE.fullmatch(tableau):
            valeur = float(tableau) if "." in tableau else int(tableau)
        paires.append((astro, valeur))
    return paires


def _intitule_reconnu(forme: str, motifs) -> bool:
    return any(forme == motif or forme.startswith(motif + " ") for motif in motifs)


def lettre(colonne: int) -> str:
    """La lettre d'une colonne par son rang : « A » pour 0, « Z » pour 25, « AA » pour 26."""
    nom, n = "", colonne + 1
    while n > 0:
        nom = chr(65 + (n - 1) % 26) + nom
        n = (n - 1) // 26
    return nom


def _rang_de_l_intitule(intitules, debut: str) -> int:
    """Le rang de la colonne dont l'intitulé commence ainsi.

    Un intitulé garde son début quand la préfecture en retouche la fin (« N° étrangers ( lien
    anef) »).
    """
    for i, intitule in enumerate(intitules):
        if nettoyer(intitule).lower().startswith(debut.lower()):
            return i
    return -1


def _sans_intitule(feuille, rang: int) -> bool:
    return est_vide(feuille.rangee(rang, 1)[0])


class Reglages:
    """Les réglages de la macro, chacun nommé par sa constante (``JETON``, ``BILAN``…), où qu'il
    soit : dans les trois onglets, ou encore dans le seul onglet d'avant, celui de cette macro ou
    celui de la macro Resana. Le plug-in MIrAI lit et écrit par elle, avant même que la synchro
    n'ait rangé un ancien onglet."""

    def __init__(self, classeur):
        self._classeur = classeur
        self._feuilles: dict[str, Any] = {}
        # La place des réglages dans un ancien onglet, et le rang de ce qui précède sa
        # correspondance (0 : aucune à reprendre) ; ``None`` quand les onglets sont en ordre.
        self.ancienne: dict | None = None
        self.entete = ENTETE_DE_LA_CORRESPONDANCE
        self.de_resana = False
        feuille = self.feuille(REGLAGES)
        # « Annuler » vide les onglets que la macro a créés, mais Calc les laisse là : un onglet
        # sans intitulé est à refaire.
        self.existent = feuille is not None and not _sans_intitule(feuille, PREFECTURE[1])
        if self.existent:
            self._reconnaitre(feuille)

    def _reconnaitre(self, feuille) -> None:
        def a(rang: int) -> str:
            return texte_de(feuille.rangee(rang, 1)[0]).strip()

        if a(PREFECTURE[1]) == "Préfecture":
            return
        # « Connexion » : un intitulé que seule la macro Resana écrit.
        self.de_resana = a(2) == "Connexion" or a(30) == TITRE_DE_LA_CORRESPONDANCE
        proposee_ici = a(21) == TITRE_DE_LA_CORRESPONDANCE
        if not self.de_resana:
            self.ancienne = ANCIENNE_DE_LIBREOFFICE
            self.entete = 21 if proposee_ici else 0
        elif proposee_ici:
            # Cette macro a proposé la sienne par-dessus celle de Resana : les deux se mêlent,
            # aucune n'est sûre.
            self.ancienne, self.entete = ANCIENNE_COMMUNE, 0
        else:
            self.ancienne = ANCIENNE_DE_RESANA
            self.entete = 30 if a(30) == TITRE_DE_LA_CORRESPONDANCE else 0

    def feuille(self, nom: str):
        if self._feuilles.get(nom) is None:
            self._feuilles[nom] = self._classeur.feuille(nom)
        return self._feuilles[nom]

    def _place(self, cellule: tuple[str, int, int]) -> tuple[Any, int, int]:
        if self.ancienne is None:
            return self.feuille(cellule[0]), cellule[1], cellule[2]
        if cellule not in self.ancienne:
            return None, 0, 0
        return self.feuille(REGLAGES), *self.ancienne[cellule]

    def valeur(self, cellule: tuple[str, int, int]):
        feuille, rang, colonne = self._place(cellule)
        return None if feuille is None else feuille.rangee(rang, colonne + 1)[colonne]

    def texte(self, cellule: tuple[str, int, int]) -> str:
        return texte_de(self.valeur(cellule)).strip()

    def ecrire(self, cellule: tuple[str, int, int], valeur) -> None:
        feuille, rang, colonne = self._place(cellule)
        if feuille is not None:
            feuille.ecrire(rang, colonne, valeur)

    def colorer(self, cellule: tuple[str, int, int], rvb) -> None:
        feuille, rang, colonne = self._place(cellule)
        if feuille is not None:
            feuille.colorer(rang, colonne, rvb)

    def cacher_le_jeton(self) -> None:
        """Le jeton ne s'affiche pas dans sa cellule (format « ;;; ») : il reste lisible dans la
        ligne de saisie de qui la sélectionne, ce n'est pas un secret gardé."""
        feuille, rang, colonne = self._place(JETON)
        if feuille is not None:
            feuille.masquer_valeur(rang, colonne)

    def montrer_la_technique(self, visible: bool) -> None:
        """L'onglet technique ne se montre que pour y saisir un jeton ou une adresse."""
        feuille = self.feuille(TECHNIQUE)
        if feuille is not None:
            feuille.montrer(visible)

    def a_une_correspondance(self) -> bool:
        ligne = self.feuille(REGLAGES).rangee(self.entete, 1) if self.entete else [None]
        return texte_de(ligne[0]).strip() == TITRE_DE_LA_CORRESPONDANCE

    def correspondance(self, lignes: int) -> list[tuple[int, list]]:
        """Les lignes de la correspondance : leur rang, puis la colonne d'Astro, celle du tableau
        et les traductions."""
        feuille = self.feuille(REGLAGES)
        rangs = range(self.entete + 1, self.entete + 1 + lignes)
        return [(rang, feuille.rangee(rang, 3)) for rang in rangs]


class Tableur:
    """Ce que le déroulé demande au classeur, le portage de ``resana/adaptateur.js``.

    Écrit contre les gestes d'une feuille (``FeuilleUno`` plus bas, une feuille en mémoire dans
    les tests), rangs comptés de 1 et colonnes de 0 : ``rangee``, ``colonne``,
    ``derniere_ligne``, ``derniere_colonne``, ``occupee``, ``ecrire`` (un texte reste un texte,
    jamais une formule), ``ecrire_formule``, ``ecrire_date``, ``vider``, ``colorer``, ``lier``,
    ``masquer_colonne``.

    Deux tableaux : celui d'Astro, ses colonnes à leur place en ligne 1 (sections 2 à 5 du
    contrat) ; ou un tableau existant aux colonnes différentes, lu par la correspondance de
    l'onglet « Astro » (section 6). Le déroulé et la fusion ne voient jamais la différence : ils
    parlent des colonnes d'Astro par leur rang, que ``_place`` traduit en colonne de la feuille.
    """

    def __init__(self, classeur, reglages, maintenant):
        self._classeur = classeur
        self._reglages = reglages
        self._maintenant = maintenant
        self._feuille: Any = None
        self._colonnes: list[str] = []
        self._juridiction = self._numero = self._etranger = -1
        self._changement = self._memoire = -1
        self._presentes: dict[str, int] = {}
        self._derniere = 1
        # La ligne des intitulés, la colonne de la feuille de chaque colonne d'Astro (-1 : aucune).
        self._entete = 1
        self._place: list[int] = []
        # Tableau aux colonnes différentes : ses intitulés et ses traductions par colonne
        # d'Astro, la juridiction par défaut, l'écriture de chaque tribunal dans le tableau.
        self._nom_de_la_feuille = ""
        self._correspondance = False
        self._intitules: list[str] = []
        self._traductions: dict[int, list[tuple[str, Any]]] = {}
        self._defaut = ""
        self._ecriture_des_juridictions: dict[str, Any] = {}
        self.cree_les_absentes = True
        # La sûreté (section 7 du contrat) : les lignes sans juridiction par leur n°, les clés en
        # double (aucune de leurs lignes n'est tenue), les colonnes d'Astro qui portent une
        # formule sur la ligne lue, ce que le bilan doit dire en plus, et le journal d'une
        # simulation (``None`` : rien n'est noté).
        self._sans_juridiction: dict[str, list[int]] = {}
        self._doublons: dict[str, list[int]] = {}
        self._sans_memoire: set[str] = set()
        self._formules: set[int] = set()
        self.remarques: list[str] = []
        self.journal: list[dict] | None = None
        # Une mémoire écartée : sa ligne est relue comme au premier jour, par la remontée.
        self.a_rattraper = False
        # Les colonnes qui bougent : ce que la macro en a noté, celles qui reviennent (leurs lignes
        # sont à relire même sans numéro nouveau), et les mémoires lues pour les reconnaître.
        self._suivies: dict = {"absentes": [], "intitules": {}}
        self._revenues: set[str] = set()
        self._memoires_lues: list[dict] | None = None

    # -- l'onglet « Astro » --

    message_reconstruit = (
        f"Astro a été reconstruit : pour repartir, vider B{GENERATION[1]} à B{REMONTEE[1]} de "
        f"l'onglet {AFFICHER_LA_TECHNIQUE}. Les lignes du tableau restent."
    )
    message_jeton_refuse = (
        f"Jeton refusé par Astro : le remplacer en B{JETON[1]} de l'onglet {AFFICHER_LA_TECHNIQUE}."
    )

    def texte(self, cellule: tuple[str, int, int]) -> str:
        return self._reglages.texte(cellule)

    def lire_etat(self) -> dict:
        saisie = self._reglages.valeur(DEPUIS)
        # Calc change « 01/12/2026 » en date dès la saisie : un nombre y est son n° de série.
        depuis = date_iso(date_de_serie(saisie) if est_nombre(saisie) else saisie)
        if depuis is None:
            raise Arret(
                f"Date illisible en B{DEPUIS[1]} de l'onglet « {REGLAGES} » : écrire JJ/MM/AAAA."
            )
        return {
            "generation": self.texte(GENERATION),
            "curseur": self.lire_curseur(),
            "remontee": self.texte(REMONTEE),
            "depuis": depuis,
        }

    def ecrire_etat(self, *, generation=None, curseur=None, remontee=None) -> None:
        # Une génération ou une suite faite de chiffres (« 12345678 », « 5e12 ») reste un texte.
        if generation is not None:
            self._reglages.ecrire(GENERATION, texte_de(generation))
        if curseur is not None:
            self._reglages.ecrire(CURSEUR, curseur)
        if remontee is not None:
            self._reglages.ecrire(REMONTEE, texte_de(remontee))

    def lire_curseur(self) -> int:
        chiffres = re.match(r"[0-9]+", self.texte(CURSEUR))
        return int(chiffres[0]) if chiffres else 0

    def lire_temoin(self) -> str:
        return self.texte(TEMOIN)

    def ecrire_temoin(self, texte: str) -> None:
        self._reglages.ecrire(TEMOIN, texte)

    def dire(self, message: str, reussie: bool) -> None:
        """Le résultat sur fond vert quand la synchro a abouti, rouge sinon."""
        self._reglages.ecrire(QUAND, self._maintenant().strftime("%d/%m/%Y %H:%M"))
        self._reglages.ecrire(BILAN, message)
        self._reglages.colorer(BILAN, VERT if reussie else ROUGE)

    def avancer(self, message: str) -> None:
        """Où en est la synchro, sur fond jaune."""
        self._reglages.ecrire(BILAN, message)
        self._reglages.colorer(BILAN, EN_COURS)

    # -- la feuille des lignes --

    def preparer(self, colonnes, nom_de_la_feuille, lignes=()) -> None:
        """``lignes`` : celles du premier lot, qui disent la juridiction à proposer par défaut."""
        self._colonnes = list(colonnes)
        self._juridiction = _rang_de_l_intitule(self._colonnes, "Juridiction")
        self._numero = _rang_de_l_intitule(self._colonnes, "N° dossier TR")
        self._etranger = _rang_de_l_intitule(self._colonnes, "N° étrangers")
        if self._juridiction < 0 or self._numero < 0:
            raise Arret("Cette macro ne connaît pas les colonnes qu'Astro rend : la mettre à jour.")
        self._verifier_les_colonnes_d_astro()
        if self._reglages.a_une_correspondance():
            self._lire_la_correspondance()
        else:
            self._feuille = self._feuille_d_astro(nom_de_la_feuille)
            if self._feuille is None:
                raise Arret("Aucun onglet où écrire les lignes.")
            if not self._est_le_tableau_d_astro():
                self._refuser_une_cle_perdue()
                self._proposer_la_correspondance(nom_de_la_feuille, lignes)
            self._refuser_une_feuille_protegee()
            self._suivies = lire_les_suivies(self.texte(COLONNES_SUIVIES))
            self._placer_par_intitule()
            self._verifier_les_colonnes_tenues()
            self._retrouver_les_colonnes()
        self._indexer(reparer=True)
        self._oublier_les_revenues_vides()
        self._dire_les_doublons()
        seule = self._seule_tenue(self._feuille_tenue())
        if seule:
            self.remarques.append(seule)

    def _feuille_tenue(self) -> str:
        """Le nom de la feuille que la macro met à jour."""
        if self._correspondance:
            return self.texte(ONGLET)
        return self._nom_de_la_feuille

    def _seule_tenue(self, tenue: str) -> str:
        """Ce que l'agent doit savoir quand d'autres feuilles du classeur portent aussi un n° de
        dossier : la macro n'en tient qu'une, et il croirait tout le classeur à jour."""
        autres = [
            nom
            for nom in self._classeur.feuilles()
            if nom != tenue
            and nom not in ONGLETS_DE_LA_MACRO
            and self._porte_des_dossiers(self._classeur.feuille(nom))
        ]
        if not autres:
            return ""
        citees = ", ".join(f"« {nom} »" for nom in autres[:AUTRES_FEUILLES_CITEES])
        reste = len(autres) - AUTRES_FEUILLES_CITEES
        return f"seule la feuille « {tenue} » est mise à jour, pas {citees}" + (
            f" ni {pluriel(reste, 'autre')}" if reste > 0 else ""
        )

    def _porte_des_dossiers(self, feuille) -> bool:
        dernier = feuille.derniere_ligne()
        return any(
            self._numero in self._deviner(feuille, entete)
            for entete in range(1, min(LIGNES_D_INTITULES_ESSAYEES + 1, dernier))
        )

    def _feuille_d_astro(self, nom_de_la_feuille):
        self._nom_de_la_feuille = nom_de_la_feuille or ""
        feuille = self._classeur.feuille(nom_de_la_feuille) if nom_de_la_feuille else None
        if feuille is None:
            # Le classeur d'une préfecture ne nomme pas toujours son onglet comme Astro : le
            # premier qui n'est pas à la macro.
            autres = [nom for nom in self._classeur.feuilles() if nom not in ONGLETS_DE_LA_MACRO]
            self._nom_de_la_feuille = autres[0] if autres else ""
            feuille = self._classeur.feuille(autres[0]) if autres else None
        return feuille

    def _est_le_tableau_d_astro(self) -> bool:
        """Une feuille neuve, ou les deux colonnes de la clé sous leur intitulé d'Astro en ligne 1,
        où qu'elles soient : le tableau d'Astro, dont chaque colonne se retrouve par son
        intitulé (section 7 du contrat)."""
        intitules = self._feuille.rangee(1, COLONNES_LUES)
        if all(intitule is None for intitule in intitules):
            # Neuve seulement si rien n'est écrit plus bas : une feuille dont les intitulés ne
            # sont pas en ligne 1 n'est pas une feuille vide.
            return self._feuille.derniere_ligne() <= 1
        return (
            _rang_de_l_intitule(intitules, "Juridiction") >= 0
            and _rang_de_l_intitule(intitules, "N° dossier TR") >= 0
        )

    def _refuser_une_feuille_protegee(self) -> None:
        if self._feuille.protegee():
            raise Arret(
                "L'onglet du tableau est protégé : retirer sa protection (Outils > Protéger "
                "la feuille), puis relancer. Rien n'a été écrit.",
                "PROTEGE",
            )

    def _verifier_les_colonnes_d_astro(self) -> None:
        """Astro n'ajoute de colonne qu'à la fin : la mémoire de chaque ligne range ses valeurs
        par le rang de la colonne. Une liste qui ne prolonge plus celle de la dernière synchro
        arrête tout avant la première écriture."""
        notees = _liste_notee(self.texte(COLONNES_NOTEES))
        recues = [nettoyer(intitule) for intitule in self._colonnes]
        # Les dernières peuvent manquer : Resana demande à Astro deux colonnes de plus, à la fin.
        communes = min(len(notees or []), len(recues))
        if notees is not None and recues[:communes] != notees[:communes]:
            raise Arret(
                "Astro ne rend plus les mêmes colonnes qu'à la dernière synchro : mettre la "
                "macro à jour avant de continuer. Rien n'a été écrit.",
                "COLONNES",
            )
        if notees != recues:
            self._reglages.ecrire(COLONNES_NOTEES, json.dumps(recues, ensure_ascii=False))

    def _refuser_une_cle_perdue(self) -> None:
        """Un tableau d'Astro déjà tenu, dont la juridiction ou le n° de dossier a changé de nom :
        sans eux, la macro se tromperait d'affaire. Ce n'est pas un tableau à découvrir."""
        if _liste_notee(self.texte(COLONNES_TENUES)) is None:
            return
        intitules = self._feuille.rangee(1, COLONNES_LUES)
        for nom in ("N° dossier TR", "Juridiction"):
            if _rang_de_l_intitule(intitules, nom) < 0:
                raise Arret(
                    f"La colonne « {nom} » n'est plus en ligne 1 du tableau : la remettre sous ce "
                    "nom, puis relancer. Rien n'a été écrit.",
                    "COLONNES",
                )

    def _placer_par_intitule(self) -> None:
        """La colonne de la feuille de chaque colonne d'Astro, par son intitulé en ligne 1 : une
        colonne que l'agent insère, déplace ou supprime ne décale jamais les autres. Une feuille
        neuve reçoit les colonnes d'Astro dans son ordre."""
        intitules = self._feuille.rangee(1, COLONNES_LUES)
        self._place = list(range(len(self._colonnes)))
        if all(intitule is None for intitule in intitules):
            return
        formes = [forme_d_intitule(nettoyer(intitule)) for intitule in intitules]
        debuts = {self._juridiction: "Juridiction", self._numero: "N° dossier TR"}
        if self._etranger >= 0:
            debuts[self._etranger] = "N° étrangers"
        self._place = [-1] * len(self._colonnes)
        en_double: list[tuple[int, list[int]]] = []
        for c, intitule in enumerate(self._colonnes):
            forme = forme_d_intitule(nettoyer(intitule))
            trouvees = [j for j, la_forme in enumerate(formes) if forme and la_forme == forme]
            if not trouvees:
                # L'intitulé que l'agent lui a donné depuis, reconnu à une synchro précédente.
                donne = forme_d_intitule(self._suivies["intitules"].get(nettoyer(intitule)))
                trouvees = [j for j, la_forme in enumerate(formes) if donne and la_forme == donne]
            if not trouvees and c in debuts:
                # La préfecture retouche parfois la fin de ces trois intitulés.
                debut = forme_d_intitule(debuts[c])
                trouvees = [
                    j for j, f in enumerate(formes) if f == debut or f.startswith(debut + " ")
                ]
            if len(trouvees) > 1:
                en_double.append((c, trouvees))
            self._place[c] = trouvees[0] if len(trouvees) == 1 else -1
        for c, trouvees in en_double:
            self._place[c] = self._celle_deja_suivie(c, self._colonnes[c], trouvees)

    def _verifier_les_colonnes_tenues(self) -> None:
        """Une colonne que la macro tenait et qui n'est plus en ligne 1 : renommée, elle se
        retrouve à ses valeurs ; supprimée, la synchro continue sans elle et le dit à chaque fois,
        jusqu'à ce qu'elle revienne ou que l'agent vide « Colonnes tenues »."""
        noms = [nettoyer(intitule) for intitule in self._colonnes]
        notees = _liste_notee(self.texte(COLONNES_TENUES))
        perdues = [c for c, nom in enumerate(noms) if self._place[c] < 0 and nom in (notees or [])]
        self._reprendre_les_perdues(perdues)
        if notees is None:
            absentes = self._place.count(-1)
            if absentes:
                self.remarques.append(
                    f"{pluriel(absentes, 'colonne')} d'Astro sans colonne dans ce tableau"
                )
        attendues = [nom for c, nom in enumerate(noms) if self._place[c] >= 0 or c in perdues]
        if notees != attendues:
            self._reglages.ecrire(COLONNES_TENUES, json.dumps(attendues, ensure_ascii=False))
        intitules = self._feuille.rangee(1, COLONNES_LUES)
        self._noter_les_suivies(
            perdues,
            {
                nom: nettoyer(intitules[self._place[c]])
                for c, nom in enumerate(noms)
                if self._place[c] >= 0
                and intitules[self._place[c]] is not None
                and forme_d_intitule(nettoyer(intitules[self._place[c]])) != forme_d_intitule(nom)
            },
        )

    # -- les colonnes que l'agent renomme, supprime ou double (section 7) --

    def _temoins(self, c: int) -> list[tuple[int, Any]]:
        """Les valeurs qu'Astro avait mises dans cette colonne, par rang dans la liste des lignes,
        telles que les mémoires les gardent."""
        if self._memoires_lues is None:
            intitules = self._feuille.rangee(self._entete, COLONNES_LUES)
            places = [j for j, i in enumerate(intitules) if texte_de(i).strip() == MEMOIRE]
            textes = self._valeurs_de(places[0]) if places else []
            self._memoires_lues = [(lire_memoire(texte) or {}).get("v") or {} for texte in textes]
        rang = str(c)
        return [(i, v[rang]) for i, v in enumerate(self._memoires_lues) if rang in v]

    def _valeurs_de(self, colonne: int) -> list:
        return self._feuille.colonne(colonne, self._entete + 1, self._feuille.derniere_ligne())

    def _porte_les_temoins(self, colonne: int, temoins: list[tuple[int, Any]]) -> bool:
        valeurs = self._valeurs_de(colonne)
        portees = sum(1 for i, rendue in temoins if porte_la_valeur(valeurs[i], rendue))
        return portees >= PART_RETROUVEE * len(temoins)

    def _celle_deja_suivie(self, c: int, intitule, trouvees: list[int]) -> int:
        """De deux colonnes au même intitulé, celle qui porte ce qu'Astro y avait mis. Jamais pour
        la clé, ni quand rien ne les départage : la macro ne choisit pas au hasard."""
        temoins = self._temoins(c) if c not in (self._juridiction, self._numero) else []
        bonnes = [j for j in trouvees if temoins and self._porte_les_temoins(j, temoins)]
        if len(bonnes) != 1:
            raise Arret(
                f"L'intitulé « {nettoyer(intitule)} » est en ligne {self._entete} de deux colonnes "
                f"({lettre(trouvees[0])} et {lettre(trouvees[1])}) : en renommer une, puis "
                "relancer. Rien n'a été écrit.",
                "COLONNES",
            )
        self.remarques.append(
            f"l'intitulé « {nettoyer(intitule)} » est sur plusieurs colonnes : Astro continue de "
            f"remplir la colonne {lettre(bonnes[0])}"
        )
        return bonnes[0]

    def _reprendre_les_perdues(self, perdues: list[int]) -> None:
        """Place celles des colonnes perdues qu'une seule colonne du tableau, et pour elle seule,
        permet de reconnaître ; les retire de ``perdues``. Les autres restent sans place, dites
        dans le bilan."""
        if not perdues:
            return
        intitules = self._feuille.rangee(self._entete, COLONNES_LUES)
        attendus = {forme_d_intitule(nettoyer(i)) for i in (*self._colonnes, *self._intitules)}
        candidates = [
            j
            for j, intitule in enumerate(intitules)
            if intitule is not None
            and j not in self._place
            and texte_de(intitule).strip() not in (CHANGEMENT, MEMOIRE)
            and forme_d_intitule(nettoyer(intitule)) not in attendus
        ]
        reconnues: dict[int, list[int]] = {}
        for c in perdues:
            temoins = self._temoins(c)
            valeurs = {forme_d_intitule(valeur) for _, valeur in temoins}
            if len(temoins) < TEMOINS_AU_MOINS or len(valeurs) < VALEURS_AU_MOINS:
                continue
            reconnues[c] = [j for j in candidates if self._porte_les_temoins(j, temoins)]
        prises = [j for trouvees in reconnues.values() for j in trouvees]
        for c in list(perdues):
            nom = nettoyer(self._intitules[c] if self._correspondance else self._colonnes[c])
            trouvees = reconnues.get(c, [])
            if len(trouvees) == 1 and prises.count(trouvees[0]) == 1:
                self._place[c] = trouvees[0]
                perdues.remove(c)
                self.remarques.append(
                    f"la colonne « {nom} » s'appelle maintenant « "
                    f"{nettoyer(intitules[trouvees[0]])} » : reconnue à ses valeurs, Astro "
                    "continue de la remplir"
                )
            else:
                self.remarques.append(
                    f"la colonne « {nom} » n'est plus dans le tableau : Astro ne la remplit plus. "
                    "Pour la reprendre, la remettre sous ce nom"
                )

    def _noter_les_suivies(self, perdues: list[int], intitules: dict[str, str]) -> None:
        """Une colonne laissée de côté reste notée jusqu'à la fin du rattrapage qui suit son
        retour : coupé au milieu, il reprend à la synchro suivante."""
        presentes = {nettoyer(i) for c, i in enumerate(self._colonnes) if self._place[c] >= 0}
        self._revenues = presentes & set(self._suivies["absentes"])
        if self._revenues:
            self.a_rattraper = True
        absentes = {nettoyer(self._colonnes[c]) for c in perdues} | set(self._suivies["absentes"])
        self._suivies = {"absentes": sorted(absentes), "intitules": intitules}
        self._ecrire_les_suivies()

    def _ecrire_les_suivies(self) -> None:
        texte = json.dumps(self._suivies, ensure_ascii=False) if any(self._suivies.values()) else ""
        if texte != self.texte(COLONNES_SUIVIES):
            self._reglages.ecrire(COLONNES_SUIVIES, texte)

    @property
    def relit_tout(self) -> bool:
        """Une colonne est revenue : ce qu'Astro a changé en son absence se relit, même sur une
        ligne dont le numéro n'a pas bougé."""
        return bool(self._revenues)

    def _oublier_les_revenues_vides(self) -> None:
        """Une colonne supprimée puis recréée revient sans aucune valeur : la mémoire de chaque
        ligne ferait croire que l'agent les a vidées une à une. Ce qu'elle en gardait s'oublie, et
        la relecture qui suit remplit la colonne. Une seule cellule saisie, et rien ne s'oublie.

        D'un seul geste, avant toute écriture : coupée au milieu, la relecture reprend, et une
        cellule que l'agent vide entre-temps reste vide.
        """
        if self._memoire < 0 or self._derniere <= self._entete:
            return
        premiere = self._entete + 1
        vides = [
            c
            for c, intitule in enumerate(self._colonnes)
            if self._place[c] >= 0
            and nettoyer(intitule) in self._revenues
            and all(
                est_vide(valeur)
                for valeur in self._feuille.colonne(self._place[c], premiere, self._derniere)
            )
        ]
        if not vides:
            return
        textes = self._feuille.colonne(self._memoire, premiere, self._derniere)
        oubliees = set()
        for i, texte in enumerate(textes):
            memoire = lire_memoire(texte)
            gardees = [c for c in vides if memoire and str(c) in memoire["v"]]
            if memoire is None or not gardees:
                continue
            for c in gardees:
                del memoire["v"][str(c)]
            textes[i] = ecrire_memoire(memoire)
            oubliees.update(gardees)
        if not oubliees:
            return
        self._feuille.ecrire_colonne(self._memoire, premiere, textes)
        for c in sorted(oubliees):
            nom = nettoyer(self._intitules[c] if self._correspondance else self._colonnes[c])
            self.remarques.append(f"la colonne « {nom} » est revenue vide : Astro la remplit")

    def rattrapage_fini(self) -> None:
        if self._revenues:
            restent = [n for n in self._suivies["absentes"] if n not in self._revenues]
            self._suivies["absentes"] = restent
            self._revenues = set()
            self._ecrire_les_suivies()

    def garder_les_absentes(self, r: dict, memoire: dict | None) -> None:
        """La mémoire d'une colonne sans place garde la dernière valeur écrite : à son retour, une
        cellule que l'agent n'a pas touchée se met à jour sans arbitrage."""
        if not r["memoire"] or memoire is None:
            return
        for rang, valeur in memoire["v"].items():
            if int(rang) < len(self._place) and self._place[int(rang)] < 0:
                r["memoire"]["v"].setdefault(rang, valeur)

    def _retrouver_les_colonnes(self) -> None:
        """« Astro · changement » et « Astro · mémoire » dans la ligne des intitulés, où qu'elles
        soient ; absentes, créées après le dernier intitulé (et après les colonnes d'Astro, dans
        son tableau)."""
        colonnes, feuille = self._colonnes, self._feuille
        intitules = feuille.rangee(self._entete, COLONNES_LUES)
        dernier_intitule = -1
        for c, intitule in enumerate(intitules):
            if intitule is not None:
                dernier_intitule = c
            # L'intitulé exact, où qu'il soit.
            if texte_de(intitule).strip() == CHANGEMENT and self._changement < 0:
                self._changement = c
            if texte_de(intitule).strip() == MEMOIRE and self._memoire < 0:
                self._memoire = c
        occupees = max([p for p in self._place if p >= 0], default=-1) + 1
        if dernier_intitule < 0:
            # Une feuille neuve : les intitulés d'Astro, dans son ordre.
            for c, intitule in enumerate(colonnes):
                feuille.ecrire(self._entete, c, intitule)
            dernier_intitule = len(colonnes) - 1
        suivante = max(dernier_intitule + 1, occupees)
        if self._changement < 0:
            self._changement = self._colonne_libre(suivante)
            suivante = self._changement + 1
            feuille.ecrire(self._entete, self._changement, CHANGEMENT)
        if self._memoire < 0:
            self._memoire = self._colonne_libre(max(suivante, self._changement + 1))
            feuille.ecrire(self._entete, self._memoire, MEMOIRE)
            # Personne ne lit la mémoire : sa colonne se masque à sa création.
            feuille.masquer_colonne(self._memoire)
        if self._changement in self._place or self._memoire in self._place:
            raise Arret(
                f"Les colonnes « {CHANGEMENT} » et « {MEMOIRE} » sont à déplacer après la "
                f"colonne {lettre(occupees - 1)}."
            )

    def _colonne_libre(self, depuis: int) -> int:
        """La première colonne, à partir de ``depuis``, où rien n'est écrit sous les intitulés.

        Une colonne sans intitulé porte parfois des notes de l'agent (relevé le 20/12/2026 dans
        le tableau du 83) ; une espace oubliée ne compte pas (le tableau du 13 en a, loin à
        droite de ses intitulés).
        """
        dernier = self._feuille.derniere_ligne()
        ecrite = self._feuille.derniere_colonne()
        colonne = depuis
        while colonne <= ecrite and dernier > self._entete:
            valeurs = self._feuille.colonne(colonne, self._entete + 1, dernier)
            if all(est_vide(valeur) for valeur in valeurs):
                break
            colonne += 1
        return colonne

    # -- un tableau aux colonnes différentes (section 6) --

    def _proposer_la_correspondance(self, nom_de_la_feuille, lignes) -> None:
        """Écrit dans l'onglet « Astro » la correspondance que les intitulés laissent deviner,
        puis s'arrête : l'agent la vérifie avant que rien ne s'écrive dans son tableau."""
        candidats = [nom for nom in self._classeur.feuilles() if nom not in ONGLETS_DE_LA_MACRO]
        if nom_de_la_feuille in candidats:
            candidats = [nom_de_la_feuille]
        meilleure: tuple = (-1, "", 1, {})
        for nom in candidats:
            feuille = self._classeur.feuille(nom)
            for entete in range(1, LIGNES_D_INTITULES_ESSAYEES + 1):
                trouvees = self._deviner(feuille, entete)
                score = len(trouvees) + (100 if self._numero in trouvees else 0)
                if score > meilleure[0]:
                    meilleure = (score, nom, entete, trouvees)
        _, nom, entete, trouvees = meilleure
        juridictions = []
        for ligne in lignes:
            cellules = ligne.get("cellules") or []
            if self._juridiction < len(cellules) and not est_vide(cellules[self._juridiction]):
                juridictions.append(texte_de(cellules[self._juridiction]).strip())
        defaut = max(set(juridictions), key=juridictions.count) if juridictions else ""
        reglages, feuille_astro = self._reglages, self._reglages.feuille(REGLAGES)
        _poser_la_correspondance(feuille_astro)
        reglages.ecrire(ONGLET, nom)
        reglages.ecrire(LIGNE_DES_INTITULES, entete)
        reglages.ecrire(JURIDICTION_PAR_DEFAUT, defaut)
        reglages.ecrire(CREER_LES_ABSENTES, "non")
        # Un tableau que le service tient déjà : la première synchro montre ce qu'elle ferait.
        reglages.ecrire(SIMULATION, "oui")
        for c, intitule in enumerate(self._colonnes):
            traduction = next(
                (t for d, t in TRADUCTIONS_PROPOSEES.items() if nettoyer(intitule).startswith(d)),
                "",
            )
            # Les trois cellules, même vides : rien ne reste d'une proposition précédente.
            ligne = (intitule, trouvees.get(c, ""), traduction if c in trouvees else "")
            for colonne, valeur in enumerate(ligne):
                feuille_astro.ecrire(ENTETE_DE_LA_CORRESPONDANCE + 1 + c, colonne, valeur)
        fin = ENTETE_DE_LA_CORRESPONDANCE + len(self._colonnes)
        message = PROPOSEE.format(fin=fin)
        seule = self._seule_tenue(nom)
        if seule:
            self.remarques.append(seule)
            message += f" {seule[0].upper()}{seule[1:]}."
        raise Arret(message, "CORRESPONDANCE")

    def _deviner(self, feuille, entete: int) -> dict[int, str]:
        """Les colonnes d'Astro que les intitulés de cette ligne laissent reconnaître : leur rang,
        et l'intitulé tel qu'il est écrit (une colonne du tableau ne sert qu'une fois)."""
        intitules = feuille.rangee(entete, COLONNES_LUES)
        groupes = feuille.rangee(entete - 1, COLONNES_LUES) if entete > 1 else []
        formes, groupe = [], ""
        for j, intitule in enumerate(intitules):
            if j < len(groupes) and groupes[j] is not None:
                groupe = forme_d_intitule(groupes[j])
            forme = forme_d_intitule(intitule)
            formes.append((forme, f"{groupe} {forme}".strip() if forme else ""))
        trouvees: dict[int, str] = {}
        prises: set[int] = set()
        motifs_par_rang = []
        for debut, motifs in SYNONYMES:
            rang = _rang_de_l_intitule(self._colonnes, debut)
            if rang >= 0:
                motifs_par_rang.append((rang, motifs))
        motifs_par_rang += [(c, (forme_d_intitule(i),)) for c, i in enumerate(self._colonnes)]
        for rang, motifs in motifs_par_rang:
            if rang in trouvees:
                continue
            j = self._colonne_reconnue(formes, motifs, prises, rang == self._numero)
            if j is not None:
                trouvees[rang] = " ".join(texte_de(intitules[j]).split())
                prises.add(j)
        return trouvees

    @staticmethod
    def _colonne_reconnue(formes, motifs, prises: set[int], en_premiere_instance: bool):
        """La colonne du premier motif que porte une colonne libre. Le n° de dossier n'est jamais
        celui d'une cour d'appel (« N° requête CAA »)."""
        for motif in motifs:
            for j, (forme, avec_groupe) in enumerate(formes):
                if j in prises or not forme:
                    continue
                if en_premiere_instance and COUR_D_APPEL & set(avec_groupe.split()):
                    continue
                if any(_intitule_reconnu(f, (motif,)) for f in (forme, avec_groupe)):
                    return j
        return None

    def _lire_la_correspondance(self) -> None:
        reglages = self._reglages
        nom = self.texte(ONGLET)
        self._feuille = self._classeur.feuille(nom) if nom else None
        if self._feuille is None:
            raise Arret(
                f"L'onglet « {nom} » (B{ONGLET[1]} de l'onglet « Astro ») n'est pas dans ce "
                "classeur."
            )
        entete = re.fullmatch(r"[0-9]+", self.texte(LIGNE_DES_INTITULES))
        if not entete or int(entete[0]) < 1:
            raise Arret(
                f"La ligne des intitulés (B{LIGNE_DES_INTITULES[1]} de l'onglet « Astro ») doit "
                "être un nombre : 1, 2…"
            )
        self._entete = int(entete[0])
        self._defaut = code_de_juridiction(self.texte(JURIDICTION_PAR_DEFAUT)) or ""
        self.cree_les_absentes = forme_d_intitule(self.texte(CREER_LES_ABSENTES)) == "oui"
        self._correspondance = True
        intitules = self._feuille.rangee(self._entete, COLONNES_LUES)
        formes = [forme_d_intitule(intitule) for intitule in intitules]
        self._place = [-1] * len(self._colonnes)
        self._intitules = list(self._colonnes)
        self._suivies = lire_les_suivies(self.texte(COLONNES_SUIVIES))
        perdues: list[int] = []
        lignes_de: dict[int, int] = {}
        for rang, (astro, tableau, traductions) in reglages.correspondance(
            len(self._colonnes) + LIGNES_EN_PLUS
        ):
            c = next(
                (i for i, nom_astro in enumerate(self._colonnes) if egal(nom_astro, astro)), -1
            )
            if c < 0 or est_vide(tableau):
                continue
            forme = forme_d_intitule(tableau)
            self._intitules[c] = nettoyer(tableau)
            self._traductions[c] = lire_les_traductions(traductions)
            lignes_de[c] = rang
            trouvees = [j for j, la_forme in enumerate(formes) if la_forme == forme]
            if not trouvees:
                if not self._etait_suivie(c, forme):
                    raise Arret(
                        f"La colonne « {nettoyer(tableau)} » (onglet « Astro », B{rang}) n'est pas "
                        f"en ligne {self._entete} de l'onglet « {nom} ». Rien n'a été écrit."
                    )
                perdues.append(c)
                continue
            if trouvees[0] in self._place:
                raise Arret(
                    f"La colonne « {nettoyer(tableau)} » sert deux fois dans la correspondance "
                    f"(onglet « Astro », B{rang}) : n'en garder qu'une. Rien n'a été écrit.",
                    "COLONNES",
                )
            self._place[c] = (
                trouvees[0] if len(trouvees) == 1 else self._celle_deja_suivie(c, tableau, trouvees)
            )
        manquantes = list(perdues)
        self._reprendre_les_perdues(perdues)
        if self._place[self._numero] < 0:
            raise Arret(
                "La correspondance ne dit pas quelle colonne porte le n° de dossier : la "
                "compléter dans l'onglet « Astro »."
            )
        self._refuser_une_feuille_protegee()
        for c in manquantes:
            if self._place[c] >= 0:
                # La correspondance suit le nouvel intitulé.
                self._intitules[c] = nettoyer(intitules[self._place[c]])
                reglages.ecrire((REGLAGES, lignes_de[c], 1), self._intitules[c])
        self._noter_les_suivies(
            perdues, {nettoyer(self._colonnes[c]): self._intitules[c] for c in lignes_de}
        )
        self._retrouver_les_colonnes()

    def _etait_suivie(self, c: int, forme: str) -> bool:
        """Une synchro a déjà rempli cette colonne sous cet intitulé : elle a disparu depuis. Sinon
        c'est la correspondance qui se trompe. La clé, elle, arrête toujours la synchro."""
        if c in (self._juridiction, self._numero):
            return False
        suivie = self._suivies["intitules"].get(nettoyer(self._colonnes[c]))
        # Rien de noté : une macro d'avant, dont les mémoires disent ce qu'elle remplissait.
        return forme_d_intitule(suivie) == forme if suivie else bool(self._temoins(c))

    def intitules_de_fusion(self) -> list[str]:
        """Les noms que le texte du changement donne aux colonnes : ceux du tableau. La colonne
        hors fusion garde le sien, qui la dit hors fusion."""
        if not self._correspondance:
            return self._colonnes
        return [
            astro if hors_fusion(astro) else tableau
            for astro, tableau in zip(self._colonnes, self._intitules, strict=True)
        ]

    def recevoir(self, ligne: dict, en_place, memoire=None) -> dict:
        """La ligne d'Astro telle que ce tableau l'écrirait, et ``en_place`` rapprochée d'elle.

        Rien pour une colonne sans place. Une formule seulement dans le tableau d'Astro dont les
        colonnes sont à leur place : ailleurs elle lirait d'autres colonnes que les siennes. La
        juridiction et le n° d'une ligne déjà là, tels que le tableau les écrit (la clé les a
        reconnus). Dans un tableau aux colonnes différentes, la juridiction écrite comme il
        l'écrit, et les traductions de la correspondance.

        ``en_place`` (les valeurs lues, ou ``None`` pour une ligne absente) est retouchée là où
        la fusion ne doit rien voir (section 7 du contrat) : une cellule qui porte une formule de
        l'agent, une saisie qui dit la même chose que la valeur reçue sous une autre écriture, et
        une saisie là où Astro n'a jamais rien rendu (``memoire`` n'y garde rien) : les
        observations de l'agent ne contredisent personne.
        """
        cellules = ligne.get("cellules") or []
        en_ordre = not self._correspondance and self._place == list(range(len(self._colonnes)))
        vues: list = []
        for c in range(len(self._colonnes)):
            cellule = cellules[c] if c < len(cellules) else None
            if self._place[c] < 0:
                vues.append(None)
            elif est_formule(cellule):
                vues.append(cellule if en_ordre else None)
            elif c in (self._juridiction, self._numero) and en_place is not None:
                vues.append(en_place[c])
            elif c == self._juridiction and self._correspondance:
                code = code_de_juridiction(cellule, self._defaut)
                vues.append(self._ecriture_des_juridictions.get(code, cellule))
            else:
                vues.append(self._traduire(c, cellule))
        if en_place is not None and not ligne.get("supprimee"):
            deja_rendues = (memoire or {}).get("v") or {}
            for c, cellule in enumerate(vues):
                if c >= len(en_place) or est_formule(cellule):
                    continue
                jamais_remplie = normer(cellule) is None and str(c) not in deja_rendues
                if jamais_remplie or c in self._formules or proches(en_place[c], cellule):
                    en_place[c] = normer(cellule)
        return {**ligne, "cellules": vues}

    def _traduire(self, c: int, cellule):
        for astro, tableau in self._traductions.get(c, ()):
            if not est_date(cellule) and egal(cellule, astro):
                return tableau
        return cellule

    def _cle_d_astro(self, sa_cle: str) -> str:
        """La clé d'une ligne d'Astro sous la forme où celles du tableau se comparent."""
        juridiction, _, numero = sa_cle.partition("|")
        return cle_reconnue(juridiction, numero, self._defaut) or sa_cle

    @staticmethod
    def _alignee(memoire: dict | None, code: str | None, numero: str) -> bool:
        """La mémoire décrit bien la ligne où elle est posée. Sans clé (écrite par une autre
        macro, ou avant la section 7) : on ne sait pas, elle reste."""
        la_cle = (memoire or {}).get("k")
        if not la_cle:
            return True
        son_code, _, son_numero = la_cle.partition("|")
        return son_numero == numero and (code is None or son_code == code)

    def _indexer(self, reparer: bool = False) -> None:
        """Les lignes déjà là : la juridiction, le n° de dossier et la mémoire de chacune, lus en
        une fois. Une affaire sur plusieurs lignes n'est tenue sur aucune (``_doublons``). Une
        ligne sans juridiction se reconnaît par son n° seul (``_sans_juridiction``). Dans un
        tableau aux colonnes différentes, aussi la façon dont il écrit chaque tribunal : la plus
        fréquente, vide comprise (le 13 n'écrit pas le sien).

        ``reparer`` : une mémoire posée sur la ligne d'une autre affaire (un tri qui n'a pas
        emporté la colonne masquée) retourne sur sa ligne, et une mémoire sans clé reçoit celle
        de sa ligne."""
        premiere = self._entete + 1
        dernier = self._feuille.derniere_ligne()
        sans_colonne = [None] * max(0, dernier - premiere + 1)
        place_juridiction = self._place[self._juridiction]
        juridictions = (
            self._feuille.colonne(place_juridiction, premiere, dernier)
            if place_juridiction >= 0
            else sans_colonne
        )
        numeros = self._feuille.colonne(self._place[self._numero], premiere, dernier)
        memoires = (
            self._feuille.colonne(self._memoire, premiere, dernier)
            if self._memoire >= 0
            else sans_colonne
        )
        defaut = self._defaut or self._seul_tribunal(juridictions, numeros)
        self._presentes = {}
        self._sans_juridiction = {}
        self._sans_memoire = set()
        self._derniere = self._entete
        rangs: dict[str, list[int]] = {}
        lignes: list[tuple[int, str | None, str, dict | None, Any]] = []
        ecritures: dict[str, dict] = {}
        # Les mémoires posées sur une ligne qui n'est celle d'aucune affaire (vide, ou d'une autre
        # juridiction) : un tri a pu les y laisser.
        perdues: list[tuple[int, Any]] = []
        for i, numero in enumerate(numeros):
            rang = i + premiere
            if est_vide(numero):
                if isinstance(memoires[i], str) and not est_vide(memoires[i]):
                    perdues.append((rang, memoires[i]))
                continue
            self._derniere = rang
            le_numero = numero_de_dossier(numero)
            sans_tribunal = est_vide(juridictions[i]) or forme_d_intitule(juridictions[i]) in (
                "ta",
                "tribunal administratif",
            )
            code = code_de_juridiction(juridictions[i], defaut)
            texte = memoires[i] if isinstance(memoires[i], str) else None
            if code is None and not sans_tribunal:
                # Une cour d'appel, une autre juridiction : jamais une affaire d'Astro.
                if not est_vide(texte):
                    perdues.append((rang, texte))
                continue
            lignes.append((rang, code, le_numero, lire_memoire(texte), texte))
            if code is None:
                self._sans_juridiction.setdefault(le_numero, []).append(rang)
                continue
            sa_cle = f"{code}|{le_numero}"
            rangs.setdefault(sa_cle, []).append(rang)
            ecrit = None if est_vide(juridictions[i]) else nettoyer(juridictions[i])
            comptes = ecritures.setdefault(code, {})
            comptes[ecrit] = comptes.get(ecrit, 0) + 1
        self._doublons = {sa_cle: r for sa_cle, r in rangs.items() if len(r) > 1}
        # Le même n° sur plusieurs lignes sans juridiction : en double aussi, sous « |n° ».
        for le_numero, r in self._sans_juridiction.items():
            if len(r) > 1:
                self._doublons["|" + le_numero] = r
        self._presentes = {sa_cle: r[0] for sa_cle, r in rangs.items() if len(r) == 1}
        self._ecriture_des_juridictions = {
            code: max(comptes, key=comptes.__getitem__) for code, comptes in ecritures.items()
        }
        if reparer:
            lignes = self._reparer_les_memoires(lignes, perdues, premiere, memoires)
        for _rang, code, le_numero, memoire, _texte in lignes:
            if memoire is None:
                self._sans_memoire.add(f"{code or ''}|{le_numero}")

    @staticmethod
    def _seul_tribunal(juridictions, numeros) -> str:
        """Le tribunal d'un tableau qui n'en nomme qu'un : celui d'une ligne qui n'en dit pas."""
        codes = {
            code_de_juridiction(juridiction)
            for juridiction, numero in zip(juridictions, numeros, strict=True)
            if not est_vide(numero) and not est_vide(juridiction)
        }
        codes.discard(None)
        return next(iter(codes)) if len(codes) == 1 else ""

    def _reparer_les_memoires(
        self, lignes: list, perdues: list, premiere: int, memoires: list
    ) -> list:
        """Chaque mémoire sur la ligne de son affaire (section 7 du contrat). La colonne est
        récrite d'un seul geste : coupée au milieu, la remise en ordre perdrait les mémoires
        qu'elle n'a pas encore reposées."""
        memoires = list(memoires)
        avant = list(memoires)
        egarees: dict[str, Any] = {}
        for _rang, code, le_numero, memoire, texte in lignes:
            if not self._alignee(memoire, code, le_numero):
                egarees.setdefault(memoire["k"], texte)
        remises = 0
        for rang, texte in perdues:
            la_cle = (lire_memoire(texte) or {}).get("k")
            if la_cle:
                egarees.setdefault(la_cle, texte)
            memoires[rang - premiere] = None
            remises += 1
        reparees = []
        for rang, code, le_numero, memoire, texte in lignes:
            alignee = self._alignee(memoire, code, le_numero)
            if not alignee or (memoire is None and egarees):
                candidates = [
                    k
                    for k in egarees
                    if k.partition("|")[2] == le_numero and code in (None, k.partition("|")[0])
                ]
                retrouvee = egarees[candidates[0]] if len(candidates) == 1 else None
                if not alignee or retrouvee is not None:
                    texte = retrouvee
                    memoire = lire_memoire(texte)
                    memoires[rang - premiere] = texte
                    remises += 1
                    self.a_rattraper = True
            elif memoire is not None and not memoire.get("k") and code is not None:
                memoire["k"] = f"{code}|{le_numero}"
                memoires[rang - premiere] = ecrire_memoire(memoire)
            reparees.append((rang, code, le_numero, memoire, texte))
        if memoires != avant:
            self._feuille.ecrire_colonne(self._memoire, premiere, memoires)
        if remises:
            self.remarques.append(
                f"{pluriel(remises, 'mémoire')} de ligne remise{'s' if remises > 1 else ''} en "
                "ordre (un tri sans la colonne « Astro · mémoire » ?)"
            )
        return reparees

    def _dire_les_doublons(self) -> None:
        """Une affaire sur plusieurs lignes : aucune n'est tenue, chacune le dit une fois."""
        jour = jour_de(self._maintenant())
        for rangs in self._doublons.values():
            for rang in rangs:
                autres = ", ".join(str(r) for r in rangs if r != rang)
                en_place = texte_de(
                    self._feuille.rangee(rang, self._changement + 1)[self._changement]
                )
                if "Doublon ·" in en_place:
                    continue
                texte = f"Doublon · {jour} : même dossier que la ligne {autres}, non tenue"
                self._feuille.ecrire(rang, self._changement, empiler(texte, en_place))
        if self._doublons:
            lignes = sum(len(rangs) for rangs in self._doublons.values())
            self.remarques.append(
                f"{pluriel(len(self._doublons), 'dossier')} en double "
                f"({pluriel(lignes, 'ligne')} non tenue{'s' if lignes > 1 else ''}, dites dans "
                f"« {CHANGEMENT} »)"
            )

    def est_gelee(self, sa_cle: str) -> bool:
        """L'affaire est sur plusieurs lignes du tableau : la macro ne choisit pas laquelle."""
        la_cle = self._cle_d_astro(sa_cle)
        if la_cle in self._doublons:
            return True
        numero = la_cle.partition("|")[2]
        return la_cle not in self._presentes and len(self._sans_juridiction.get(numero, [])) > 1

    def empreinte(self) -> str:
        """Ce qui, dans le tableau, attend peut-être une ligne qu'Astro a déjà rendue : les
        lignes reconnues sans mémoire et les dossiers en double. Quand elle change, la remontée
        se rejoue (section 7 du contrat)."""
        self._indexer()
        attendues = sorted(self._sans_memoire) + sorted("=" + k for k in self._doublons)
        if not attendues:
            return ""
        condense = hashlib.sha256("\n".join(attendues).encode("utf-8")).hexdigest()[:12]
        return f"{len(attendues)} · {condense}"

    def lire_empreinte(self) -> str:
        return self.texte(RATTRAPAGE)

    def ecrire_empreinte(self, empreinte: str) -> None:
        self._reglages.ecrire(RATTRAPAGE, empreinte)

    def rang_de(self, sa_cle: str) -> int | None:
        la_cle = self._cle_d_astro(sa_cle)
        rang = self._presentes.get(la_cle)
        if rang is not None:
            return rang
        # Une ligne sans juridiction, seule à porter ce n° : c'est elle.
        candidates = self._sans_juridiction.get(la_cle.partition("|")[2], [])
        if len(candidates) != 1:
            return None
        self._presentes[la_cle] = candidates[0]
        return candidates[0]

    def lire_ligne(self, rang: int) -> dict:
        """Les cellules de la ligne, lues en une fois, mémoire et changement comprises ; les
        valeurs rangées comme les colonnes d'Astro."""
        largeur = max([*self._place, self._changement, self._memoire]) + 1
        lues = self._feuille.rangee(rang, largeur)
        formules = self._feuille.formules_de(rang, largeur)
        self._formules = {c for c, p in enumerate(self._place) if p >= 0 and formules[p]}
        memoire, changement = texte_de(lues[self._memoire]), texte_de(lues[self._changement])
        return {
            "valeurs": [lues[p] if p >= 0 else None for p in self._place],
            "memoire": memoire,
            "changement": changement,
            "en_cours": changement == CREATION_EN_COURS and est_vide(memoire),
        }

    def _ecrire(self, rang: int, colonne: int, recue) -> None:
        if est_formule(recue):
            # Le tableau porte souvent déjà ses formules sur ses lignes vides : elles restent,
            # même quand leur résultat est vide.
            if not self._feuille.occupee(rang, colonne):
                formule = "=" + recue["formule"].replace("{r}", str(rang))
                self._feuille.ecrire_formule(rang, colonne, formule)
        elif est_date(recue):
            self._feuille.ecrire_date(rang, colonne, recue["date"])
        else:
            self._feuille.ecrire(rang, colonne, recue)

    def _lier(self, rang: int, c: int, lien, recue) -> None:
        """Le n° de dossier mène à Télérecours, le n° étranger à l'ANEF.

        Le lien ne se pose que sur une cellule que la macro vient d'écrire : sur une saisie de
        l'agent, il porterait un autre n° que le sien.
        """
        if not lien or c < 0 or self._place[c] < 0 or normer(recue) is None:
            return
        self._feuille.lier(rang, self._place[c], lien, texte_de(normer(recue)))

    def appliquer(self, rang: int | None, r: dict, ligne: dict) -> int:
        la_cle = self._cle_d_astro(ligne["cle"])
        self._noter(rang, la_cle, r, ligne)
        if rang is None:
            # Juste sous la dernière affaire. Ce qui suit (un total, des notes, une ligne
            # commencée sans n°) descend d'une ligne : rien ne s'écrit par-dessus.
            rang = self._derniere + 1
            if not self._libre(rang):
                self._feuille.inserer_ligne(rang)
            self._feuille.ecrire(rang, self._changement, CREATION_EN_COURS)
            self._derniere = rang
            self._presentes[la_cle] = rang
        if r["memoire"]:
            r["memoire"]["k"] = la_cle
        ecrites = set()
        # Le n° d'abord, puis la juridiction : une ligne coupée en cours d'écriture se reconnaît
        # à la synchro suivante (par son n° seul s'il le faut), qui la reprend.
        ordre = {self._numero: 0, self._juridiction: 1}
        la_cle_d_abord = sorted(r["ecritures"], key=lambda e: ordre.get(e["colonne"], 2))
        for ecriture in la_cle_d_abord:
            self._ecrire(rang, self._place[ecriture["colonne"]], ecriture["cellule"])
            ecrites.add(ecriture["colonne"])
        for colonne in r["effacements"]:
            self._feuille.vider(rang, self._place[colonne])
        for colonne in r["couleurs"]["modifiees"]:
            self._feuille.colorer(rang, self._place[colonne], JAUNE)
        for colonne in r["couleurs"]["a_arbitrer"]:
            self._feuille.colorer(rang, self._place[colonne], ORANGE)
        if r["memoire"]:
            self._feuille.ecrire(rang, self._memoire, ecrire_memoire(r["memoire"]))
        if r["changement"] is not None:
            self._feuille.ecrire(rang, self._changement, r["changement"])
        cellules = ligne.get("cellules") or []
        if self._numero in ecrites:
            self._lier(rang, self._numero, ligne.get("lien"), cellules[self._numero])
        if self._etranger in ecrites:
            self._lier(rang, self._etranger, ligne.get("lien_anef"), cellules[self._etranger])
        return rang

    def _libre(self, rang: int) -> bool:
        """La ligne ne porte rien, ou seulement la marque d'une création coupée avant son n°."""
        if self._feuille.ligne_vide(rang):
            return True
        lues = self._feuille.rangee(rang, max(COLONNES_LUES, self._changement + 1))
        return [v for v in lues if not est_vide(v)] == [CREATION_EN_COURS]

    def _noter(self, rang: int | None, la_cle: str, r: dict, ligne: dict) -> None:
        """Dans le journal d'une simulation : ce que la fusion ferait de cette ligne, cellule
        par cellule, avec la valeur en place et celle d'Astro."""
        if self.journal is None or r["action"] not in (
            "creee",
            "modifiee",
            "a_arbitrer",
            "retiree",
        ):
            return
        numero = la_cle.partition("|")[2]
        if rang is None:
            self.journal.append({"rang": self._derniere + 1, "dossier": numero, "quoi": "Nouvelle"})
            return
        if r["action"] == "retiree":
            self.journal.append({"rang": rang, "dossier": numero, "quoi": "Retirée d'Astro"})
            return
        cellules = ligne.get("cellules") or []
        largeur = max(self._place) + 1
        en_place = self._feuille.rangee(rang, largeur)
        intitules = self.intitules_de_fusion()
        gestes = [("Remplie ou modifiée", e["colonne"]) for e in r["ecritures"]]
        gestes += [("Vidée", c) for c in r["effacements"]]
        gestes += [("À arbitrer", c) for c in r["couleurs"]["a_arbitrer"]]
        for quoi, c in gestes:
            cellule = cellules[c] if c < len(cellules) else None
            if est_formule(cellule):
                continue
            avant = en_place[self._place[c]]
            if quoi == "Remplie ou modifiée":
                quoi = "Remplie" if est_vide(avant) else "Modifiée"
            self.journal.append(
                {
                    "rang": rang,
                    "dossier": numero,
                    "quoi": quoi,
                    "colonne": intitules[c],
                    "avant": avant,
                    "astro": montrer(cellule) if normer(cellule) is not None else None,
                }
            )

    def nettoyer_les_vus(self) -> None:
        """L'agent a effacé « Astro · changement » : il a vu, les couleurs de la ligne s'en vont."""
        premiere = self._entete + 1
        if self._derniere < premiere:
            return
        changements = self._feuille.colonne(self._changement, premiere, self._derniere)
        memoires = self._feuille.colonne(self._memoire, premiere, self._derniere)
        for i, texte in enumerate(memoires):
            if not isinstance(texte, str) or '"c"' not in texte or not est_vide(changements[i]):
                continue
            memoire = lire_memoire(texte)
            if not memoire or not memoire.get("c"):
                continue
            # La mémoire range les couleurs par colonne d'Astro.
            for colonne in memoire.pop("c"):
                if colonne < len(self._place) and self._place[colonne] >= 0:
                    self._feuille.colorer(i + premiere, self._place[colonne], None)
            self._feuille.ecrire(i + premiere, self._memoire, ecrire_memoire(memoire))

    def fin_de_lot(self) -> None:
        """Rien à poser : chaque geste s'écrit dans le classeur au moment où il est fait."""


def _poser_la_correspondance(feuille) -> None:
    """Le bas de l'onglet « Astro » : les colonnes reliées d'un tableau existant, sans valeur."""
    feuille.ecrire(TITRE_DES_COLONNES, 0, "Colonnes reliées")
    feuille.presenter(TITRE_DES_COLONNES, 0, gras=True)
    for (_, rang, _), libelle in LIBELLES_DE_LA_CORRESPONDANCE:
        feuille.ecrire(rang, 0, libelle)
        feuille.presenter(rang, 1)
    for colonne, intitule in enumerate(ENTETES_DE_LA_CORRESPONDANCE):
        feuille.ecrire(ENTETE_DE_LA_CORRESPONDANCE, colonne, intitule)
        feuille.presenter(ENTETE_DE_LA_CORRESPONDANCE, colonne, gras=True)
    feuille.elargir(2, 50)


def _creer_un_onglet(classeur, nom: str) -> None:
    """Un des trois onglets, ses intitulés posés ; le journal et la technique à côté d'« Astro »."""
    feuilles = classeur.feuilles()
    apres = [n for n in ONGLETS_DE_LA_MACRO[: ONGLETS_DE_LA_MACRO.index(nom)] if n in feuilles]
    if nom in feuilles:
        feuille = classeur.recreer_feuille(nom)
    else:
        feuille = classeur.creer_feuille(nom, feuilles.index(apres[-1]) + 1 if apres else None)
    if nom == JOURNAL:
        for c, intitule in enumerate(TITRES_DU_JOURNAL):
            feuille.ecrire(1, c, intitule)
            feuille.presenter(1, c, gras=True)
            feuille.elargir(c, LARGEURS_DU_JOURNAL[c])
        return
    feuille.ecrire(1, 0, TITRES[nom])
    feuille.presenter(1, 0, gras=True)
    for (onglet, rang, _), libelle in LIBELLES:
        if onglet == nom:
            feuille.ecrire(rang, 0, libelle)
    feuille.elargir(0, 48)
    feuille.elargir(1, 60)
    if nom == REGLAGES:
        # Le résultat est une phrase, parfois longue : elle se lit en entier.
        feuille.presenter(BILAN[1], BILAN[2], a_la_ligne=True)


def _preparer_les_onglets(classeur) -> Reglages:
    """Les trois onglets, ceux qui manquent créés ; la simulation éteinte et la copie avant
    d'écrire allumée tant que l'agent n'en dit rien."""
    for nom in (REGLAGES, JOURNAL, TECHNIQUE):
        feuille = classeur.feuille(nom)
        if feuille is None or _sans_intitule(feuille, 1):
            _creer_un_onglet(classeur, nom)
    reglages = Reglages(classeur)
    for cellule, defaut in ((SIMULATION, "non"), (COPIE, "oui")):
        if not reglages.texte(cellule):
            reglages.ecrire(cellule, defaut)
    return reglages


def _en_date(valeur, forme: str):
    """Une date que le tableur a changée en nombre, dans l'écriture de la macro."""
    if not est_nombre(valeur):
        return valeur
    return f"{datetime.datetime(1899, 12, 30) + datetime.timedelta(days=valeur):{forme}}"


def _ancien_journal(anciens: Reglages) -> list[list]:
    """Les synchros notées dans l'ancien onglet, à droite des réglages : en G4 pour cette macro ;
    en E4 pour Resana, qui ne notait que des durées."""
    feuille, notees = anciens.feuille(REGLAGES), []
    premiere = 4 if anciens.de_resana else 6
    for rang in range(4, 24):
        ligne = feuille.rangee(rang, premiere + 9)[premiere:]
        if est_vide(ligne[0]) or texte_de(feuille.rangee(3, premiere + 1)[premiere]) not in (
            "Date",
            "Lancée le",
        ):
            break
        ligne[0] = _en_date(ligne[0], "%d/%m/%Y %H:%M")
        if anciens.de_resana:
            ligne = [ligne[0], "Synchro (Resana)", None, None, None, None, ligne[1], None, ligne[8]]
        notees.append(ligne)
    return notees


def _ranger_l_ancien_onglet(classeur, anciens: Reglages) -> Reglages:
    """L'onglet unique d'avant, de cette macro ou de Resana, rangé dans les trois : rien de ce
    que l'agent avait réglé ne se perd, et la synchro reprend où elle en était."""
    valeurs = {cellule: anciens.valeur(cellule) for cellule in anciens.ancienne or {}}
    valeurs[DEPUIS] = _en_date(valeurs[DEPUIS], "%d/%m/%Y")
    valeurs[QUAND] = _en_date(valeurs[QUAND], "%d/%m/%Y %H:%M")
    if anciens.de_resana and COLONNES_NOTEES in valeurs:
        valeurs[COLONNES_NOTEES] = _colonnes_de_resana(valeurs[COLONNES_NOTEES])
    correspondance = []
    if anciens.entete:
        # Resana peut en avoir une soixantaine ; la première ligne vide finit la liste.
        for _, ligne in anciens.correspondance(200):
            if est_vide(ligne[0]):
                break
            correspondance.append(ligne)
    notees = _ancien_journal(anciens)
    _creer_un_onglet(classeur, REGLAGES)
    reglages = _preparer_les_onglets(classeur)
    if correspondance:
        _poser_la_correspondance(reglages.feuille(REGLAGES))
        for i, ligne in enumerate(correspondance, start=ENTETE_DE_LA_CORRESPONDANCE + 1):
            for c, valeur in enumerate(ligne):
                if not est_vide(valeur):
                    reglages.ecrire((REGLAGES, i, c), valeur)
    for cellule, valeur in valeurs.items():
        # Sans correspondance à reprendre, son onglet et sa ligne d'intitulés n'ont pas de sens.
        sans_objet = not correspondance and cellule in SEULEMENT_AVEC_UNE_CORRESPONDANCE
        if not est_vide(valeur) and not sans_objet:
            reglages.ecrire(cellule, valeur)
    journal = reglages.feuille(JOURNAL)
    for rang, ligne in enumerate(notees, start=journal.derniere_ligne() + 1):
        for c, valeur in enumerate(ligne):
            if not est_vide(valeur):
                journal.ecrire(rang, c, valeur)
    return reglages


SEULEMENT_AVEC_UNE_CORRESPONDANCE = tuple(cellule for cellule, _ in LIBELLES_DE_LA_CORRESPONDANCE)


def _colonnes_de_resana(texte) -> str:
    """Resana note les colonnes d'Astro avec celles qu'il a ajoutées ; seules les premières se
    comparent à celles qu'Astro rend."""
    try:
        lues = json.loads(texte_de(texte))
    except ValueError:
        return ""
    colonnes = lues.get("c") if isinstance(lues, dict) else None
    if not isinstance(colonnes, list):
        return ""
    return json.dumps([nettoyer(colonne) for colonne in colonnes], ensure_ascii=False)


class Calque:
    """Une feuille sur laquelle une simulation écrit sans toucher à la vraie : ce qu'elle écrit
    reste ici, ce qu'elle lit vient d'ici d'abord, de la vraie feuille sinon. Les mêmes gestes
    que ``FeuilleUno`` ; couleurs, largeurs et masques ne comptent pas."""

    def __init__(self, feuille=None):
        # ``None`` : une feuille que la simulation crée.
        self._feuille = feuille
        # Par (rang, colonne) du calque : la valeur écrite, ``None`` pour une cellule vidée.
        self._ecrites: dict[tuple[int, int], Any] = {}
        self._formules: set[tuple[int, int]] = set()
        # Les rangs que la simulation a insérés : la vraie feuille ne les a pas.
        self._inserees: list[int] = []

    def _reel(self, rang: int) -> int | None:
        if self._feuille is None or rang in self._inserees:
            return None
        return rang - sum(1 for inseree in self._inserees if inseree < rang)

    def derniere_ligne(self) -> int:
        reelle = self._feuille.derniere_ligne() if self._feuille is not None else 1
        ecrites = [rang for (rang, _), valeur in self._ecrites.items() if valeur is not None]
        return max([reelle + len(self._inserees), *ecrites, *(r for r, _ in self._formules)])

    def derniere_colonne(self) -> int:
        reelle = self._feuille.derniere_colonne() if self._feuille is not None else -1
        ecrites = [c for (_, c), valeur in self._ecrites.items() if valeur is not None]
        return max([reelle, *ecrites])

    def rangee(self, rang: int, largeur: int) -> list:
        reel = self._reel(rang)
        lues = self._feuille.rangee(reel, largeur) if reel else [None] * largeur
        return [self._ecrites.get((rang, c), lues[c]) for c in range(largeur)]

    def colonne(self, colonne: int, premier: int, dernier: int) -> list:
        if dernier < premier:
            return []
        reels = [self._reel(rang) for rang in range(premier, dernier + 1)]
        connus = [reel for reel in reels if reel]
        lues: dict[int, Any] = {}
        if connus:
            # Le premier rang se calcule une fois : refait à chaque ligne, il figeait Calc près de
            # trois minutes sur le tableau du 83 (49 971 lignes utilisées, mesuré le 02/01/2027).
            debut = min(connus)
            valeurs = self._feuille.colonne(colonne, debut, max(connus))
            lues = dict(enumerate(valeurs, start=debut))
        return [
            self._ecrites.get((rang, colonne), lues.get(reel))
            for rang, reel in zip(range(premier, dernier + 1), reels, strict=True)
        ]

    def formules_de(self, rang: int, largeur: int) -> list[bool]:
        reel = self._reel(rang)
        lues = self._feuille.formules_de(reel, largeur) if reel else [False] * largeur
        return [
            (rang, c) in self._formules or (lues[c] and (rang, c) not in self._ecrites)
            for c in range(largeur)
        ]

    def occupee(self, rang: int, colonne: int) -> bool:
        if (rang, colonne) in self._formules:
            return True
        if (rang, colonne) in self._ecrites:
            return self._ecrites[(rang, colonne)] is not None
        reel = self._reel(rang)
        return bool(reel and self._feuille.occupee(reel, colonne))

    def ligne_vide(self, rang: int) -> bool:
        if any(r == rang for r, _ in self._formules):
            return False
        if any(r == rang and valeur is not None for (r, _), valeur in self._ecrites.items()):
            return False
        reel = self._reel(rang)
        return not reel or self._feuille.ligne_vide(reel)

    def protegee(self) -> bool:
        return bool(self._feuille is not None and self._feuille.protegee())

    def ecrire_colonne(self, colonne: int, premier: int, valeurs: list) -> None:
        for i, valeur in enumerate(valeurs):
            self.ecrire(premier + i, colonne, "" if valeur is None else valeur)

    def ecrire(self, rang: int, colonne: int, valeur) -> None:
        self._formules.discard((rang, colonne))
        ecrite = valeur if isinstance(valeur, str) else float(valeur)
        self._ecrites[(rang, colonne)] = None if ecrite == "" else ecrite

    def ecrire_formule(self, rang: int, colonne: int, formule: str) -> None:
        self._ecrites[(rang, colonne)] = None
        self._formules.add((rang, colonne))

    def ecrire_date(self, rang: int, colonne: int, serie) -> None:
        self.ecrire(rang, colonne, serie)

    def vider(self, rang: int, colonne: int) -> None:
        self._formules.discard((rang, colonne))
        self._ecrites[(rang, colonne)] = None

    def lier(self, rang: int, colonne: int, adresse: str, texte: str) -> None:
        self.ecrire(rang, colonne, texte)

    def inserer_ligne(self, rang: int) -> None:
        def descendue(r: int) -> int:
            return r + 1 if r >= rang else r

        self._ecrites = {(descendue(r), c): v for (r, c), v in self._ecrites.items()}
        self._formules = {(descendue(r), c) for r, c in self._formules}
        self._inserees = sorted([*(descendue(r) for r in self._inserees), rang])

    def colorer(self, rang: int, colonne: int, rvb) -> None:
        """Une couleur ne change rien à ce que la simulation lit."""

    def masquer_colonne(self, colonne: int) -> None:
        """Idem."""

    def masquer_valeur(self, rang: int, colonne: int) -> None:
        """Idem."""

    def elargir(self, colonne: int, caracteres: int) -> None:
        """Idem."""

    def presenter(self, rang: int, colonne: int, *, gras=False, a_la_ligne=False) -> None:
        """Idem."""

    def montrer(self, visible: bool) -> None:
        """Idem."""


class ClasseurSimule:
    """Le classeur d'une simulation : chaque feuille sous son calque."""

    def __init__(self, classeur):
        self._classeur = classeur
        self._calques: dict[str, Calque] = {}

    def feuilles(self) -> list[str]:
        reelles = list(self._classeur.feuilles())
        return reelles + [nom for nom in self._calques if nom not in reelles]

    def feuille(self, nom: str) -> Calque | None:
        if nom not in self._calques:
            reelle = self._classeur.feuille(nom)
            if reelle is None:
                return None
            self._calques[nom] = Calque(reelle)
        return self._calques[nom]

    def creer_feuille(self, nom: str, position: int | None = None) -> Calque:
        self._calques[nom] = Calque()
        return self._calques[nom]


def _ecrire_l_apercu(classeur, journal: list[dict], bilan: dict, quand: datetime.datetime) -> None:
    """L'onglet « Astro · simulation » : le bilan, le compte par colonne, puis chaque cellule que
    la synchro toucherait, avec ce qui est dans le tableau et ce qu'Astro apporte."""
    apercu = classeur.recreer_feuille(APERCU)
    apercu.ecrire(
        1, 0, f"Simulation du {quand:%d/%m/%Y %H:%M} : rien n'a été écrit dans le tableau."
    )
    apercu.ecrire(2, 0, bilan["message"])
    comptes: dict[str, dict[str, int]] = {}
    for geste in journal:
        if "colonne" in geste:
            par_geste = comptes.setdefault(geste["colonne"], {})
            par_geste[geste["quoi"]] = par_geste.get(geste["quoi"], 0) + 1
    gestes = ("Remplie", "Modifiée", "Vidée", "À arbitrer")
    for c, titre in enumerate(("Colonne du tableau", *gestes)):
        apercu.ecrire(4, c, titre)
    rang = 5
    for colonne, par_geste in comptes.items():
        apercu.ecrire(rang, 0, colonne)
        for c, geste in enumerate(gestes, start=1):
            apercu.ecrire(rang, c, par_geste.get(geste, 0))
        rang += 1
    rang += 1
    titres = ("Ligne", "N° de dossier", "Ce que ferait la synchro", "Colonne", "Dans le tableau",
              "Dans Astro")  # fmt: skip
    for c, titre in enumerate(titres):
        apercu.ecrire(rang, c, titre)
    for geste in journal[:LIGNES_DE_L_APERCU]:
        rang += 1
        apercu.ecrire(rang, 0, geste["rang"])
        # Un texte : un n° de dossier ou une valeur ne deviennent jamais un nombre ni une formule.
        apercu.ecrire(rang, 1, texte_de(geste["dossier"]))
        apercu.ecrire(rang, 2, geste["quoi"])
        for c, nom in ((3, "colonne"), (4, "avant"), (5, "astro")):
            if not est_vide(geste.get(nom)):
                apercu.ecrire(rang, c, texte_de(geste[nom]))
    if len(journal) > LIGNES_DE_L_APERCU:
        apercu.ecrire(rang + 1, 0, f"… et {len(journal) - LIGNES_DE_L_APERCU} autres.")
    for c, largeur in enumerate((14, 16, 26, 40, 30, 30)):
        apercu.elargir(c, largeur)


def _simuler(classeur, reglages, client, maintenant, attendre) -> dict:
    """La synchro jouée sur des calques : le bilan, et le détail dans « Astro · simulation »."""
    simule = ClasseurSimule(classeur)
    tableur = Tableur(simule, Reglages(simule), maintenant)
    tableur.journal = []
    bilan = derouler(tableur, client, maintenant=maintenant, attendre=attendre)
    if bilan["motif"] == "CORRESPONDANCE":
        return bilan
    reussie = bilan["etat"] == "terminee"
    if reussie:
        _ecrire_l_apercu(classeur, tableur.journal, bilan, maintenant())
        bilan["message"] = (
            f"Simulation, rien n'a été écrit dans le tableau : {bilan['message']} Le détail est "
            f"dans l'onglet « {APERCU} ». Pour écrire, mettre l'essai (B{SIMULATION[1]} de "
            f"l'onglet « {REGLAGES} ») à non, puis relancer."
        )
    else:
        bilan["message"] = "Simulation interrompue : " + bilan["message"]
    bilan["simulation"] = True
    Tableur(classeur, reglages, maintenant).dire(bilan["message"], reussie)
    return bilan


JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def _noter_au_journal(reglages, bilan: dict, copie: str, debut, fin) -> None:
    """Une ligne de plus en haut du journal, sous ses titres."""
    journal = reglages.feuille(JOURNAL)
    ligne = [
        f"{debut:%d/%m/%Y %H:%M}",
        "Simulation" if bilan.get("simulation") else "Synchro",
        *(bilan[compte] for compte in ("nouvelles", "modifiees", "a_arbitrer", "retirees")),
        max(0, round((fin - debut).total_seconds())),
        copie,
        bilan["message"],
    ]
    journal.inserer_ligne(2)
    for c, valeur in enumerate(ligne):
        journal.ecrire(2, c, valeur)
        # Calc donne à une ligne insérée l'allure de celle du dessus : ici, les titres en gras.
        journal.presenter(2, c)


def _copier_avant_d_ecrire(classeur, tableur, maintenant) -> str:
    """Une copie du classeur tel qu'il est avant la synchro, à côté de lui, une par jour de la
    semaine : de quoi revenir en arrière même après avoir enregistré et fermé. Rend ce que
    le journal en dit : le nom du fichier, ou pourquoi il n'y en a pas."""
    if forme_d_intitule(tableur.texte(COPIE)) == "non":
        return "non demandée"
    aujourd_hui = maintenant().date()
    try:
        copie = classeur.copier("avant-astro-" + JOURS[aujourd_hui.weekday()], aujourd_hui)
    except Exception:
        raise Arret(
            "La copie du classeur avant la synchro a échoué (dossier en lecture seule ?) : "
            f"mettre la copie (B{COPIE[1]} de l'onglet « {REGLAGES} ») à non pour s'en passer. "
            "Rien n'a été écrit dans le tableau.",
            "COPIE",
        ) from None
    if not copie:
        return "aucune : classeur jamais enregistré"
    return urllib.parse.unquote(copie.rsplit("/", 1)[-1])


def _refus_d_ecrire(classeur) -> dict | None:
    """Ce qui empêche d'écrire dans le classeur, dit avant de rien tenter : une synchro qui
    tomberait au milieu d'un lot laisserait l'agent sans message."""
    message = None
    if classeur.en_lecture_seule():
        message = (
            "Ce classeur est ouvert en lecture seule (un autre agent l'a peut-être ouvert) : "
            "l'ouvrir en écriture, puis relancer. Rien n'a été écrit."
        )
        motif = "LECTURE_SEULE"
    else:
        feuilles = {nom: classeur.feuille(nom) for nom in (REGLAGES, JOURNAL, TECHNIQUE)}
        protegee = next((n for n, f in feuilles.items() if f is not None and f.protegee()), None)
        if protegee:
            message = (
                f"L'onglet « {protegee} » est protégé : retirer sa protection (Outils > Protéger "
                "la feuille), puis relancer. Rien n'a été écrit."
            )
            motif = "PROTEGE"
    if message is None:
        return None
    return {"etat": "arretee", "motif": motif, "message": message}


def lancer(
    classeur, *, creer_client=ClientAstro, maintenant=None, attendre=None, simuler=None
) -> dict | None:
    """La synchro d'un classeur : ses onglets « Astro », ses réglages, puis le déroulé.

    ``simuler`` : vrai pour un essai, faux pour écrire, quoi que dise l'onglet « Astro » (les
    boutons du plug-in MIrAI) ; ``None`` : ce que dit l'onglet.

    Rend le bilan du déroulé, ou ``None`` quand il n'a pas commencé (onglets tout juste créés,
    jeton ou adresse absents) : l'onglet « Astro » le dit alors dans le résultat. Tout ce qu'elle
    écrit tient dans un seul geste d'annulation : « Édition > Annuler » défait la synchro entière.
    """
    maintenant = maintenant or datetime.datetime.now
    refus = _refus_d_ecrire(classeur)
    if refus is not None:
        return refus
    with classeur.annulation(ANNULATION):
        return _lancer(classeur, creer_client, maintenant, attendre, simuler)


def _lancer(classeur, creer_client, maintenant, attendre, simuler) -> dict | None:
    # La constante n'a pas été remplacée tant qu'elle garde ses deux soulignés de tête.
    adresse_du_serveur = "" if ASTRO.startswith("__") else ASTRO
    reglages = Reglages(classeur)
    neufs, ranges = not reglages.existent, reglages.ancienne is not None
    tableur = Tableur(classeur, reglages, maintenant)
    try:
        if ranges:
            # Au mieux : la copie d'avant d'écrire dans le tableau, elle, reste exigée plus bas.
            with contextlib.suppress(Arret):
                _copier_avant_d_ecrire(classeur, tableur, maintenant)
            reglages = _ranger_l_ancien_onglet(classeur, reglages)
        else:
            reglages = _preparer_les_onglets(classeur)
        tableur = Tableur(classeur, reglages, maintenant)
        if ranges:
            tableur.remarques.append("les réglages d'Astro sont maintenant rangés en trois onglets")
        if adresse_du_serveur:
            reglages.ecrire(ADRESSE, adresse_du_serveur)
        reglages.cacher_le_jeton()
        jeton = tableur.texte(JETON)
        adresse = tableur.texte(ADRESSE).rstrip("/")
        # Rien d'autre que http(s) : ``urllib`` ouvrirait aussi bien un fichier du poste.
        lisible = bool(re.match(r"https?://", adresse))
        reglages.montrer_la_technique(not (jeton and lisible))
        if not jeton:
            tableur.dire(
                f"{'Onglets créés' if neufs else 'Jeton absent'} : saisir le jeton en "
                f"B{JETON[1]} de l'onglet « {TECHNIQUE} », puis relancer la macro.",
                neufs,
            )
            return None
        if not lisible:
            tableur.dire(
                f"Adresse d'Astro absente : la saisir en B{ADRESSE[1]} de l'onglet "
                f"« {TECHNIQUE} » (https://…).",
                False,
            )
            return None
        voulu = None if simuler is None else "oui" if simuler else "non"
        # Écrit seulement s'il change : chaque écriture est un geste de plus à annuler.
        if voulu and forme_d_intitule(tableur.texte(SIMULATION)) != voulu:
            reglages.ecrire(SIMULATION, voulu)
        client = creer_client(adresse, jeton)
        debut = maintenant()
        if forme_d_intitule(tableur.texte(SIMULATION)) == "oui":
            bilan = _simuler(classeur, reglages, client, maintenant, attendre)
            # Une correspondance à proposer s'écrit pour de bon : c'est le déroulé qui le fait,
            # et il s'arrête là, sans toucher au tableau.
            if bilan["motif"] != "CORRESPONDANCE":
                _conclure(reglages, bilan, "aucune : simulation", debut, maintenant())
                return bilan
        copie = _copier_avant_d_ecrire(classeur, tableur, maintenant)
        bilan = derouler(tableur, client, maintenant=maintenant, attendre=attendre)
        _conclure(reglages, bilan, copie, debut, maintenant())
        return bilan
    except Exception as erreur:
        tableur.dire(message_de(erreur, tableur), False)
        return None


def _conclure(reglages, bilan: dict, copie: str, debut, fin) -> None:
    if bilan["prefecture"]:
        reglages.ecrire(PREFECTURE, bilan["prefecture"])
    # Une autre synchro tient le tableau : le journal est à elle. Une correspondance proposée
    # n'est pas une synchro.
    if bilan["motif"] not in ("CORRESPONDANCE", "CONCURRENTE"):
        _noter_au_journal(reglages, bilan, copie, debut, fin)


# -- les gestes d'une feuille de Calc (UNO) --

# VALUE | DATETIME | STRING | FORMULA de com.sun.star.sheet.CellFlags : le contenu, pas le format.
CONTENU = 1 | 2 | 4 | 16
# Toutes les valeurs de CellFlags : le contenu, les notes, le format et les dessins.
TOUT = 1023
SANS_COULEUR = -1


class FeuilleUno:
    """Une feuille de Calc, par les gestes que ``Tableur`` demande."""

    def __init__(self, document, feuille):
        self._document = document
        self._feuille = feuille

    def _cellule(self, rang: int, colonne: int):
        return self._feuille.getCellByPosition(colonne, rang - 1)

    def _format(self, code: str) -> int:
        import uno  # ty: ignore[unresolved-import]

        # Un code de format se lit dans une langue : « DD/MM/YYYY » est celui de l'anglais, quelle
        # que soit la langue du poste.
        langue = uno.createUnoStruct("com.sun.star.lang.Locale", "en", "GB", "")
        formats = self._document.getNumberFormats()
        numero = formats.queryKey(code, langue, False)
        return formats.addNew(code, langue) if numero == -1 else numero

    def derniere_ligne(self) -> int:
        curseur = self._feuille.createCursor()
        curseur.gotoEndOfUsedArea(False)
        return curseur.getRangeAddress().EndRow + 1

    def derniere_colonne(self) -> int:
        """La dernière colonne qui porte un contenu (pas seulement un format), -1 sinon."""
        cellules = self._feuille.queryContentCells(CONTENU).getRangeAddresses()
        return max((adresse.EndColumn for adresse in cellules), default=-1)

    def rangee(self, rang: int, largeur: int) -> list:
        plage = self._feuille.getCellRangeByPosition(0, rang - 1, largeur - 1, rang - 1)
        return [None if valeur == "" else valeur for valeur in plage.getDataArray()[0]]

    def colonne(self, colonne: int, premier: int, dernier: int) -> list:
        if dernier < premier:
            return []
        plage = self._feuille.getCellRangeByPosition(colonne, premier - 1, colonne, dernier - 1)
        return [None if ligne[0] == "" else ligne[0] for ligne in plage.getDataArray()]

    def occupee(self, rang: int, colonne: int) -> bool:
        return self._cellule(rang, colonne).getFormula() != ""

    def formules_de(self, rang: int, largeur: int) -> list[bool]:
        """Pour chaque cellule de la rangée : porte-t-elle une formule ?"""
        from com.sun.star.table.CellContentType import FORMULA  # ty: ignore[unresolved-import]

        plage = self._feuille.getCellRangeByPosition(0, rang - 1, largeur - 1, rang - 1)
        # Le texte seul ne suffit pas : un texte saisi « =… » n'est pas une formule.
        return [
            isinstance(texte, str)
            and texte.startswith("=")
            and plage.getCellByPosition(c, 0).getType() == FORMULA
            for c, texte in enumerate(plage.getFormulaArray()[0])
        ]

    def ligne_vide(self, rang: int) -> bool:
        plage = self._feuille.getCellRangeByPosition(0, rang - 1, COLONNES_LUES - 1, rang - 1)
        return plage.queryContentCells(CONTENU).getCount() == 0

    def inserer_ligne(self, rang: int) -> None:
        self._feuille.getRows().insertByIndex(rang - 1, 1)

    def protegee(self) -> bool:
        return bool(self._feuille.isProtected())

    def ecrire(self, rang: int, colonne: int, valeur) -> None:
        cellule = self._cellule(rang, colonne)
        if isinstance(valeur, str):
            # ``setString`` ne lit jamais le texte : « 0123 » garde son zéro, et un texte qui
            # commence par « = » (il vient d'une pièce lue par IA) ne devient pas une formule.
            cellule.setString(valeur)
        else:
            self._quitter_le_format_de_date(cellule)
            cellule.setValue(float(valeur))

    def _quitter_le_format_de_date(self, cellule) -> None:
        """Calc donne à une colonne insérée le format de sa voisine de gauche : à droite d'une
        date, 1100 se lirait « 04/01/1903 ». Tout autre format choisi par l'agent reste."""
        from com.sun.star.util.NumberFormat import (  # ty: ignore[unresolved-import]
            DATE,
            TIME,
        )

        formats = self._document.getNumberFormats()
        if formats.getByKey(cellule.NumberFormat).Type & (DATE | TIME):
            # 0 : le format « Standard » du classeur.
            cellule.NumberFormat = 0

    def ecrire_colonne(self, colonne: int, premier: int, valeurs: list) -> None:
        """Des cellules l'une sous l'autre, en un seul geste : toutes écrites, ou aucune."""
        if not valeurs:
            return
        plage = self._feuille.getCellRangeByPosition(
            colonne, premier - 1, colonne, premier + len(valeurs) - 2
        )
        plage.setDataArray(tuple(("" if valeur is None else valeur,) for valeur in valeurs))

    def ecrire_formule(self, rang: int, colonne: int, formule: str) -> None:
        cellule = self._cellule(rang, colonne)
        cellule.setTokens(self._lire_la_formule(formule[1:], cellule.getCellAddress()))

    def _lire_la_formule(self, formule: str, adresse):
        """Les formules d'Astro sont celles d'un .xlsx : noms anglais, virgules entre arguments.

        ``setFormula`` attend des points-virgules et rend « Err:509 » : c'est l'analyseur de
        formules de Calc, réglé sur la convention des .xlsx, qui les lit (essayé dans LibreOffice
        25.8 le 17/12/2026 ; la convention XL_A1, elle, ne lit pas les virgules).
        """
        from com.sun.star.sheet.AddressConvention import XL_OOX  # ty: ignore[unresolved-import]

        analyseur = self._document.createInstance("com.sun.star.sheet.FormulaParser")
        analyseur.CompileEnglish = True
        analyseur.FormulaConvention = XL_OOX
        return analyseur.parseFormula(formule, adresse)

    def ecrire_date(self, rang: int, colonne: int, serie) -> None:
        cellule = self._cellule(rang, colonne)
        cellule.setValue(float(serie))
        cellule.NumberFormat = self._format("DD/MM/YYYY")

    def vider(self, rang: int, colonne: int) -> None:
        self._cellule(rang, colonne).clearContents(CONTENU)

    def colorer(self, rang: int, colonne: int, rvb) -> None:
        couleur = SANS_COULEUR if rvb is None else (rvb[0] << 16) | (rvb[1] << 8) | rvb[2]
        self._cellule(rang, colonne).CellBackColor = couleur

    def lier(self, rang: int, colonne: int, adresse: str, texte: str) -> None:
        # Dans Calc, un lien est un champ posé dans le texte de la cellule.
        cellule = self._cellule(rang, colonne)
        champ = self._document.createInstance("com.sun.star.text.TextField.URL")
        champ.URL = adresse
        champ.Representation = texte
        cellule.setString("")
        cellule.insertTextContent(cellule.createTextCursor(), champ, False)

    def masquer_colonne(self, colonne: int) -> None:
        self._feuille.getColumns().getByIndex(colonne).IsVisible = False

    def masquer_valeur(self, rang: int, colonne: int) -> None:
        self._cellule(rang, colonne).NumberFormat = self._format(";;;")

    def elargir(self, colonne: int, caracteres: int) -> None:
        # En centièmes de millimètre : deux millimètres par caractère, à peu près.
        self._feuille.getColumns().getByIndex(colonne).Width = caracteres * 200

    def presenter(self, rang: int, colonne: int, *, gras=False, a_la_ligne=False) -> None:
        from com.sun.star.table.CellHoriJustify import LEFT  # ty: ignore[unresolved-import]

        cellule = self._cellule(rang, colonne)
        # 150 et 100 : BOLD et NORMAL de com.sun.star.awt.FontWeight.
        cellule.CharWeight = 150.0 if gras else 100.0
        cellule.IsTextWrapped = a_la_ligne
        # Calc cale un nombre à droite, collé au texte de la colonne suivante.
        cellule.HoriJustify = LEFT

    def montrer(self, visible: bool) -> None:
        if bool(self._feuille.IsVisible) != visible:
            self._feuille.IsVisible = visible


class ClasseurUno:
    """Un classeur de Calc : ses feuilles, par leur nom."""

    def __init__(self, document):
        self._document = document

    def feuilles(self) -> list[str]:
        return list(self._document.getSheets().getElementNames())

    def feuille(self, nom: str) -> FeuilleUno | None:
        feuilles = self._document.getSheets()
        if not feuilles.hasByName(nom):
            return None
        return FeuilleUno(self._document, feuilles.getByName(nom))

    def creer_feuille(self, nom: str, position: int | None = None) -> FeuilleUno:
        """Une feuille de plus, à cette place ; la dernière si rien n'est dit."""
        feuilles = self._document.getSheets()
        feuilles.insertNewByName(nom, feuilles.getCount() if position is None else position)
        return FeuilleUno(self._document, feuilles.getByName(nom))

    def recreer_feuille(self, nom: str) -> FeuilleUno:
        """Une feuille vide de ce nom, à la place de celle qui le portait.

        Vidée, jamais supprimée : annuler la suppression d'un onglet qui porte des dessins (les
        boutons de Resana) fait tomber LibreOffice, et ne rend pas son contenu (essayé dans
        LibreOffice 25.8 le 02/01/2027).
        """
        feuilles = self._document.getSheets()
        if not feuilles.hasByName(nom):
            return self.creer_feuille(nom)
        feuille = feuilles.getByName(nom)
        fin = feuille.createCursor()
        fin.gotoEndOfUsedArea(False)
        adresse = fin.getRangeAddress()
        plage = feuille.getCellRangeByPosition(0, 0, adresse.EndColumn, adresse.EndRow)
        plage.merge(False)
        plage.clearContents(TOUT)
        plage.getRows().OptimalHeight = True
        dessins = feuille.getDrawPage()
        while dessins.getCount():
            dessins.remove(dessins.getByIndex(0))
        return FeuilleUno(self._document, feuille)

    def en_lecture_seule(self) -> bool:
        return bool(self._document.isReadonly())

    @contextlib.contextmanager
    def annulation(self, titre: str):
        """Tout ce qui s'écrit dans le bloc s'annule d'un seul geste, sous ce titre."""
        annulations = self._document.getUndoManager()
        annulations.enterUndoContext(titre)
        try:
            yield
        finally:
            annulations.leaveUndoContext()

    def copier(self, suffixe: str, aujourd_hui: datetime.date) -> str | None:
        """Enregistre une copie du classeur à côté de lui, « nom.<suffixe>.ext », dans son
        format ; rien si le classeur n'a jamais été enregistré. Une copie déjà prise
        dans la journée reste. Rend l'adresse de la copie du jour."""
        import uno  # ty: ignore[unresolved-import]

        adresse = self._document.getURL()
        if not adresse or "." not in adresse.rsplit("/", 1)[-1]:
            return None
        base, _, extension = adresse.rpartition(".")
        cible = f"{base}.{suffixe}.{extension}"
        contexte = uno.getComponentContext()
        fichiers = contexte.ServiceManager.createInstanceWithContext(
            "com.sun.star.ucb.SimpleFileAccess", contexte
        )
        if fichiers.exists(cible):
            ecrite = fichiers.getDateTimeModified(cible)
            if (ecrite.Year, ecrite.Month, ecrite.Day) == aujourd_hui.timetuple()[:3]:
                return cible
        filtre = next((a.Value for a in self._document.getArgs() if a.Name == "FilterName"), None)
        reglages = []
        if filtre:
            reglage = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            reglage.Name, reglage.Value = "FilterName", filtre
            reglages.append(reglage)
        self._document.storeToURL(cible, tuple(reglages))
        return cible


# ---------------------------------------------------------------------------------------------
# 4. La macro
# ---------------------------------------------------------------------------------------------

TABLEUR = "com.sun.star.sheet.SpreadsheetDocument"


def _est_un_tableur(objet) -> bool:
    return hasattr(objet, "supportsService") and objet.supportsService(TABLEUR)


def _annoncer(document, classeur, bilan=None) -> None:
    """Le résultat dans une boîte, pour l'agent qui regarde un autre onglet que « Astro »."""
    from com.sun.star.awt.MessageBoxType import INFOBOX  # ty: ignore[unresolved-import]

    controleur = document.getCurrentController()
    reglages = Reglages(classeur)
    if controleur is None or not reglages.existent:
        return
    fenetre = controleur.getFrame().getContainerWindow()
    # Un classeur ouvert sans fenêtre (un essai, un traitement par lot) : personne à qui le dire.
    if not fenetre.isVisible():
        return
    message = reglages.texte(BILAN)
    if bilan and bilan.get("motif") in ("LECTURE_SEULE", "PROTEGE"):
        # Rien n'a pu s'écrire dans l'onglet.
        message = bilan["message"]
    fenetre.getToolkit().createMessageBox(fenetre, INFOBOX, 1, "Astro", message).execute()


def synchroniser(*args):
    """Synchronise le tableau de suivi du classeur avec Astro.

    Le classeur est celui passé en argument s'il y en a un (un essai sans interface), sinon celui
    d'où la macro est lancée ; un bouton passe son événement, qui n'en est pas un.
    """
    document = next((a for a in args if _est_un_tableur(a)), None)
    if document is None:
        document = XSCRIPTCONTEXT.getDocument()  # noqa: F821  # ty: ignore[unresolved-reference]
    if not _est_un_tableur(document):
        return None
    classeur = ClasseurUno(document)
    bilan = lancer(classeur)
    _annoncer(document, classeur, bilan)
    return bilan["message"] if bilan else None


g_exportedScripts = (synchroniser,)

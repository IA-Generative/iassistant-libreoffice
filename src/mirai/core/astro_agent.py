"""Lire Astro avec la connexion MIrAI de l'agent, sans jeton à saisir.

La macro vendue lit Astro avec le jeton d'organisation saisi en B3 de l'onglet
« Astro ». Le plug-in, lui, tient déjà la session de l'agent : Astro l'accepte
et lui rend les organisations de ses groupes. Ce module remplace donc le
jeton de la macro par celui de la session, nomme l'organisation lue à chaque
appel, et renouvelle la session une fois quand Astro la refuse.

Les lectures passent par le relais d'outils du Device Management, comme celles
de l'Éloignement : le poste ne joint que le DM, par le chemin réseau du
plug-in, et lui présente la session de l'agent. Le DM la vérifie et lit Astro
au nom de l'agent ; ce qu'il présente à Astro est son affaire. Ni l'adresse ni
le jeton écrits dans un classeur, qui peut venir de n'importe qui, ne servent.
"""

import io
import json
import urllib.error
import urllib.parse

from ..vendor import astro_synchro as vendor
from . import astro_synchro

# Ce que B3 contient quand le classeur se lit avec la session de l'agent : la
# macro refuse de partir sur une cellule vide.
MARK = "connexion MIrAI"
# Où le classeur garde l'organisation lue : une propriété du document, hors de
# l'onglet « Astro » dont la macro tient la forme.
PROPERTY = "AstroOrganisation"
_REMOVABLE = 128        # com.sun.star.beans.PropertyAttribute.REMOVABLE
SIGNED_OUT, FORBIDDEN, NONE, CHOOSE = "CONNEXION", "ORGANISATION", "AUCUNE", "CHOISIR"
# L'entrée d'Astro dans le relais d'outils du DM : `{toolsEndpoint}/astro/…`.
SERVICE = "astro"
# Le relais a répondu à la place d'Astro, autrement que pour dire qu'il ne le joint pas.
RELAY = "RELAIS"
_UNREACHABLE = (502, 504)   # le relais ne joint pas Astro, ou Astro tarde trop


def offered(shell, token):
    """Vrai si ce classeur se lit avec la session de l'agent : le DM donne son
    relais d'outils et l'adresse d'Astro, et l'agent n'a pas saisi de jeton
    d'organisation."""
    relay = str(shell.get_config("toolsEndpoint", "") or "").strip()
    return bool(relay and astro_synchro.default_address(shell)) and token in ("", MARK)


def stored_organisation(document):
    """Le code de l'organisation que ce classeur lit, ou "". Thread principal."""
    try:
        properties = document.getDocumentProperties().getUserDefinedProperties()
        return str(properties.getPropertyValue(PROPERTY) or "")
    except Exception:
        return ""


def store_organisation(document, code):
    """Attache l'organisation au classeur : il ne lira plus qu'elle. Thread principal."""
    properties = document.getDocumentProperties().getUserDefinedProperties()
    try:
        properties.addProperty(PROPERTY, _REMOVABLE, str(code))
    except Exception:
        properties.setPropertyValue(PROPERTY, str(code))    # elle existe déjà


def _relay_error(body):
    """Vrai si c'est le relais qui parle (`{"error": {...}}`), pas Astro."""
    try:
        return isinstance(json.loads(body.decode("utf-8")).get("error"), dict)
    except (ValueError, AttributeError):
        return False


class Connection:
    """La session de l'agent, pour les lectures d'un classeur. Réseau : thread
    de travail."""

    def __init__(self, shell, organisation=""):
        self.shell = shell
        self.organisation = organisation
        # Ce que l'agent ouvre dans son navigateur ; les lectures n'y vont pas.
        self.address = astro_synchro.default_address(shell)

    def client(self, _address=None, _token=None):
        """Le client de la macro, branché sur le relais du DM : ni l'adresse ni
        le jeton du classeur ne servent."""
        return vendor.ClientAstro(self.address, "", ouvrir=self.open)

    def open(self, request, timeout):
        """Ce que la macro appelle pour lire une adresse d'Astro : la même
        lecture, demandée au relais. Rend le corps, ou lève ce qu'`urllib`
        lèverait, pour que la macro traite refus et attentes comme en direct."""
        path = self._path(request.full_url)
        status, headers, body = self._ask(path, timeout)
        if status == 401:
            # La session a pu expirer entre deux lectures : une seule relance.
            if not self.shell.renew_session():
                raise vendor.ErreurAstro("JETON_REFUSE")
            status, headers, body = self._ask(path, timeout)
        if status < 400:
            return io.BytesIO(body)
        if status not in (401, 429) and _relay_error(body):
            raise vendor.ErreurAstro("INJOIGNABLE" if status in _UNREACHABLE else RELAY,
                                     statut=status)
        raise urllib.error.HTTPError(request.full_url, status, "", headers, io.BytesIO(body))

    def _ask(self, path, timeout):
        try:
            return self.shell.tools_request("GET", path, headers={"Accept": "application/json"},
                                            timeout=timeout)
        except PermissionError:
            raise vendor.ErreurAstro("JETON_REFUSE") from None      # session perdue
        except RuntimeError:
            raise vendor.ErreurAstro(RELAY) from None               # relais non servi par le DM

    def _path(self, url):
        """Le chemin du relais pour une adresse d'Astro, organisation nommée."""
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if self.organisation:
            query.append(("organisation", self.organisation))
        asked = urllib.parse.urlencode(query)
        return SERVICE + parts.path + ("?" + asked if asked else "")

    def organisations(self):
        """Les organisations que l'agent peut lire : [(code, nom)]."""
        named, self.organisation = self.organisation, ""
        try:
            answer = self.client()._lire("/api/v1/suivi/organisations", ("organisations",))
        finally:
            self.organisation = named
        found = []
        for entry in answer["organisations"] if isinstance(answer["organisations"], list) else ():
            code = str((entry or {}).get("code") or "") if isinstance(entry, dict) else ""
            if code:
                found.append((code, str(entry.get("nom") or "") or f"Organisation {code}"))
        return found


def _motif(error):
    if error.code == "JETON_REFUSE":
        return SIGNED_OUT
    return FORBIDDEN if error.statut == 403 else error.code


def check(connection):
    """Une vérification d'Astro avec la session de l'agent. Rend
    (statut, lignes en attente, tête, organisations) : statut "ok" ; `CHOISIR`
    quand l'agent a plusieurs organisations et que le classeur n'en lit encore
    aucune ; `AUCUNE` ; `CONNEXION` ; `ORGANISATION` (refusée) ; ou le motif de
    la macro. Une organisation seule est retenue d'office dans `connection`."""
    try:
        choices = []
        if not connection.organisation:
            choices = connection.organisations()
            if len(choices) != 1:
                return (CHOOSE if choices else NONE), None, None, choices
            connection.organisation = choices[0][0]
        head = connection.client().tete()
    except vendor.ErreurAstro as error:
        return _motif(error), None, None, []
    return "ok", head.get("en_attente"), head, choices

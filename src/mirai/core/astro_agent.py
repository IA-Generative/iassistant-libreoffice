"""Lire Astro avec la connexion MIrAI de l'agent, sans jeton à saisir.

La macro vendue lit Astro avec le jeton d'organisation saisi dans l'onglet
« Astro ». Le plug-in, lui, tient déjà la session de l'agent : Astro l'accepte
et lui rend les organisations de ses groupes. Ce module remplace donc le
jeton de la macro par celui de la session, nomme l'organisation lue à chaque
appel, et renouvelle la session une fois quand Astro la refuse.

Le jeton de la session ne part que vers l'adresse d'Astro que le Device
Management fournit : jamais vers une adresse écrite dans un classeur, qui
peut venir de n'importe qui.
"""

import urllib.error
import urllib.parse
import urllib.request

from ..vendor import astro_synchro as vendor
from . import astro_synchro

# Ce que la cellule du jeton contient quand le classeur se lit avec la session de l'agent : la
# macro refuse de partir sur une cellule vide.
MARK = "connexion MIrAI"
# Où le classeur garde l'organisation lue : une propriété du document, hors de
# l'onglet « Astro » dont la macro tient la forme.
PROPERTY = "AstroOrganisation"
_REMOVABLE = 128        # com.sun.star.beans.PropertyAttribute.REMOVABLE
SIGNED_OUT, FORBIDDEN, NONE, CHOOSE = "CONNEXION", "ORGANISATION", "AUCUNE", "CHOISIR"


def offered(shell, token):
    """Vrai si ce classeur se lit avec la session de l'agent : le DM donne
    l'adresse d'Astro, et l'agent n'a pas saisi de jeton d'organisation."""
    return bool(astro_synchro.default_address(shell)) and token in ("", MARK)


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


class Connection:
    """La session de l'agent, pour les lectures d'un classeur. Réseau : thread
    de travail."""

    def __init__(self, shell, organisation="", open_=vendor._ouvrir):
        self.shell = shell
        self.organisation = organisation
        self.address = astro_synchro.default_address(shell)
        self._open = open_

    def client(self, _address=None, _token=None):
        """Le client de la macro, à l'adresse du DM et avec la session de l'agent :
        ni l'adresse ni le jeton du classeur ne servent."""
        return vendor.ClientAstro(self.address, "", ouvrir=self.open)

    def open(self, request, timeout):
        try:
            return self._send(request, timeout, self.shell.access_token())
        except urllib.error.HTTPError as refusal:
            if refusal.code != 401:
                raise
        # La session a pu expirer entre deux lectures : une seule relance.
        return self._send(request, timeout, self.shell.renew_session())

    def _send(self, request, timeout, token):
        if not token:
            raise vendor.ErreurAstro("JETON_REFUSE")
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        return self._open(urllib.request.Request(self._named(request.full_url), headers=headers),
                          timeout=timeout)

    def _named(self, url):
        if not self.organisation:
            return url
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        query.append(("organisation", self.organisation))
        return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))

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

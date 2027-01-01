"""L'adresse du service d'IA dans le dialogue Paramètres et le jeton à lui présenter."""

import urllib.parse

from .. import config_store
from .connection_state import Service


class SettingsEndpoint:
    """Le temps d'un dialogue, retient les services d'IA que le DM annonce à son
    ouverture et à chaque jeton demandé : l'adresse affichée reste celle du DM s'il
    en change ou la retire entre-temps.

    `or_session` complète un jeton vide par celui de la session."""

    def __init__(self, sources, or_session):
        self._sources = sources
        self._or_session = or_session
        self._dm_hosts = set()

    def shown(self, default):
        """Adresse en service, à afficher."""
        return str(self._announced() or config_store.value("llm_base_urls", default, self._sources))

    def token_for(self, typed):
        """Jeton à présenter à l'adresse saisie quand le champ du jeton est vide.
        Le jeton du DM et la session ne vont qu'à son service, la clé de
        l'utilisateur qu'aux autres."""
        self._announced()
        if not self._dm_hosts:
            return self._or_session(config_store.value("llm_api_tokens", "", self._sources))
        if self._of_the_dm(typed):
            return self._or_session(config_store.dm_token(self._sources))
        return str(self._sources.local("llm_api_tokens", "") or "").strip()

    def service(self, typed, key):
        """Le service d'IA dont l'état s'affiche : celui de l'assistant, sauf dans une
        version où l'utilisateur règle le sien (`typed`, et `key` si elle est saisie)."""
        if not self._sources.user_sets_service():
            return Service(
                address=lambda: self.shown(""),
                token=lambda: self._or_session(
                    config_store.value("llm_api_tokens", "", self._sources)),
                of_the_dm=lambda: True)
        return Service(
            address=lambda: typed.strip(),
            token=lambda: (key or self.token_for(typed)).strip(),
            of_the_dm=lambda: self._of_the_dm(typed))

    def _of_the_dm(self, address):
        self._announced()
        return _host(address) in self._dm_hosts

    def _announced(self):
        address = config_store.announced_address(self._sources)
        # Une autre action a pu ranger dans l'instantané une réponse plus récente
        # que celle que ce dialogue garde en mémoire.
        for known in (address, self._sources.snapshot_address()):
            if known:
                self._dm_hosts.add(_host(known))
        return address


def _host(address):
    """Hôte et port de `address`, sans les ports par défaut ; None si illisible."""
    try:
        parts = urllib.parse.urlsplit(str(address).strip())
        return parts.hostname, None if parts.port in (80, 443) else parts.port
    except ValueError:
        return None

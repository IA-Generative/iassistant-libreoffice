"""Renouvellement de la session Keycloak : un seul à la fois dans le processus.

Keycloak remplace le jeton de renouvellement à son premier usage et refuse
l'ancien. Or plusieurs threads constatent ensemble que la session a expiré :
un seul la renouvelle, les autres attendent et partagent ce qu'il obtient.
"""

import threading

# Plus que les 30 s que le Device Management laisse à Keycloak : abandonner avant
# lui perdrait le jeton qui remplace celui qu'on vient d'envoyer.
TOKEN_TIMEOUT_SECONDS = 35


def refresh_payload(refresh_token, keycloak, read):
    """Formulaire du renouvellement. Le client vient de la configuration Keycloak
    reçue du Device Management, à défaut des réglages (`read(clé)`)."""
    client_secret = (keycloak.get("client_secret") or keycloak.get("clientSecret")
                     or read("keycloak_client_secret") or read("client_secret"))
    payload = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": (keycloak.get("client_id") or keycloak.get("clientId")
                      or read("keycloakClientId") or read("keycloak_client_id")
                      or read("client_id")),
    }
    if client_secret:
        payload["client_secret"] = client_secret
    return payload


class SessionRefresh:
    def __init__(self):
        self._in_progress = threading.Lock()
        self._ended = 0
        self._outcome = None
        # Tenu le temps d'écrire les jetons, jamais pendant un échange réseau : une
        # connexion n'attend pas le renouvellement de la session qu'elle remplace.
        self.tokens_lock = threading.RLock()

    def once(self, current, renewable, refresh):
        """Jeton d'accès de la session, ou None. `current()` rend le jeton gardé
        s'il est encore valide, `renewable()` le jeton de renouvellement gardé et
        `refresh(celui-ci)` renouvelle la session et rend le nouveau jeton d'accès.
        Un appelant qui a attendu un renouvellement en prend l'issue, échec
        compris : redemander à tour de rôle additionnerait les attentes. Sans jeton
        de renouvellement il n'attend pas : la session renouvelée n'est plus la sienne."""
        ended = self._ended
        refresh_token = renewable()
        token = current()
        if token or not refresh_token:
            return token or None
        if not self._in_progress.acquire(timeout=TOKEN_TIMEOUT_SECONDS):
            return current() or None
        try:
            if self._ended == ended:
                self._outcome = None
                try:
                    self._outcome = refresh(refresh_token)
                finally:
                    self._ended += 1
            return self._outcome
        finally:
            self._in_progress.release()

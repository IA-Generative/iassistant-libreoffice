"""Connexion à Keycloak par le navigateur, sans aucune boîte de dialogue.

L'appelant montre l'attente, permet de l'annuler et dit à l'utilisateur ce que
rendent `client_of` et `open_session`.
"""

import uuid
from typing import NamedTuple

from ..i18n import t as _t
from ..log_setup import log_to_file
from . import sso_session
from .open_url import open_url

DEFAULT_TIMEOUT_SECONDS = 180
MIN_TIMEOUT_SECONDS = 60


class Client(NamedTuple):
    """L'extension telle que Keycloak la connaît."""

    auth_endpoint: str
    token_endpoint: str
    client_id: str
    redirect_uri: str


def client_of(job, config_data):
    """Le client que décrit `config_data`, ou None ; et les messages (titre, texte)
    qui disent alors ce qui manque."""
    auth_endpoint, token_endpoint = job._keycloak_endpoints(config_data)
    if not auth_endpoint or not token_endpoint:
        log_to_file("Keycloak auth endpoints missing; cannot open browser")
        return None, [(_t("msg.kc_incomplete_title"), _t("msg.kc_endpoints_missing"))]
    client_id = job._get_config_from_file("keycloakClientId", "")
    if not client_id:
        log_to_file("Keycloak client_id missing; cannot open browser")
        return None, [(_t("msg.kc_incomplete_title"), _t("msg.kc_client_id_missing"))]
    redirect_uri, refused = job._select_redirect_uri(config_data)
    if not redirect_uri:
        log_to_file("Keycloak redirect_uri missing; cannot open browser")
        missing = (_t("msg.kc_incomplete_title"), _t("msg.kc_redirect_missing"))
        if refused:
            return None, [(_t("msg.kc_invalid_title"), _t("msg.kc_invalid_body")), missing]
        return None, [missing]
    return Client(auth_endpoint, token_endpoint, client_id, redirect_uri), []


def open_session(job, client, tick=None, cancel_event=None, browse=None,
                 wanted=lambda: True):
    """Ouvre la page de connexion et attend l'utilisateur. Rend le jeton d'accès de
    la session neuve, qui remplace alors l'ancienne, et le motif d'un échec, qui la
    laisse en place. `tick` est appelé pendant l'attente ; `cancel_event`, levé par
    l'appelant, y met fin ; `browse(url)` ouvre la page à la place de cette fonction,
    qu'un thread de fond peut alors appeler, et dit si un navigateur l'a prise.
    `wanted()`, demandé une fois les jetons reçus, est faux quand l'utilisateur a
    renoncé entre-temps : ils ne sont pas gardés."""
    browse = browse or (lambda url: open_url(job.ctx, url))
    timeout = _timeout_seconds(job)

    def ask(scope):
        code_verifier = job._pkce_code_verifier()
        state = uuid.uuid4().hex
        query = sso_session.authorization_query(
            client.client_id, client.redirect_uri,
            job._pkce_code_challenge(code_verifier), state, scope)
        log_to_file(f"Keycloak auth URL built: auth_endpoint={client.auth_endpoint} "
                    f"client_id={client.client_id} redirect_uri={client.redirect_uri}")
        # Ouvert une fois le serveur de callback à l'écoute : avec une session SSO
        # déjà ouverte, Keycloak redirige aussitôt vers le callback.
        code, error = job._wait_for_auth_code(
            client.redirect_uri, state, timeout_seconds=timeout, tick=tick,
            cancel_event=cancel_event,
            on_listening=lambda: browse(f"{client.auth_endpoint}?{query}"))
        if not code:
            return {"error": error}
        log_to_file("Authorization code received, exchanging for token")
        answer = job._request_token(client.token_endpoint, {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": client.redirect_uri,
            "client_id": client.client_id,
            "code_verifier": code_verifier,
        })
        return answer if isinstance(answer, dict) else {}

    answer = sso_session.sign_in(ask, log_to_file)
    if not wanted():
        return None, "cancelled_by_user"
    if answer.get("access_token"):
        job._store_tokens(answer, new_session=True)
    return answer.get("access_token"), answer.get("error")


def _timeout_seconds(job):
    try:
        timeout = int(job._get_config_from_file("keycloak_auth_timeout_seconds",
                                                DEFAULT_TIMEOUT_SECONDS))
    except Exception:
        timeout = DEFAULT_TIMEOUT_SECONDS
    return max(timeout, MIN_TIMEOUT_SECONDS)

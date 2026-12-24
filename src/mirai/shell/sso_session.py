"""Session Keycloak de l'utilisateur : la demande de connexion et les refus.

Sans `offline_access`, le jeton de renouvellement meurt avec la session du
navigateur : poste en veille ou LibreOffice fermé, l'utilisateur doit se
reconnecter. Thunderbird demande la même portée.
"""

import json
import urllib.parse

AUTH_SCOPE = "openid profile email offline_access"
# Refus propres à la session longue : `invalid_scope` dès la demande quand le
# client n'y a pas droit, `not_allowed` à l'échange du code quand l'utilisateur
# n'a pas le rôle `offline_access`.
LONG_SESSION_REFUSALS = ("invalid_scope", "not_allowed")


def authorization_query(client_id, redirect_uri, code_challenge, state, scope=AUTH_SCOPE):
    """Paramètres de la page de connexion (code + PKCE)."""
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    if scope:
        query["scope"] = scope
    return urllib.parse.urlencode(query)


def sign_in(ask, log):
    """Réponse de Keycloak à une connexion : les jetons, ou le motif de l'échec
    (`error`). `ask(scope)` mène une demande, de la page de connexion à l'échange
    du code. Une session longue refusée laisse place, une fois, à la session
    courte que Keycloak accorde sans portée demandée."""
    answer = ask(AUTH_SCOPE)
    if answer.get("error") in LONG_SESSION_REFUSALS:
        log(f"Keycloak long session refused ({answer['error']}): asking for a short one")
        answer = ask("")
    return answer


def read_callback(params, log):
    """Code d'autorisation et motif de refus que rapporte le navigateur, dont un
    seul est présent. Le journal garde le motif et sa description, jamais le code."""
    code, error, description = (params.get(name, [None])[0]
                                for name in ("code", "error", "error_description"))
    log(f"PKCE callback parsed: code={'set' if code else 'none'} error={error or 'none'}"
        f"{f' ({description!r})' if description else ''}")
    return code, error


def refusal(error):
    """Motif d'un refus HTTP de Keycloak (`error`, `error_description`), {} quand la
    réponse n'en donne pas. Ces deux champs nomment la cause, jamais un jeton."""
    try:
        body = json.loads(error.read().decode("utf-8"))
        return {key: str(body[key]) for key in ("error", "error_description") if body.get(key)}
    except Exception:
        return {}

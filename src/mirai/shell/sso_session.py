"""Session SSO de l'agent : demande d'une session longue.

Sans `offline_access`, le jeton de renouvellement reste lié à la session SSO
du navigateur, qui expire après une inactivité courte : poste en veille ou
LibreOffice fermé, l'agent perd sa session sans le savoir. Le navigateur et
Thunderbird demandent la même portée.

L'état de la session et la connexion sur geste sont exposés au moteur par la
façade (`core/shell_facade.py`).
"""

import base64
import json
import urllib.parse

AUTH_SCOPE = "openid profile email offline_access"


def authorization_query(client_id, redirect_uri, code_challenge, state):
    """Paramètres de la demande de connexion (code + PKCE, session longue)."""
    return urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": AUTH_SCOPE,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
    })


def jwt_claims(token):
    """Revendications d'un JWT, sans vérification de signature : {} si illisible."""
    try:
        payload = str(token or "").split(".")[1]
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(decoded.decode("utf-8"))
        return claims if isinstance(claims, dict) else {}
    except Exception:
        return {}


def refresh_token_kind(token):
    """Type du jeton de renouvellement (« Offline » pour une session longue,
    « Refresh » sinon), "" si illisible. Seul ce type est journalisé, jamais le jeton."""
    return str(jwt_claims(token).get("typ") or "")

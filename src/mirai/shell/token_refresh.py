"""Renouvellement du jeton SSO : un seul à la fois dans le processus.

Le SSO fait tourner le jeton de renouvellement : le premier échange le
remplace, un second échange avec l'ancien reçoit 400 et la session est
perdue. Or plusieurs fils constatent ensemble que le jeton d'accès a expiré
(récupération de la configuration DM, relais, Éloignement) : un seul
renouvelle, les autres attendent puis reprennent le jeton qu'il a obtenu.

Le délai d'attente du serveur dépasse celui du Device Management vers le SSO
(30 s) : abandonner avant lui laisserait le SSO faire tourner le jeton sans
que le poste reçoive le nouveau.

Le jeton de renouvellement meurt s'il reste quelques minutes sans servir, et
le navigateur est alors le seul recours. Tant que LibreOffice est ouvert, un
fil de fond l'échange donc à intervalle fixe (`start_keepalive`), que
l'assistant serve ou non.
"""

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TOKEN_TIMEOUT_SECONDS = 35
# Plus court que la durée de vie d'un jeton d'accès (5 min) : le jeton de
# renouvellement ne reste jamais inactif plus longtemps.
KEEPALIVE_SECONDS = 240


def refresh_once(lock, current_token, refresh):
    """Jeton d'accès valide, ou None.

    `current_token()` rend le jeton stocké s'il est encore valide, sinon "" ;
    `refresh()` échange le jeton de renouvellement, stocke et rend le nouveau
    jeton d'accès, ou None. Sous le verrou, le jeton stocké est relu d'abord :
    un autre fil a pu le renouveler pendant l'attente."""
    if not lock.acquire(timeout=TOKEN_TIMEOUT_SECONDS):
        return current_token() or None
    try:
        return current_token() or refresh()
    finally:
        lock.release()


def refresh_payload(refresh_token, keycloak, read):
    """Formulaire d'échange du jeton de renouvellement. Le client vient de la
    configuration Keycloak reçue du DM, à défaut des réglages (`read(clé)`)."""
    client_id = (keycloak.get("client_id") or keycloak.get("clientId")
                 or read("keycloakClientId") or read("keycloak_client_id") or read("client_id"))
    client_secret = (keycloak.get("client_secret") or keycloak.get("clientSecret")
                     or read("keycloak_client_secret") or read("client_secret"))
    payload = {"grant_type": "refresh_token", "refresh_token": refresh_token,
               "client_id": client_id}
    if client_secret:
        payload["client_secret"] = client_secret
    return payload


def build_request(token_endpoint, form, headers):
    """Requête d'échange. Vers le relais `/auth/token` du Device Management, le
    formulaire part encodé en base64 dans une enveloppe JSON : les pare-feu
    applicatifs bloquent un POST qui ressemble à un échange OIDC."""
    encoded = urllib.parse.urlencode(form).encode("utf-8")
    if token_endpoint.rstrip("/").endswith("/auth/token"):
        envelope = json.dumps({"p": base64.b64encode(encoded).decode("ascii")})
        return urllib.request.Request(
            token_endpoint, data=envelope.encode("utf-8"),
            headers=headers({"Content-Type": "application/json"}))
    return urllib.request.Request(
        token_endpoint, data=encoded,
        headers=headers({"Content-Type": "application/x-www-form-urlencoded"}))


def refusal(error):
    """Motif d'un refus du SSO (`error`, `error_description`), ou {} si la
    réponse n'en donne pas. Ces deux champs nomment la cause, jamais un jeton."""
    try:
        body = json.loads(error.read().decode("utf-8"))
    except Exception:
        return {}
    if not isinstance(body, dict) or not body.get("error"):
        return {}
    return {"error": str(body["error"])[:80],
            "error_description": str(body.get("error_description") or "")[:160]}


def request_token(send, token_endpoint, form, headers, log):
    """Réponse du SSO à un échange : les jetons, le motif du refus (`error`),
    ou None quand le SSO n'a pas répondu. `send(requête)` ouvre la connexion."""
    if not token_endpoint:
        return None
    log("Keycloak token request: "
        f"url={token_endpoint} grant_type={form.get('grant_type', '')} "
        f"client_id={form.get('client_id', '')} redirect_uri={form.get('redirect_uri', '')}")
    try:
        with send(build_request(token_endpoint, form, headers)) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        refused = refusal(exc)
        log(f"Token request failed: {exc} "
            f"({refused.get('error', 'no reason given')}: "
            f"{refused.get('error_description', '')})")
        return refused or None
    except Exception as exc:
        log(f"Token request failed: {exc}")
        return None


def session_ended(token_response):
    """Vrai si le SSO déclare le jeton de renouvellement inutilisable (expiré,
    révoqué, déjà échangé) : le rejouer ne donnera jamais rien."""
    return isinstance(token_response, dict) and token_response.get("error") == "invalid_grant"


def keep_alive(renew, pause, log):
    """Renouvelle la session après chaque `pause()`, tant qu'elle rend vrai.
    Un renouvellement qui lève n'arrête pas la boucle."""
    while pause():
        try:
            renew()
        except Exception as exc:
            log(f"Session keep-alive: renewal raised {type(exc).__name__}")


def start_keepalive(renew, log, interval=KEEPALIVE_SECONDS):
    def pause():
        time.sleep(interval)
        return True

    thread = threading.Thread(target=keep_alive, args=(renew, pause, log),
                              name="mirai-session-keepalive", daemon=True)
    thread.start()
    return thread

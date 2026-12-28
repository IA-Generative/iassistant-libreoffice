"""Façade coquille → moteur.

Seul module autorisé à connaître l'objet MainJob (par duck-typing, sans
import). Le moteur (registry, orchestrateur, LLM, UI) ne voit que
ShellServices : transport HTTP authentifié, config, télémétrie, journal.
Invariant : aucune logique métier ici — uniquement de l'adaptation.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

from .links import find_link

# Clamps max_tokens par modèle. make_chat_request ne les applique pas ; la
# façade comble ce trou.
MODEL_TOKEN_LIMITS = {
    "deepseek-r1-distill-llama-70b": 8196,
    "llama-3.3-70b-instruct": 4096,
}


def clamp_max_tokens(model, max_tokens):
    """Retourne max_tokens plafonné selon le modèle (0 = pas de plafond trouvé)."""
    try:
        max_tokens = int(max_tokens)
    except (TypeError, ValueError):
        return max_tokens
    model_lower = str(model or "").lower()
    for key, limit in MODEL_TOKEN_LIMITS.items():
        if key in model_lower:
            return min(max_tokens, limit)
    return max_tokens


def feature_from(features, name, config_value):
    """`features` du DM d'abord (strictement True), sinon la clé de
    configuration `<name>_enabled`. None : le DM n'a encore rien dit."""
    if isinstance(features, dict) and name in features:
        return features[name] is True
    if config_value is None or config_value == "":
        return False if features else None
    return config_value is True or str(config_value).strip().lower() in ("1", "true", "yes", "on")


_last_features = [None]     # les derniers interrupteurs que le DM a servis à ce processus


def known_features(features):
    """Les interrupteurs à lire pour cette action. LibreOffice crée un job par
    commande de menu, dont la réponse du DM n'est pas encore arrivée : il lit
    alors ceux que le processus a déjà reçus, au lieu de tout croire éteint."""
    if features:
        _last_features[0] = features
        return features
    return _last_features[0] if _last_features[0] is not None else features


SESSION_CONNECTED = "connected"
SESSION_RENEWABLE = "renewable"
SESSION_SIGNED_OUT = "signed_out"


def session_state(read, is_expired):
    """État de la session SSO de l'agent, sans réseau : jeton d'accès valide
    (connectée), jeton de renouvellement seul (renouvelable), ni l'un ni
    l'autre (déconnectée). `read(clé)` lit la configuration."""
    access = str(read("access_token") or "").strip()
    if access and not is_expired(access):
        return SESSION_CONNECTED
    if str(read("refresh_token") or "").strip():
        return SESSION_RENEWABLE
    return SESSION_SIGNED_OUT


_REDIRECTS_FULL = urllib.request.HTTPRedirectHandler.max_redirections


def build_tools_request(endpoint, method, path, body, headers, relay_headers, token):
    """Requête vers le relais d'outils du DM (https, sauf poste local)."""
    endpoint = str(endpoint or "").strip().rstrip("/")
    if not endpoint:
        raise RuntimeError("relais d'outils non configuré par le DM (toolsEndpoint)")
    parsed = urllib.parse.urlparse(endpoint)
    local = parsed.hostname in ("localhost", "127.0.0.1")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise RuntimeError("relais d'outils refusé : https exigé")
    token = str(token or "").strip()
    if not token:
        raise PermissionError("non connecté : la session MirAI est nécessaire")
    all_headers = dict(headers or {})
    all_headers.update(relay_headers or {})
    all_headers["X-User-Authorization"] = f"Bearer {token}"
    url = endpoint + ("/" + path.lstrip("/") if path else "")
    request = urllib.request.Request(url, data=body, headers=all_headers, method=method.upper())
    # Une redirection n'est jamais suivie : `urllib` y reporterait la paire
    # relais et le jeton de l'agent, où qu'elle mène. Il compte les sauts déjà
    # faits dans `redirect_dict` et lève l'erreur d'origine quand le compte est
    # plein : on le lui donne plein.
    request.redirect_dict = dict.fromkeys(range(_REDIRECTS_FULL), 1)
    return request


def refused_redirect(status):
    """Ce que rend `tools_request` pour une redirection : le relais n'a pas
    servi la demande, au format de ses propres refus."""
    body = {"error": {"code": "redirect_refused",
                      "message": f"redirection {status} refusée par le poste"}}
    return 502, {}, json.dumps(body).encode("utf-8")


class MainJobShell:
    """Adaptateur concret au-dessus d'une instance MainJob (duck-typée)."""

    def __init__(self, job):
        self._job = job

    def get_config(self, key, default=None):
        return self._job.get_config(key, default)

    def set_config(self, key, value):
        return self._job.set_config(key, value)

    def data_dir(self):
        return self._job._data_dir()

    def get_link(self, link_id):
        """Lien distribué par le DM pour ce rôle ({label, url, hint?, hintUrl?}) ou None."""
        return find_link(self.get_config("links", []), link_id)

    def open_link(self, url):
        """Ouvre l'URL dans le navigateur de l'utilisateur (jamais dans le journal)."""
        # Aucune clé de config à lire : l'URL explicite court-circuite la recherche.
        self._job._open_url_config("", url=url)

    def build_chat_request(self, messages, max_tokens=2000, extra_body=None):
        """Request chat/completions authentifiée, clamps réappliqués, corps enrichi.

        Endpoint, auth et modèle restent résolus par la coquille
        (make_chat_request) ; on ne fait que réécrire le corps JSON.
        """
        request = self._job.make_chat_request(messages, max_tokens)
        try:
            body = json.loads(request.data.decode("utf-8"))
        except Exception:
            return request

        model = str(body.get("model", ""))
        clamped = clamp_max_tokens(model, body.get("max_tokens", max_tokens))
        if clamped != body.get("max_tokens"):
            body["max_tokens"] = clamped
            body["max_completion_tokens"] = clamped
        if extra_body:
            body.update(extra_body)

        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = dict(request.header_items())
        rebuilt = urllib.request.Request(request.full_url, data=data, headers=headers)
        return rebuilt

    def recover_llm_auth(self):
        """Tente de restaurer un credential LLM valide après un 401.

        À n'appeler que depuis le thread réseau : la coquille y fait un refresh
        /config et, si besoin, un ré-enrôlement — deux appels bloquants.
        """
        try:
            return bool(self._job._recover_llm_auth())
        except Exception as exc:
            self.log(f"[llm-auth] recovery indisponible: {exc}")
            return False

    def urlopen(self, request, timeout=None):
        """Ouvre la requête via le transport coquille (proxy + SSL + relais)."""
        context = self._job.get_ssl_context(getattr(request, "full_url", None))
        return self._job._urlopen(request, context=context, timeout=timeout)

    def feature_state(self, name):
        """Interrupteur de fonctionnalité : True, False, ou None tant que le DM
        n'a pas encore répondu (voir `feature_from`)."""
        return feature_from(known_features(getattr(self._job, "_features_cache", None)),
                            name, self.get_config(f"{name}_enabled", None))

    def feature_enabled(self, name):
        """Éteint par défaut, y compris tant que le DM n'a pas répondu."""
        return self.feature_state(name) is True

    def session_state(self):
        """État de la session SSO de l'agent (`session_state`), sans réseau."""
        return session_state(lambda key: self._job._get_config_from_file(key, ""),
                             self._job._token_is_expired)

    def access_token(self):
        """Le jeton d'accès de la session de l'agent, renouvelé sans rien
        afficher s'il a expiré. Rend "" quand la session est perdue. Réseau
        possible : thread de travail uniquement."""
        token = str(self._job._get_config_from_file("access_token", "") or "").strip()
        if token and not self._job._token_is_expired(token):
            return token
        return self.renew_session()

    def renew_session(self):
        """Échange le jeton de renouvellement contre une session neuve, sans
        boîte de dialogue ni navigateur. Rend le jeton d'accès, ou "". Réseau
        bloquant : thread de travail uniquement."""
        config_data = self._job._local_config().snapshot().get("config_data") or {}
        return self._job._ensure_access_token(config_data, interactive=False, force=True) or ""

    def sign_in(self):
        """Geste de l'agent : renouvelle la session, et si elle est perdue,
        propose la connexion dans le navigateur, une fois (anti-rebond de la
        coquille). Rend le jeton d'accès, ou "". Thread principal seulement :
        la connexion ouvre des boîtes de dialogue. Le client SSO vient du
        dernier instantané du DM, sans réseau."""
        config_data = self._job._local_config().snapshot().get("config_data") or {}
        return self._job._ensure_access_token(config_data, interactive=True) or ""

    def tools_request(self, method, path, body=None, headers=None, timeout=20):
        """Appel au relais d'outils du DM : `{toolsEndpoint}/<path>`.

        Paire relais + jeton de l'agent (`X-User-Authorization`) ; le DM pose
        le jeton de service et l'identité de l'agent. Rend (statut, en-têtes,
        octets), y compris pour une réponse en erreur HTTP. Réseau bloquant :
        thread de travail uniquement.
        """
        request = build_tools_request(
            self.get_config("toolsEndpoint", ""), method, path, body, headers,
            self._job._relay_headers(), self._job._get_openwebui_access_token())
        try:
            with self.urlopen(request, timeout=timeout) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                return refused_redirect(exc.code)
            try:
                data = exc.read()
            except Exception:
                data = b""
            return exc.code, exc.headers, data

    def request_timeout(self):
        try:
            timeout = int(self.get_config("llm_request_timeout_seconds", 45))
        except Exception:
            timeout = 45
        return max(timeout, 5)

    def report_llm_error(self, status_code, body, headers=None):
        """Émet LlmRelayError (parse + dédup côté coquille). Jamais de contenu."""
        try:
            error_code, retry_after = self._job._parse_llm_error(status_code, body, headers)
            request_id = ""
            try:
                if headers:
                    request_id = str(headers.get("X-Request-Id", "") or "")
            except Exception:
                pass
            self._job._send_llm_relay_error(
                status_code, error_code, retry_after=retry_after, request_id=request_id
            )
            return error_code, retry_after
        except Exception:
            return "", None

    def report_llm_network_error(self, reason):
        try:
            code = "timeout" if "timed out" in str(reason).lower() else "network_error"
            self._job._send_llm_relay_error(0, code)
        except Exception:
            pass

    def telemetry(self, span_name, attributes=None):
        try:
            self._job._send_telemetry(span_name, attributes)
        except Exception:
            pass

    def versions(self):
        """Versions du plug-in et de LibreOffice, pour un diagnostic."""
        try:
            return {"plugin": str(self._job._get_extension_version() or ""),
                    "office": str(self._job._get_lo_version() or "")}
        except Exception:
            return {"plugin": "", "office": ""}

    def log(self, message):
        try:
            self._job._log(message)
        except Exception:
            pass

    @property
    def uno_ctx(self):
        return self._job.ctx

    def toolkit(self):
        ctx = self._job.ctx
        return ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.awt.Toolkit", ctx
        )

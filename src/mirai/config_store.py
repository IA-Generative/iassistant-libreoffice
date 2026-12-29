"""Précédence de la configuration : la valeur que prend une clé.

Couches, de la plus forte à la plus faible : la réponse du Device Management
gardée en mémoire, sinon son dernier instantané, puis les réglages de
l'utilisateur, puis les défauts de l'OXT. Le modèle est toujours celui du DM, sauf
dans une version où l'utilisateur règle lui-même son service d'IA
(`user_sets_service`) : le sien y passe avant. Les clés de transport ne viennent
que de l'OXT (ou des réglages sans OXT), les réglages du poste (LOCAL_ONLY_KEYS)
jamais du DM, les secrets du poste (credentials.STORED_KEYS) que du coffre ou de
la mémoire, et un secret du DM jamais de l'instantané. Ce module ne lit aucun
fichier lui-même : les couches lui sont passées.

Module sans dépendance UNO, partagé par la coquille, `local_config` et l'add-in
=PROMPT().
"""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, NamedTuple

from . import credentials
from .log_setup import log_to_file

# Clés de la réponse /config qui portent un secret. La valeur est vidée avant
# toute écriture sur disque ; la clé reste, car sa présence est un signal
# (« llmToken » présent = proxy LLM du DM actif, cf. MainJob._llm_proxy_mode).
SECRET_DM_KEYS = frozenset({
    "llmToken", "llm_api_tokens", "embdToken", "telemetryKey", "tokenOWUI",
    "keycloak_client_secret", "keycloakClientSecret", "client_secret", "clientSecret",
    "proxy_password",
})

# Transport : seul le build (config.default.json embarqué) le fixe ; une valeur
# présente dans les réglages ne le remplace jamais.
TRANSPORT_KEYS = ("enabled", "bootstrap_urls", "bootstrap_url",
                  "bootstrap_insecure_urls", "config_path")
# Réglages du poste que le DM ne pilote jamais (réseau et confiance TLS).
LOCAL_ONLY_KEYS = frozenset({
    "proxy_enabled", "proxy_url", "proxy_username", "proxy_password",
    "proxy_allow_insecure_ssl", "ca_bundle_path",
})
# Le service d'IA de l'utilisateur, que seules gardent les versions où il le règle
# lui-même (`user_sets_service`).
USER_SERVICE_KEYS = ("llm_base_urls", "llm_api_tokens", "llm_default_models")
_SETTINGS_SECTIONS = ("config", "settings", "parameters", "mirai", "mirai_config", "miraiConfig")

TELEMETRY_DEFAULTS = {
    "telemetryEnabled": True,
    "telemetryEndpoint": "https://traces.cpin.numerique-interieur.com/v1/traces",
    "telemetryAuthorizationType": "Basic",
    "telemetryKey": "",
    "telemetrylogJson": False,
}


def truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, (int, float)):
        return value != 0
    return False


def user_sets_service(files):
    """Vrai dans une version développeur ou sans Device Management : l'utilisateur y
    règle lui-même son service d'IA. Ailleurs, seul le DM le fait."""
    return (files.package().get("developer") is True
            or not truthy(files.transport().get("enabled")))


def select_settings(config_data):
    """Premier sous-objet de réglages d'une réponse /config, ou None."""
    if not isinstance(config_data, dict):
        return None
    for key in _SETTINGS_SECTIONS:
        if isinstance(config_data.get(key), dict):
            return config_data[key]
    return None


def from_files(files, key, default=None):
    """Valeur de `key` dans les fichiers de `files` (un LocalConfig) : transport
    de l'OXT, dernier instantané du DM, réglages de l'utilisateur, défauts de l'OXT."""
    if key in TRANSPORT_KEYS:
        return files.transport().get(key, default)
    settings = files.settings()
    if key == "llm_default_models":
        if not user_sets_service(files):
            settings = {}
        elif str(settings.get(key) or "").strip():
            return settings[key]
    value = _from_snapshot(files, key)
    if value is not None:
        return value
    if key in settings:
        return settings[key]
    package = files.package()
    if key in package:
        return package[key]
    return default


def _from_snapshot(files, key):
    """Valeur de l'instantané pour `key`, ou None : ni réglage du poste, ni secret,
    ni valeur vide ; l'adresse du service d'IA compte à partir de six caractères,
    comme dans la réponse en mémoire."""
    if key in LOCAL_ONLY_KEYS or key in SECRET_DM_KEYS:
        return None
    value = files.dm_settings().get(key)
    if value in (None, ""):
        return None
    if key == "llm_default_models":
        return str(value).strip() or None
    if key == "llm_base_urls" and len(str(value)) < 6:
        return None
    return value


def read_once(files):
    """`files` tel que lu maintenant : chaque fichier est lu une seule fois, pour
    que toutes les réponses viennent du même état du disque."""
    return SimpleNamespace(**{name: (lambda layer=getattr(files, name)(): layer)
                              for name in ("transport", "settings", "dm_settings", "package")})


def merged(files):
    """Chaque clé que portent les fichiers de `files`, à la valeur que lui donne
    `from_files` : la configuration de l'add-in =PROMPT()."""
    files = read_once(files)
    keys = set().union(files.transport(), files.settings(), files.dm_settings(), files.package())
    absent = object()
    values = {key: from_files(files, key, absent) for key in keys}
    return {key: value for key, value in values.items() if value is not absent}


def local(files, key, default, scope):
    """Valeur locale de `key` : coffre ou mémoire pour les secrets du poste, sinon
    les fichiers. `files` rend le LocalConfig et `scope` la portée du coffre ; ils
    ne sont appelés que s'ils servent."""
    if key in credentials.STORED_KEYS:
        # La mémoire ne porte qu'une écriture refusée par le coffre : plus
        # récente que ce que le coffre garde encore.
        return (credentials.recall(key)
                or credentials.get_secret(key, scope()) or default)
    if key in credentials.MEMORY_KEYS:
        return credentials.recall(key) or default
    return from_files(files(), key, default)


class Sources(NamedTuple):
    """Ce que `value` lit, à la demande : la réponse du DM gardée en mémoire,
    l'adresse du service d'IA de son instantané, la lecture locale (`local`), si
    l'utilisateur règle lui-même son service d'IA, ses réglages, les modèles connus
    pour une adresse et le test d'expiration d'un jeton."""

    dm_answer: Callable[[], Any]
    snapshot_address: Callable[[], Any]
    local: Callable[[str, Any], Any]
    user_sets_service: Callable[[], bool]
    user_settings: Callable[[], dict]
    known_models: Callable[[str], list]
    expired: Callable[[Any], bool]


def value(key, default, sources):
    """Valeur de `key` : la réponse du DM en mémoire d'abord, sinon la lecture
    locale, avec les règles propres à l'adresse, au jeton et au modèle du service
    d'IA et à la télémétrie."""
    if key in TELEMETRY_DEFAULTS and default is None:
        default = TELEMETRY_DEFAULTS[key]

    if key == "llm_base_urls":
        address = _answered_address(sources)
        return sources.local("llm_base_urls", default) if address is None else address

    if key == "llm_api_tokens":
        return _llm_token(sources, default)

    if key == "llm_default_models":
        return _model(sources, default)

    config_value = _dm_setting(sources, key)
    # Valeur vidée avant l'écriture sur disque (cache réhydraté) : ce n'est
    # pas la valeur du DM, on retombe sur la lecture locale.
    if key in SECRET_DM_KEYS and config_value == "":
        config_value = None
    if key == "telemetryKey" and not config_value:
        config_value = credentials.recall(credentials.DM_TELEMETRY_KEY) or None
    if config_value is not None:
        return config_value

    return sources.local(key, default)


def _dm_setting(sources, key):
    if key in TRANSPORT_KEYS or key in LOCAL_ONLY_KEYS:
        return None
    config_cache = sources.dm_answer()
    config_data = config_cache if isinstance(config_cache, dict) else None
    if not config_data:
        return None
    settings = select_settings(config_data)
    if isinstance(settings, dict) and key in settings:
        return settings.get(key)
    return None


def snapshot_address(files):
    """Adresse du service d'IA que l'instantané du DM annonce, ou None."""
    return _from_snapshot(files, "llm_base_urls")


def _answered_address(sources):
    """Adresse du service d'IA que la réponse en mémoire annonce, ou None."""
    address = _dm_setting(sources, "llm_base_urls")
    return address if address is not None and len(str(address)) >= 6 else None


def announced_address(sources):
    """Adresse du service d'IA que le DM annonce, dans sa réponse en mémoire
    sinon dans son instantané, ou None."""
    return _answered_address(sources) or sources.snapshot_address()


def _llm_token(sources, default):
    token = dm_token(sources)
    if token:
        return token
    # L'utilisateur a enregistré sa clé pour son propre service : elle ne part
    # pas vers celui que le DM annonce, même sous la même adresse, que
    # Paramètres recopie dans les réglages.
    if announced_address(sources):
        return default
    return sources.local("llm_api_tokens", default)


def dm_token(sources):
    """Résout le llmToken en gardant token et expiration SOLIDAIRES.

    Le llmToken est court (TTL DM 3600 s par défaut) alors que le cache de
    config vit 300 s : le servir sans vérifier son expiration produit un 401
    `invalid_api_key` que rien ne rattrape. Token et `llmTokenExpiresAt`
    sont donc lus depuis la même source, cache DM d'abord puis disque.
    """
    cached = _dm_setting(sources, "llm_api_tokens")
    settings = select_settings(sources.dm_answer()) or {}
    if cached and len(str(cached)) >= 6:
        if not sources.expired(settings.get("llmTokenExpiresAt")):
            return cached
    return credentials.recall(credentials.DM_LLM_TOKEN)


def _model(sources, default):
    config_model = _dm_model(sources)
    local_model = ""
    if sources.user_sets_service():
        local_model = str(sources.user_settings().get("llm_default_models", "") or "").strip()
    elif config_model:
        log_to_file(f"Model selection (dm): {config_model}")
        return config_model
    endpoint = value("llm_base_urls", "http://127.0.0.1:5000", sources)
    models = sources.known_models(str(endpoint))
    return _pick_model(local_model, config_model, models, default)


def _dm_model(sources):
    config_model = _dm_setting(sources, "llm_default_models")
    config_model = str(config_model).strip() if config_model is not None else ""
    if not config_model:
        config_model = str(sources.local("llm_default_models", "") or "").strip()
    return config_model


def _pick_model(local_model, config_model, models, default):
    if local_model:
        if not models or local_model in models:
            log_to_file(f"Model selection (local): {local_model}")
            return local_model
        log_to_file(f"Model not found in list (local): {local_model}")

    if config_model:
        if not models or config_model in models:
            log_to_file(f"Model selection (dm): {config_model}")
            return config_model
        log_to_file(f"Model not found in list (dm): {config_model}")

    if models:
        log_to_file(f"Model selection (fallback first): {models[0]}")
        return models[0]

    fallback = local_model or config_model or default
    if fallback:
        log_to_file(f"Model selection (fallback): {fallback}")
    return fallback

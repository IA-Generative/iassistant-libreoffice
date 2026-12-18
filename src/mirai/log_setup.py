"""Journal de l'extension : <UserConfig>/mirai/mirai.log, rotation bornée.

Le profil LibreOffice est itinérant sur les postes cibles : le journal part sur
le serveur de fichiers à chaque fermeture de session, d'où la taille bornée.

Porte aussi ce que tout appel HTTP de l'extension partage : le User-Agent et le
masquage des en-têtes sensibles avant qu'ils n'atteignent le journal.
"""

import logging
import logging.handlers
import os
import threading

LOG_FILE = "mirai.log"
MAX_BYTES = 1_000_000
BACKUP_COUNT = 1

_handler = None
_lock = threading.Lock()
_frozen = False


def freeze():
    global _frozen
    _frozen = True


def unfreeze_for_tests():
    global _frozen
    _frozen = False


def install(data_dir):
    """Branche le journal sur `data_dir` (une seule fois par processus)."""
    global _handler
    if not data_dir or _frozen:
        return
    with _lock:
        if _handler is not None:
            return
        os.makedirs(data_dir, mode=0o700, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(data_dir, LOG_FILE), maxBytes=MAX_BYTES,
            backupCount=BACKUP_COUNT, encoding="utf-8", delay=True)
        handler.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
        root = logging.getLogger()
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        _handler = handler


def uninstall():
    global _handler
    with _lock:
        if _handler is None:
            return
        logging.getLogger().removeHandler(_handler)
        _handler.close()
        _handler = None


def log_to_file(message):
    """Journalise sans jamais lever : une panne de journalisation (handler
    fermé, disque plein) ne doit pas interrompre un chemin critique."""
    try:
        logging.info(message)
    except Exception:
        pass


PLUGIN_NAME = "MIrAI-LibreOffice"
_DEFAULT_USER_AGENT = PLUGIN_NAME
_current_user_agent = _DEFAULT_USER_AGENT


def build_user_agent(plugin_version="", lo_version=""):
    """Build a User-Agent string: MIrAI-LibreOffice/<plugin_ver> LibreOffice/<lo_ver>."""
    parts = [PLUGIN_NAME]
    if plugin_version:
        parts[0] = f"{PLUGIN_NAME}/{plugin_version}"
    if lo_version:
        parts.append(f"LibreOffice/{lo_version}")
    return " ".join(parts)


def set_user_agent(plugin_version="", lo_version=""):
    """Set the module-level User-Agent used by all HTTP helpers."""
    global _current_user_agent
    _current_user_agent = build_user_agent(plugin_version, lo_version)


def get_user_agent():
    """Return the current User-Agent string."""
    return _current_user_agent


def with_user_agent(headers=None):
    result = dict(headers) if headers else {}
    if "User-Agent" not in result:
        result["User-Agent"] = get_user_agent()
    return result


def redact_header_value(name, value):
    key = str(name or "").strip().lower()
    if key in ("authorization", "x-api-key", "api-key", "proxy-authorization", "x-relay-key",
               "x-user-authorization"):
        return "<redacted>"
    return value


def curl_headers_for_log(headers):
    parts = []
    for key, value in (headers or {}).items():
        safe_value = redact_header_value(key, value)
        parts.append(f"-H '{key}: {safe_value}'")
    return " ".join(parts)

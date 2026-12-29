"""Le service d'IA enregistré par l'utilisateur : une version normale n'en garde rien.

Le Device Management y fixe l'adresse, la clé et le modèle, et la fenêtre
Paramètres ne les montre pas : l'utilisateur ne pourrait ni voir ni retirer ceux
qu'une autre version a enregistrés.
"""

from .. import config_store, credentials

_KEY = "llm_api_tokens"


def refuses(key, files):
    """Vrai si cette version n'enregistre pas `key`."""
    return key in config_store.USER_SERVICE_KEYS and not config_store.user_sets_service(files)


def forget(files, log):
    """Dans une version normale, efface l'adresse, la clé et le modèle enregistrés :
    réglages, coffre et mémoire."""
    if config_store.user_sets_service(files):
        return
    settings = files.settings()
    saved = [key for key in config_store.USER_SERVICE_KEYS if key in settings]
    if credentials.recall(_KEY) or credentials.get_secret(_KEY, files.transport_scope()):
        saved.append(_KEY)
        credentials.delete_secret(_KEY)
        credentials.forget(_KEY)
    if not saved:
        return
    files.update(remove=config_store.USER_SERVICE_KEYS)
    log(f"[stockage] service d'IA de l'utilisateur effacé ({', '.join(saved)}) : "
        "celui du Device Management s'applique")

"""Le service d'IA enregistré par l'utilisateur : une version normale n'en garde rien.

Le Device Management y fixe l'adresse, la clé et le modèle : ceux qu'une autre
version a enregistrés masqueraient les siens.
"""

from .. import config_store, credentials

_KEY = "llm_api_tokens"


def refuses(key, files):
    """Vrai si cette version n'enregistre pas `key`."""
    return key in config_store.USER_SERVICE_KEYS and not config_store.user_sets_service(files)


def _holds_key(files):
    return bool(credentials.recall(_KEY)
                or credentials.get_secret(_KEY, files.transport_scope()))


def forget(files, log):
    """Dans une version normale, efface l'adresse, la clé et le modèle enregistrés :
    réglages, coffre et mémoire."""
    if config_store.user_sets_service(files):
        return
    settings = files.settings()
    saved = [key for key in config_store.USER_SERVICE_KEYS
             if key in settings or (key == _KEY and _holds_key(files))]
    if not saved:
        return
    # Les réglages d'abord : si leur écriture échoue, la clé reste à trouver par
    # l'essai suivant, qui la nommera dans le journal.
    files.update(remove=config_store.USER_SERVICE_KEYS)
    credentials.delete_secret(_KEY)
    credentials.forget(_KEY)
    if _holds_key(files):
        saved = [key for key in saved if key != _KEY]
        log(f"[secrets] {_KEY} : le coffre ne l'a pas effacé, nouvel essai au prochain démarrage")
    if saved:
        log(f"[stockage] service d'IA de l'utilisateur effacé ({', '.join(saved)}) : "
            "celui du Device Management s'applique")

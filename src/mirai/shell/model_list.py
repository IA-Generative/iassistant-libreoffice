"""Listes des modèles du service d'IA, gardées par le processus.

Une lecture du modèle s'en sert sans jamais attendre le réseau : la demande
/models peut prendre dix secondes, et la lecture se fait sur le thread
principal. L'ouverture de la palette les rafraîchit en arrière-plan.
"""

import logging
import threading
import time

# Compté depuis la dernière tentative, réussie ou non : un service injoignable
# n'est pas redemandé à chaque ouverture.
REFRESH_AFTER_SECONDS = 300


def _details(item, name):
    """Les détails rangés sous `name` : chaque service d'IA remplit les siens à sa façon."""
    found = item.get(name)
    return found if isinstance(found, dict) else {}


def description(item):
    """Ce que le service d'IA dit du modèle `item` de sa réponse /models, ou ""."""
    info = _details(item, "info")
    meta = _details(info, "meta")
    return str(meta.get("description") or info.get("description")
               or item.get("description") or item.get("summary") or "")


def label(item):
    """Sa description, à défaut son nom ou son propriétaire."""
    return description(item) or str(item.get("name") or item.get("owned_by") or "")


class ModelLists:
    """Une liste par adresse du service d'IA ; le jeton n'en fait pas partie,
    le Device Management en délivre un neuf à chaque /config."""

    def __init__(self):
        self._lock = threading.Lock()
        self._lists = {}
        self._attempted_at = {}

    def known(self, address):
        """Dernière liste reçue pour `address` ; vide tant qu'aucune n'est arrivée."""
        with self._lock:
            return list(self._lists.get(address, []))

    def remember(self, address, models):
        """Retient une liste que l'appelant vient de recevoir."""
        with self._lock:
            self._lists[address] = list(models)

    def refresh(self, address_of, fetch, prepare=lambda: None):
        """Dans un thread : `prepare()`, puis `fetch(adresse)` pour l'adresse que
        rend `address_of()`, si la dernière tentative pour elle a plus de
        REFRESH_AFTER_SECONDS. Un `prepare()` qui lève n'empêche pas la demande.
        Une tentative qui lève garde la liste précédente ; une réponse, même
        vide, la remplace."""
        threading.Thread(target=self._refresh, args=(address_of, fetch, prepare),
                         daemon=True).start()

    def _refresh(self, address_of, fetch, prepare):
        try:
            prepare()
        except Exception as exc:
            logging.info(f"[models] attente de la configuration impossible : {exc}")
        try:
            address = address_of()
        except Exception as exc:
            logging.info(f"[models] rafraîchissement de la liste impossible : {exc}")
            return
        now = time.time()
        with self._lock:
            attempted_at = self._attempted_at.get(address)
            if attempted_at is not None and now - attempted_at < REFRESH_AFTER_SECONDS:
                return
            self._attempted_at[address] = now
        try:
            models = list(fetch(address))
        except Exception:
            return
        self.remember(address, models)

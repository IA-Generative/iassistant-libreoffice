"""Communications du Device Management : ce que le poste montre, ce qu'il
retient avoir lu, et la boîte d'envoi de ses acquittements.

Le fichier `dm_acks_pending.json` ne porte que des identifiants, ceux d'un seul
Device Management (chacun numérote les siens) : `seen`, lus sur ce poste et
encore listés par le DM, et `pending`, dont l'acquittement n'est pas arrivé.
"""

import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request

from .. import local_config, log_setup
from . import dm_bases

ACKS_FILE = "dm_acks_pending.json"
# Un sondage attend une réponse que le poste ne sait pas donner.
SHOWN_TYPES = ("announcement", "alert", "changelog")
ACK_TIMEOUT_SECONDS = 10


def served(response):
    """Bloc `communications` d'une réponse /config du schéma qui le définit ;
    None si elle n'en porte pas."""
    meta = response.get("meta") if isinstance(response, dict) else None
    if not isinstance(meta, dict) or meta.get("schema_version") != 2:
        return None
    block = response.get("communications")
    return list(block) if isinstance(block, list) else None


def _identifier(item):
    identifier = item.get("id") if isinstance(item, dict) else None
    if isinstance(identifier, bool) or not isinstance(identifier, (int, str)):
        return None
    return None if identifier == "" else identifier


def _path(config):
    return os.path.join(config.dir, ACKS_FILE) if config.dir else ""


def _state(path, base):
    """Ce que le fichier retient pour le Device Management `base` ; rien quand
    il est celui d'un autre."""
    data = local_config.read_json(path) if path else {}
    ours = bool(data.get("dm")) and dm_bases.same_base(data.get("dm"), base)
    return {"dm": base,
            "seen": list(data.get("seen") or []) if ours else [],
            "pending": list(data.get("pending") or []) if ours else []}


def _store(path, state):
    if not path or state == local_config.read_json(path):
        return
    if state["seen"] or state["pending"] or os.path.exists(path):
        local_config.write_json_atomic(path, state)


def ack_sender(job, base):
    """Rend `send(identifiant)` : l'acquittement envoyé au Device Management
    `base` avec la paire relais et l'UUID du poste. `send` rend le statut HTTP,
    ou None quand aucune réponse n'est arrivée ou que le poste n'a pas de paire
    relais pour ce DM."""
    def send(identifier):
        relay = job._relay_headers(base)
        if not relay:
            return None
        client_uuid = str(job._ensure_plugin_uuid() or "")
        url = (f"{str(base).rstrip('/')}/communications/"
               f"{urllib.parse.quote(str(identifier), safe='')}/ack")
        request = urllib.request.Request(
            url, data=json.dumps({"client_uuid": client_uuid}).encode("utf-8"), method="POST",
            headers=log_setup.with_user_agent({"Content-Type": "application/json",
                                               "X-Client-UUID": client_uuid, **relay}))
        try:
            with job._urlopen(request, context=job.get_ssl_context(base),
                              timeout=ACK_TIMEOUT_SECONDS) as response:
                response.read()
                return getattr(response, "status", None) or 200
        except urllib.error.HTTPError as exc:
            return exc.code
        except Exception as exc:
            logging.info(f"[communications] acquittement {identifier} non parti : {exc}")
            return None
    return send


class Communications:
    """Une par processus : le dernier bloc servi et l'accès au fichier."""

    def __init__(self):
        # None tant qu'aucune réponse de ce processus n'a porté le bloc :
        # l'instantané en tient lieu.
        self.served = None
        self._lock = threading.Lock()
        self._sending = False

    def to_show(self, config, base):
        """Communications à montrer, dans l'ordre servi : [{id, title, body}]."""
        block = self.served
        if block is None:
            block = served(config.snapshot().get("config_data")) or []
        seen = _state(_path(config), base)["seen"]
        return [{"id": _identifier(item), "title": str(item.get("title") or ""),
                 "body": str(item.get("body") or "")}
                for item in block
                if _identifier(item) is not None and item.get("type") in SHOWN_TYPES
                and _identifier(item) not in seen]

    def acknowledge(self, config, base, identifiers, send):
        """Retient `identifiers` comme lus sur ce poste et lance leur envoi au
        Device Management `base`, sans l'attendre."""
        if not identifiers:
            return
        path = _path(config)
        with self._lock:
            state = _state(path, base)
            for identifier in identifiers:
                for kept in (state["seen"], state["pending"]):
                    if identifier not in kept:
                        kept.append(identifier)
            _store(path, state)
        self._flush_in_background(path, base, send)

    def answered(self, config, base, block, send):
        """Le Device Management `base` vient de répondre à /config, avec le bloc
        `block` (None s'il n'en porte pas) : la boîte d'envoi repart."""
        path = _path(config)
        with self._lock:
            state = _state(path, base)
            if block is not None:
                self.served = block
                listed = [_identifier(item) for item in block]
                # Un acquittement en attente n'est pas encore connu du DM : une
                # réponse qui ne liste plus la communication n'en dit rien.
                state["seen"] = [identifier for identifier in state["seen"]
                                 if identifier in listed or identifier in state["pending"]]
            _store(path, state)
        if state["pending"]:
            self._flush_in_background(path, base, send)

    def _flush_in_background(self, path, base, send):
        threading.Thread(target=self._flush, args=(path, base, send),
                         name="mirai-acks", daemon=True).start()

    def _flush(self, path, base, send):
        with self._lock:
            pending = _state(path, base)["pending"]
            if self._sending or not pending:
                return
            self._sending = True
        ruled = []
        try:
            for identifier in pending:
                status = send(identifier)
                # Sans réponse, ou paire relais refusée : les suivants auraient
                # le même sort.
                if status is None or status == 401:
                    break
                if 200 <= status < 300 or 400 <= status < 500:
                    ruled.append(identifier)
        finally:
            with self._lock:
                self._sending = False
                state = _state(path, base)
                state["pending"] = [identifier for identifier in state["pending"]
                                    if identifier not in ruled]
                _store(path, state)

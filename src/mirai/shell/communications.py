"""Communications du Device Management : ce que le poste montre, ce qu'il
retient avoir lu, et la boîte d'envoi de ses acquittements.

Le fichier `dm_acks_pending.json` ne porte que des identifiants. Chaque Device
Management numérote les siens : `seen` les range par DM, pour qu'un aller-retour
entre deux DM ne remontre rien ; `pending`, la boîte d'envoi, n'appartient qu'au
DM nommé par `dm`, et se vide quand un autre répond à /config.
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
# Au-delà de ce nombre d'identifiants lus pour un DM, les plus anciens sont
# oubliés, sauf ceux que ce DM liste encore.
SEEN_KEPT = 200


def served(response):
    """Bloc `communications` d'une réponse /config du schéma qui le définit ;
    None si elle n'en porte pas."""
    meta = response.get("meta") if isinstance(response, dict) else None
    if not isinstance(meta, dict) or meta.get("schema_version") != 2:
        return None
    block = response.get("communications")
    return list(block) if isinstance(block, list) else None


def _usable(identifier):
    return (isinstance(identifier, (int, str)) and not isinstance(identifier, bool)
            and identifier != "")


def _identifier(item):
    identifier = item.get("id") if isinstance(item, dict) else None
    return identifier if _usable(identifier) else None


def _identifiers(value):
    return [entry for entry in value if _usable(entry)] if isinstance(value, list) else []


def _path(config):
    return os.path.join(config.dir, ACKS_FILE) if config.dir else ""


def _load(path):
    """Contenu du fichier ; ce qui n'a pas la forme attendue vaut vide."""
    data = local_config.read_json(path) if path else {}
    pending, seen = data.get("pending"), data.get("seen")
    return {"dm": str(data.get("dm") or ""), "pending": _identifiers(pending),
            "seen": {str(base): _identifiers(identifiers) for base, identifiers in seen.items()
                     if isinstance(identifiers, list)} if isinstance(seen, dict) else {}}


def _store(path, state):
    if not path or state == _load(path):
        return
    if state["pending"] or any(state["seen"].values()) or os.path.exists(path):
        local_config.write_json_atomic(path, state)


def _owes(state, base):
    return bool(state["dm"]) and dm_bases.same_base(state["dm"], base)


def _seen(state, base):
    return next((identifiers for known, identifiers in state["seen"].items()
                 if dm_bases.same_base(known, base)), [])


def _mark_seen(state, base, identifiers, listed):
    """`listed` : ce que le DM liste. Oublier un identifiant qu'il liste encore
    remontrerait sa communication."""
    known = next((known for known in state["seen"] if dm_bases.same_base(known, base)), base)
    seen = state["seen"].get(known, [])
    seen += [identifier for identifier in identifiers if identifier not in seen]
    excess = max(0, len(seen) - SEEN_KEPT)
    forgotten = [identifier for identifier in seen if identifier not in listed][:excess]
    state["seen"][known] = [identifier for identifier in seen if identifier not in forgotten]


def _send_each(identifiers, send):
    """Rend (ceux sur lesquels le DM a statué, faux si la passe doit s'arrêter).
    Accepté (2xx) ou refusé pour de bon (4xx), l'acquittement n'a plus à partir.
    Sans réponse, ou paire relais refusée (401), les suivants auraient le même
    sort."""
    ruled = []
    for identifier in identifiers:
        status = send(identifier)
        if status is None or status == 401:
            return ruled, False
        if 200 <= status < 300 or 400 <= status < 500:
            ruled.append(identifier)
    return ruled, True


def ack_sender(job, base):
    """Rend `send(identifiant)` : l'acquittement envoyé au Device Management
    `base` avec la paire relais et l'UUID du poste. `send` rend le statut HTTP,
    ou None quand aucune réponse n'est arrivée ou que le poste n'a pas de paire
    relais pour ce DM."""
    def send(identifier):
        try:
            relay = job._relay_headers(base)
            if not relay:
                return None
            client_uuid = str(job._ensure_plugin_uuid() or "")
            url = (f"{str(base).rstrip('/')}/communications/"
                   f"{urllib.parse.quote(str(identifier), safe='')}/ack")
            request = urllib.request.Request(
                url, data=json.dumps({"client_uuid": client_uuid}).encode("utf-8"),
                method="POST", headers=log_setup.with_user_agent({
                    "Content-Type": "application/json", "X-Client-UUID": client_uuid, **relay}))
            with job._urlopen(request, context=job.get_ssl_context(base),
                              timeout=ACK_TIMEOUT_SECONDS) as response:
                response.read()
                return getattr(response, "status", None) or 200
        except urllib.error.HTTPError as exc:
            return exc.code
        except Exception as exc:
            logging.info(f"[communications] acquittement {identifier!r} non parti : {exc}")
            return None
    return send


class Communications:
    """Une par processus : la dernière réponse du Device Management et l'accès
    au fichier."""

    def __init__(self):
        # (DM, bloc) de la dernière réponse /config de ce processus ; None tant
        # qu'aucune n'est arrivée : l'instantané en tient lieu.
        self._served = None
        # Le DM dont le dialogue montre les communications : celui à qui leur
        # acquittement est dû, même si un autre a répondu entre-temps ; et les
        # identifiants de la liste dont elles viennent.
        self._shown_from = ""
        self._listed = []
        self._lock = threading.Lock()
        self._flushing = []

    def to_show(self, config, active):
        """Communications à montrer, dans l'ordre servi : [{id, title, body}].
        `active` est le DM actif, celui dont vient l'instantané."""
        base, block = self._served or (
            active, served(config.snapshot().get("config_data")) or [])
        self._shown_from = base
        self._listed = [_identifier(item) for item in block]
        seen = _seen(_load(_path(config)), base)
        return [{"id": _identifier(item), "title": str(item.get("title") or ""),
                 "body": str(item.get("body") or "")}
                for item in block
                if _identifier(item) is not None and item.get("type") in SHOWN_TYPES
                and _identifier(item) not in seen]

    def acknowledge(self, config, active, identifiers, sender):
        """Retient `identifiers`, que `to_show` vient de donner, comme lus sur ce
        poste, et lance leur envoi sans l'attendre ; `sender(dm)` rend la
        fonction d'envoi vers ce DM. Rien n'est dû à un DM qui n'est plus
        `active`, le DM actif."""
        base = self._shown_from
        if not identifiers or not base:
            return
        path = _path(config)
        owed = dm_bases.same_base(base, active)
        with self._lock:
            state = _load(path)
            _mark_seen(state, base, identifiers, self._listed)
            if owed:
                if not _owes(state, base):
                    state["dm"], state["pending"] = base, []
                state["pending"] += [identifier for identifier in identifiers
                                     if identifier not in state["pending"]]
            _store(path, state)
        if owed:
            self._flush_in_background(path, base, sender(base))

    def answered(self, config, base, block, send):
        """Le Device Management `base` vient de répondre à /config, avec le bloc
        `block` (None s'il n'en porte pas) : la boîte d'envoi repart, vidée si
        elle était celle d'un autre DM."""
        path = _path(config)
        with self._lock:
            self._served = (base, block or [])
            state = _load(path)
            if not _owes(state, base):
                state["dm"], state["pending"] = base, []
            _store(path, state)
        if state["pending"]:
            self._flush_in_background(path, base, send)

    def _flush_in_background(self, path, base, send):
        threading.Thread(target=self._flush, args=(path, base, send),
                         name="mirai-acks", daemon=True).start()

    def _flush(self, path, base, send):
        """Envoie à `base` ce que la boîte lui doit, une seule série à la fois
        par DM ; ce que le dialogue y ajoute pendant un envoi part à la suite."""
        with self._lock:
            if any(dm_bases.same_base(base, running) for running in self._flushing):
                return
            self._flushing.append(base)
        tried = []
        try:
            while self._send_pass(path, base, send, tried):
                pass
        except Exception as exc:
            # Une passe a échoué, le plus souvent parce que le fichier ne
            # s'écrit pas : ce qui reste dû repart après le /config suivant.
            logging.info(f"[communications] envoi des acquittements interrompu : {exc}")
            with self._lock:
                self._flushing.remove(base)

    def _send_pass(self, path, base, send, tried):
        """Une passe sur ce qui n'a pas encore été tenté ; faux quand la série
        est finie, et `base` n'est alors plus en cours d'envoi."""
        with self._lock:
            state = _load(path)
            waiting = [identifier for identifier in state["pending"]
                       if identifier not in tried] if _owes(state, base) else []
            if not waiting:
                self._flushing.remove(base)
                return False
        tried += waiting
        ruled, reachable = _send_each(waiting, send)
        with self._lock:
            state = _load(path)
            # La boîte a pu passer à un autre DM pendant l'envoi : elle n'est
            # alors plus à réécrire.
            if ruled and _owes(state, base):
                state["pending"] = [identifier for identifier in state["pending"]
                                    if identifier not in ruled]
                _store(path, state)
            if not reachable:
                self._flushing.remove(base)
            return reachable

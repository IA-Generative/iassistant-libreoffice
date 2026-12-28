"""Une mise à jour du tableau de suivi, jouée hors du thread principal.

La synchro reste la macro vendue (`vendor/astro_synchro.py`). Ce module la fait
tourner dans un thread de travail : le réseau y attend sans figer Calc, et
chaque geste sur le classeur repasse par le thread principal (`OnMainThread`).
Il compte ce qui s'est passé pour le volet, pour la télémétrie et pour le
diagnostic que l'agent lit au téléphone.

Rien de ce qui sort d'ici (télémétrie, diagnostic, journal) ne porte une
valeur de cellule, un intitulé de colonne, le jeton ni l'adresse d'Astro :
des nombres, des durées, des motifs.
"""

import gc
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime

from ..vendor import astro_synchro as vendor

SIMULATION, WRITE = "simulation", "ecriture"
# Sans I, L, O, U, 0 ni 1 : le code se dicte au téléphone sans se confondre.
_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
# Un geste sur le classeur attend son tour sur le thread principal ; au-delà,
# une boîte modale le retient et la synchro s'arrête en le disant.
CALL_TIMEOUT_S = 120.0
STOPPED = "ARRET_DEMANDE"
STOPPED_MESSAGE = ("Mise à jour arrêtée à votre demande. Ce qui était déjà écrit est juste ; "
                   "relancez pour reprendre là où elle s'est arrêtée.")
NOT_STARTED = "REGLAGES"


def assist_code():
    """Le code d'assistance d'une mise à jour, « K7M-2QX » : il est affiché à
    l'agent et part dans la télémétrie, pour que l'assistance retrouve la trace."""
    letters = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    return f"{letters[:3]}-{letters[3:]}"


class _Block:
    """Un bloc `with` de la macro, dont l'entrée et la sortie touchent le classeur."""

    def __init__(self, block, call):
        self._block = block
        self._call = call

    def __enter__(self):
        return self._call(self._block.__enter__)

    def __exit__(self, *exc):
        return self._call(lambda: self._block.__exit__(*exc))


class OnMainThread:
    """Un classeur ou une feuille de la macro dont chaque geste s'exécute sur le
    thread principal. `call(fn)` y exécute `fn` et rend son résultat ; `seen`
    reçoit chaque geste (nom de la feuille, geste, arguments)."""

    def __init__(self, target, call, seen=None, name=""):
        self._target = target
        self._call = call
        self._seen = seen
        self._name = name

    def __getattr__(self, attribute):
        method = getattr(self._target, attribute)

        def on_main_thread(*args, **kwargs):
            if self._seen is not None:
                self._seen(self._name, attribute, args)
            result = self._call(lambda: method(*args, **kwargs))
            if hasattr(result, "rangee"):
                return OnMainThread(result, self._call, self._seen, str(args[0]) if args else "")
            if hasattr(result, "__enter__"):
                return _Block(result, self._call)
            return result

        return on_main_thread


@dataclass
class Counters:
    """Ce qu'une mise à jour a coûté, en nombres seulement."""
    reads: int = 0            # lectures d'Astro
    lines: int = 0            # lignes reçues d'Astro
    network_ms: int = 0
    gestures: int = 0         # gestes sur le classeur
    waiting: int | None = None    # lignes qu'Astro n'avait pas fini de calculer


class _WatchedAstro:
    """Le client de la macro, compté, et qui s'arrête quand l'agent le demande."""

    def __init__(self, client, counters, stop, progress, clock):
        self._client = client
        self._counters = counters
        self._stop = stop
        self._progress = progress
        self._clock = clock

    def _read(self, read):
        if self._stop.is_set():
            raise vendor.Arret(STOPPED_MESSAGE, STOPPED)
        started = self._clock()
        try:
            answer = read()
        finally:
            self._counters.reads += 1
            self._counters.network_ms += int((self._clock() - started) * 1000)
        self._counters.lines += len(answer.get("lignes") or ())
        self._progress(f"Lecture d'Astro : {self._counters.lines} lignes reçues…")
        return answer

    def tete(self):
        answer = self._read(self._client.tete)
        self._counters.waiting = answer.get("en_attente")
        return answer

    def delta(self, apres, generation):
        return self._read(lambda: self._client.delta(apres, generation))

    def remontee(self, suite, generation, depuis):
        return self._read(lambda: self._client.remontee(suite, generation, depuis))


@dataclass
class Outcome:
    """Le résultat d'une mise à jour, pour le volet, la télémétrie et le diagnostic."""
    code: str
    mode: str
    done: bool = False
    motif: str = ""
    message: str = ""
    counts: dict = field(default_factory=dict)
    remarks: tuple = ()     # ce que la macro a remarqué dans le tableau, en phrases
    counters: Counters = field(default_factory=Counters)
    duration_ms: int = 0

    def telemetry(self):
        """Ce qui part en télémétrie : nombres, durées, motif. Jamais le message,
        qui peut citer un intitulé de colonne du tableau."""
        attributes = {
            "astro.code": self.code,
            "astro.mode": self.mode,
            "astro.status": "done" if self.done else (self.motif or "ERREUR"),
            "astro.duration_ms": self.duration_ms,
            "astro.network_ms": self.counters.network_ms,
            "astro.reads": self.counters.reads,
            "astro.lines": self.counters.lines,
            "astro.gestures": self.counters.gestures,
        }
        for name, value in self.counts.items():
            attributes[f"astro.{name}"] = value
        return attributes


_COUNTS = ("nouvelles", "modifiees", "a_arbitrer", "retirees", "absentes", "en_double")


def read_cell(sheet, cell):
    """Le texte d'une cellule de l'onglet « Astro », par (rang, colonne) de la macro."""
    row, column = cell
    return vendor.texte_de(sheet.rangee(row, column + 1)[column]).strip()


def workbook_of(document):
    """Le classeur de la macro pour ce document Calc."""
    return vendor.ClasseurUno(document)


def access(workbook):
    """(adresse, jeton) de l'onglet « Astro », vides s'ils manquent. Thread principal."""
    sheet = workbook.feuille(vendor.REGLAGES)
    if sheet is None:
        return "", ""
    return read_cell(sheet, vendor.ADRESSE).rstrip("/"), read_cell(sheet, vendor.JETON)


def workbook_state(workbook):
    """Où en est ce classeur, pour guider l'agent. Thread principal."""
    state = {"read_only": bool(workbook.en_lecture_seule()), "settings": False,
             "token": False, "address": False, "synced": False, "last": "", "result": ""}
    sheet = workbook.feuille(vendor.REGLAGES)
    if sheet is None:
        return state
    state["settings"] = True
    state["token"] = bool(read_cell(sheet, vendor.JETON))
    state["address"] = bool(read_cell(sheet, vendor.ADRESSE))
    state["synced"] = bool(read_cell(sheet, vendor.CURSEUR))
    state["last"] = read_cell(sheet, vendor.QUAND)
    state["result"] = read_cell(sheet, vendor.BILAN)
    return state


def save_access(workbook, token, address):
    """Écrit le jeton et l'adresse d'Astro dans l'onglet « Astro », que la macro
    crée au besoin. Une valeur vide laisse la cellule comme elle est."""
    if workbook.feuille(vendor.REGLAGES) is None:
        # Sans onglet, la macro le crée et s'arrête là, avant tout réseau.
        vendor.lancer(workbook)
    sheet = workbook.feuille(vendor.REGLAGES)
    for cell, value in ((vendor.JETON, token), (vendor.ADRESSE, address)):
        if value:
            sheet.ecrire(cell[0], cell[1], value)
    sheet.masquer_valeur(*vendor.JETON)


def check_access(address, token, *, create_client=vendor.ClientAstro):
    """Une seule lecture d'Astro, sa tête : rend ("ok", lignes en attente, source)
    ou (motif, None, None). `source` : voir `source_of`. Réseau : thread de travail."""
    try:
        head = create_client(address, token).tete()
    except vendor.ErreurAstro as error:
        return error.code, None, None
    return "ok", head.get("en_attente"), source_of(head)


def _moment(value):
    """Une date ISO d'Astro, à l'heure du poste ; None si elle manque."""
    try:
        return datetime.fromisoformat(str(value)).astimezone()
    except ValueError:
        return None


def source_of(head):
    """D'où viennent les données, d'après la tête d'Astro : le nom de
    l'organisation lue ("" si Astro ne le dit pas), jusqu'à quand Astro est à
    jour de Télérecours (`until`) et la fin de sa dernière synchro (`last`).
    Les deux diffèrent : une synchro d'une période passée finit aujourd'hui
    sans mettre Astro à jour d'aujourd'hui. `known` est faux quand Astro ne
    rend aucune des deux dates (version d'avant) ; une date vaut None quand
    Astro ne la rend pas ou qu'aucune synchro n'a abouti."""
    organisation = head.get("organisation")
    organisation = organisation if isinstance(organisation, dict) else {}
    code = str(organisation.get("code") or "")
    name = str(organisation.get("nom") or "") or (f"Organisation {code}" if code else "")
    return {"name": name,
            "known": "derniere_synchro" in head or "a_jour_jusqu_au" in head,
            "until": _moment(head.get("a_jour_jusqu_au")),
            "last": _moment(head.get("derniere_synchro"))}


def run(workbook, mode, *, code, call, stop, progress,
        create_client=vendor.ClientAstro, clock=time.monotonic):
    """Joue la macro sur `workbook` depuis un thread de travail et rend son
    `Outcome`. `call(fn)` exécute un geste sur le thread principal ; `progress`
    reçoit une phrase d'avancement ; `stop` est l'arrêt demandé par l'agent."""
    outcome = Outcome(code=code, mode=mode)
    counters = outcome.counters
    started = clock()

    def seen(sheet, gesture, args):
        counters.gestures += 1
        # Ce que la macro écrit en B8 pendant qu'elle avance vaut aussi pour le volet.
        if (sheet == vendor.REGLAGES and gesture == "ecrire"
                and tuple(args[:2]) == vendor.BILAN and str(args[2]).startswith("⏳")):
            progress(str(args[2]))

    def client(address, token):
        return _WatchedAstro(create_client(address, token), counters, stop, progress, clock)

    marshalled = OnMainThread(workbook, call, seen)
    collecting = gc.isenabled()
    # Le ramasse-miettes de Python se déclenche dans n'importe quel thread. Dans
    # ce worker, il libérerait des objets UNO pendant que le thread principal
    # tient le verrou de LibreOffice : le temps de la mise à jour il est donc
    # suspendu, et c'est le thread principal qui ramasse à la fin.
    gc.disable()
    try:
        sheet = marshalled.feuille(vendor.REGLAGES)
        wanted = "oui" if mode == SIMULATION else "non"
        # Écrit seulement s'il change : chaque écriture est un geste de plus à annuler.
        if sheet is not None and read_cell(sheet, vendor.SIMULATION).lower() != wanted:
            sheet.ecrire(*vendor.SIMULATION, wanted)
        summary = vendor.lancer(marshalled, creer_client=client)
        _conclude(outcome, summary, marshalled)
    except Exception as error:
        # Le nom seulement : le texte d'une erreur peut citer une cellule.
        outcome.motif = type(error).__name__
        outcome.message = ("La mise à jour s'est arrêtée sur une erreur inattendue. "
                           "Donnez le code d'assistance à votre support.")
    finally:
        _collect_on_main_thread(call, collecting)
    outcome.duration_ms = int((clock() - started) * 1000)
    return outcome


def _collect_on_main_thread(call, enable):
    try:
        call(gc.collect)
    except Exception:
        pass        # thread principal retenu ou fermé : le prochain ramassage s'en charge
    if enable:
        gc.enable()


def _conclude(outcome, summary, workbook):
    if summary is None:
        # La macro n'a pas commencé : elle a dit pourquoi en B8.
        sheet = workbook.feuille(vendor.REGLAGES)
        outcome.motif = NOT_STARTED
        outcome.message = read_cell(sheet, vendor.BILAN) if sheet is not None else ""
        return
    outcome.done = summary.get("etat") == "terminee"
    outcome.motif = str(summary.get("motif") or "")
    outcome.message = str(summary.get("message") or "")
    outcome.counts = {name: int(summary[name]) for name in _COUNTS if name in summary}
    outcome.remarks = tuple(getattr(workbook, "remarques", ()))


_ACCESS = {True: "connexion MIrAI de l’agent, par le relais du DM", False: "jeton du classeur"}


def diagnostic(outcome, state, versions, *, session=False):
    """Le texte que l'agent copie pour l'assistance : rien du tableau, rien d'un
    secret. `state` vient de `workbook_state`, `versions` de la coquille."""
    lines = [
        "Diagnostic MIrAI · synchro Astro",
        f"Code d'assistance : {outcome.code if outcome else 'aucune mise à jour lancée'}",
        f"MIrAI {versions.get('plugin') or '?'} · LibreOffice {versions.get('office') or '?'}"
        f" · macro {vendor_revision()}",
        f"Accès à Astro : {_ACCESS[bool(session)]}"
        f" · onglet Astro {_yes(state.get('settings'))}"
        f" · jeton {_yes(state.get('token'))} · adresse {_yes(state.get('address'))}",
        f"Classeur : lecture seule {_yes(state.get('read_only'))}"
        f" · déjà synchronisé {_yes(state.get('synced'))}",
    ]
    if outcome:
        counters = outcome.counters
        lines += [
            f"Dernière action : {outcome.mode} · "
            f"{'réussie' if outcome.done else 'arrêtée (' + (outcome.motif or 'ERREUR') + ')'}",
            f"Durée {outcome.duration_ms} ms dont réseau {counters.network_ms} ms · "
            f"{counters.reads} lectures · {counters.lines} lignes reçues · "
            f"{counters.gestures} gestes sur le classeur",
            "Résultat : " + ", ".join(f"{name} {value}" for name, value in outcome.counts.items()),
        ]
    return "\n".join(lines)


def _yes(value):
    return "oui" if value else "non"


def vendor_revision():
    """Le commit d'astree-tr-dn dont la macro vendue est la copie, en court."""
    with open(vendor.__file__, encoding="utf-8") as source:
        for line in source:
            if line.startswith("# Source :") and "commit " in line:
                return line.rsplit("commit ", 1)[1].strip()[:7]
            if not line.startswith("#"):
                break
    return "?"

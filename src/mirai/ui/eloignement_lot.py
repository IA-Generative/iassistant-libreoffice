"""Plusieurs actes d'un même dossier, créés d'un seul geste.

Éloignement crée chaque acte dans le dossier dès la demande : il y est
rattaché sans autre geste de l'agent. Les actes sont demandés l'un après
l'autre, chacun s'ouvre lié dans sa fenêtre, et un seul compte rendu clôt le lot.
"""

from . import eloignement as ui


def report(dossier, created, failed):
    """Le compte rendu d'un lot : ce qui est dans le dossier, ce qui n'y est pas."""
    first = f"{len(created)} acte(s) créé(s) et rattaché(s) au dossier n° {dossier.get('id')}"
    lines = [first + (f", {len(failed)} non créé(s)." if failed else ".")]
    if failed:
        lines.append("")
        lines.append("Non créé(s) :")
        lines.extend(f"- {ui.modele_line(modele)} : {error}" for modele, error in failed)
    return "\n".join(lines)


class Lot:
    """`jobs` : les couples (modèle, options choisies), dans l'ordre de création.

    `on_done(compte rendu)` rend vrai s'il l'a montré ; sinon (l'onglet a été
    fermé entre-temps), ou si un acte manque, une boîte de message le dit."""

    def __init__(self, session, model, dossier, jobs, on_done=None):
        self.session, self.model, self.dossier = session, model, dossier
        self.jobs = list(jobs)
        self.on_done = on_done or (lambda _text: False)
        self.created, self.failed = [], []
        self.retried = set()        # actes redemandés après une reconnexion : une fois chacun
        self.progress = None

    def start(self):
        self.progress = ui.Progress(
            self.session, f"Création de {len(self.jobs)} actes dans Éloignement…")
        self._next()

    def _next(self):
        done = len(self.created) + len(self.failed)
        if done == len(self.jobs):
            self._finish()
            return
        modele, chosen = self.jobs[done]
        args = {"dossier": str(self.dossier.get("id")), "modele": str(modele.get("id")),
                "modele_nom": str(modele.get("nom") or ""), "_header": self.dossier}
        if chosen:
            args["options"] = chosen
        ui.call_tool(self.session, self.model, "eloignement_generer_acte", args,
                     lambda result: self._answered(modele, result))

    def _answered(self, modele, result):
        if result.ok:
            self.created.append(modele)
        elif not self._reconnected(modele, result.error):
            self.failed.append((modele, result.error))
        self._next()

    def _reconnected(self, modele, error):
        """Vrai si la session vient d'être retrouvée pour cet acte, qui sera
        alors redemandé ; une seconde perte sur le même acte est un échec."""
        key = len(self.created) + len(self.failed)
        if key in self.retried:
            return False
        try:
            found = ui.offer_reconnect(self.session, error)
        except Exception:
            return False
        if found:
            self.retried.add(key)
        return found

    def _finish(self):
        text = report(self.dossier, self.created, self.failed)
        try:
            self.progress.close()
            shown = self.on_done(text)
        except Exception:
            shown = False
        if self.failed or not shown:
            ui.message(self.session, ui.TITLE, text)

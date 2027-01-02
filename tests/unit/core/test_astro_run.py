"""Une mise à jour du tableau de suivi jouée hors du thread principal : chaque
geste sur le classeur repasse par le thread principal, et ce qui en sort
(télémétrie, diagnostic) ne porte que des nombres."""

import re
import threading
from datetime import UTC, datetime

import pytest

from src.mirai.core import astro_run as run
from src.mirai.vendor import astro_synchro as vendor
from tests.stubs.fake_astro import FakeWorkbook

SUMMARY = {"etat": "terminee", "motif": None, "nouvelles": 4, "modifiees": 2, "a_arbitrer": 1,
           "retirees": 0, "absentes": 0, "en_double": 3,
           "message": "4 nouvelles… colonne « Nom du requérant »"}


class MainThread:
    """Le thread principal : exécute et note chaque geste qu'on lui confie."""

    def __init__(self):
        self.calls = 0

    def __call__(self, fn):
        self.calls += 1
        return fn()


class ScriptedAstro:
    """Astro : une tête, puis un lot de lignes."""

    def __init__(self, _address="", _token="", head=None, error=None):
        self._head = head or {"generation": "g", "tete": 5, "en_attente": 0}
        self._error = error

    def tete(self):
        if self._error:
            raise self._error
        return self._head

    def remontee(self, _suite, _generation, _depuis):
        return {"lignes": [{}, {}, {}]}

    def delta(self, _apres, _generation):
        return {"lignes": [{}]}


def a_macro(summary=SUMMARY, reads=("tete", "remontee", "delta")):
    """La macro, réduite à ce qu'elle demande au classeur et à Astro."""
    def lancer(classeur, creer_client=None, simuler=None):
        with classeur.annulation("Synchronisation avec Astro"):
            reglages = vendor.Reglages(classeur)
            reglages.ecrire(vendor.SIMULATION, "oui" if simuler else "non")
            reglages.ecrire(vendor.BILAN, "⏳ 1/3 Appel d'Astro")
            client = creer_client("https://astro.invalid", "jeton-fictif")
            if "tete" in reads:
                client.tete()
            if "remontee" in reads:
                client.remontee("debut", "g", None)
            if "delta" in reads:
                client.delta(5, "g")
            reglages.ecrire(vendor.BILAN, "fini")
            return summary
    return lancer


@pytest.fixture
def workbook():
    book = FakeWorkbook()
    run.save_access(book, "jeton-fictif", "https://astro.invalid")
    return book


def read(book, cell):
    return vendor.Reglages(book).texte(cell)


def play(workbook, mode=run.WRITE, stop=None, progress=None, main=None, **options):
    return run.run(workbook, mode, code="ABC-DEF", call=main or MainThread(),
                   stop=stop or threading.Event(), progress=progress or (lambda _text: None),
                   create_client=options.pop("create_client", ScriptedAstro), **options)


# -- le thread principal --

def test_every_gesture_on_the_workbook_goes_through_the_main_thread(monkeypatch, workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro())
    main = MainThread()
    outcome = play(workbook, main=main)
    # Chaque geste compté par le moteur est passé par le thread principal, plus
    # l'entrée et la sortie du bloc d'annulation, et le ramassage final.
    assert main.calls == outcome.counters.gestures + 3
    assert outcome.counters.gestures >= 5


def test_python_frees_nothing_on_its_own_during_the_update_and_does_so_again_after(
        monkeypatch, workbook):
    """Un objet UNO libéré dans le worker attendrait le verrou de LibreOffice
    que le thread principal tient."""
    seen = []
    macro = a_macro()

    def watched(*args, **options):
        seen.append(run.gc.isenabled())
        return macro(*args, **options)

    monkeypatch.setattr(vendor, "lancer", watched)
    assert run.gc.isenabled()
    play(workbook)
    assert seen == [False] and run.gc.isenabled()


def test_a_sheet_the_macro_obtains_is_reached_through_the_main_thread_too():
    main = MainThread()
    book = FakeWorkbook()
    sheet = run.OnMainThread(book, main).creer_feuille("Astro")
    before = main.calls
    sheet.ecrire(1, 0, "x")
    assert main.calls == before + 1
    assert book.sheets["Astro"].cells[(1, 0)] == "x"


def test_a_gesture_the_main_thread_refuses_stops_the_update_with_its_name_only(monkeypatch,
                                                                              workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro())

    def held(_fn):
        raise TimeoutError("cellule : DUPONT Camille")

    outcome = play(workbook, main=held)
    assert outcome.done is False and outcome.motif == "TimeoutError"
    assert "DUPONT" not in outcome.message


# -- l'essai et l'écriture --

@pytest.mark.parametrize("mode,flag", [(run.SIMULATION, "oui"), (run.WRITE, "non")])
def test_the_mode_asked_in_the_panel_is_the_one_the_macro_reads(monkeypatch, workbook, mode, flag):
    monkeypatch.setattr(vendor, "lancer", a_macro())
    play(workbook, mode=mode)
    assert read(workbook, vendor.SIMULATION) == flag


def test_a_mode_already_set_is_not_written_again(workbook):
    written = []
    sheet = workbook.sheets["Astro"]
    ecrire = sheet.ecrire
    sheet.ecrire = lambda r, c, v: (written.append((r, c)), ecrire(r, c, v))
    vendor.Reglages(workbook).ecrire(vendor.COPIE, "non")
    written.clear()
    play(workbook, mode=run.WRITE, create_client=lambda *_: ScriptedAstro(
        error=vendor.ErreurAstro("INJOIGNABLE")))
    assert written and vendor.SIMULATION[1:] not in written


# -- le résultat --

def test_the_outcome_counts_what_the_macro_did_and_what_it_cost(monkeypatch, workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro())
    ticks = iter(range(0, 1000, 10))
    outcome = play(workbook, clock=lambda: next(ticks))
    assert outcome.done is True and outcome.motif == ""
    assert outcome.counts == {"nouvelles": 4, "modifiees": 2, "a_arbitrer": 1, "retirees": 0,
                              "absentes": 0, "en_double": 3}
    assert (outcome.counters.reads, outcome.counters.lines) == (3, 4)
    assert outcome.counters.network_ms == 30000
    assert outcome.duration_ms > 0


def test_what_the_macro_noticed_in_the_table_reaches_the_panel(monkeypatch, workbook):
    remark = "la colonne « Avocat » n'est plus dans le tableau"
    monkeypatch.setattr(vendor, "lancer", a_macro(summary={**SUMMARY, "remarques": [remark]}))
    assert play(workbook).remarks == (remark,)


def test_a_macro_that_did_not_start_says_why_from_the_astro_tab(monkeypatch, workbook):
    def lancer(classeur, creer_client=None, simuler=None):
        vendor.Reglages(classeur).ecrire(vendor.BILAN, "Jeton absent")
        return None

    monkeypatch.setattr(vendor, "lancer", lancer)
    outcome = play(workbook)
    assert (outcome.done, outcome.motif) == (False, run.NOT_STARTED)
    assert outcome.message == "Jeton absent"


def test_a_stop_reported_by_the_macro_keeps_its_reason(monkeypatch, workbook):
    stopped = {"etat": "arretee", "motif": "CORRESPONDANCE", "message": "à vérifier"}
    monkeypatch.setattr(vendor, "lancer", a_macro(summary=stopped))
    outcome = play(workbook)
    assert (outcome.done, outcome.motif, outcome.counts) == (False, "CORRESPONDANCE", {})


def test_astro_still_computing_is_remembered(monkeypatch, workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro(reads=("tete",)))
    outcome = play(workbook, create_client=lambda a, t: ScriptedAstro(
        head={"generation": "g", "tete": 5, "en_attente": 12}))
    assert outcome.counters.waiting == 12


# -- l'avancement et l'arrêt --

def test_the_agent_sees_what_the_macro_says_while_it_runs(monkeypatch, workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro())
    said = []
    play(workbook, progress=said.append)
    assert said[0] == "⏳ 1/3 Appel d'Astro"
    assert said[-1] == "Lecture d'Astro : 4 lignes reçues…"
    assert "fini" not in said


def test_a_stop_asked_by_the_agent_ends_the_update_before_the_next_read(monkeypatch, workbook):
    stop = threading.Event()
    stop.set()
    reads = []

    class Counting(ScriptedAstro):
        def tete(self):
            reads.append("tete")
            return super().tete()

    def lancer(classeur, creer_client=None, simuler=None):
        try:
            creer_client("https://astro.invalid", "j").tete()
        except vendor.Arret as arret:
            return {"etat": "arretee", "motif": arret.motif, "message": arret.a_dire}
        return SUMMARY

    monkeypatch.setattr(vendor, "lancer", lancer)
    outcome = play(workbook, stop=stop, create_client=Counting)
    assert reads == []
    assert (outcome.done, outcome.motif) == (False, run.STOPPED)
    assert outcome.message == run.STOPPED_MESSAGE


# -- ce qui sort du poste --

def test_telemetry_carries_numbers_and_reasons_never_the_message(monkeypatch, workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro())
    attributes = play(workbook).telemetry()
    assert attributes["astro.code"] == "ABC-DEF"
    assert attributes["astro.mode"] == run.WRITE
    assert attributes["astro.status"] == "done"
    assert attributes["astro.nouvelles"] == 4 and attributes["astro.en_double"] == 3
    texts = [v for v in attributes.values() if isinstance(v, str)]
    assert sorted(texts) == ["ABC-DEF", "done", run.WRITE]


def test_telemetry_of_a_stop_names_its_reason(monkeypatch, workbook):
    stopped = {"etat": "arretee", "motif": "INJOIGNABLE", "message": "Astro injoignable"}
    monkeypatch.setattr(vendor, "lancer", a_macro(summary=stopped))
    assert play(workbook).telemetry()["astro.status"] == "INJOIGNABLE"


def test_the_diagnostic_says_what_support_needs_and_nothing_of_the_workbook(monkeypatch,
                                                                         workbook):
    monkeypatch.setattr(vendor, "lancer", a_macro())
    outcome = play(workbook)
    text = run.diagnostic(outcome, run.workbook_state(workbook),
                          {"plugin": "0.4.200", "office": "25.8"})
    assert "Code d'assistance : ABC-DEF" in text
    assert "MIrAI 0.4.200 · LibreOffice 25.8 · macro " + run.vendor_revision() in text
    assert "jeton oui · adresse oui" in text
    assert "nouvelles 4" in text and "3 lectures" in text
    for secret in ("jeton-fictif", "astro.invalid", "Nom du requérant"):
        assert secret not in text


def test_the_diagnostic_exists_before_any_update(workbook):
    text = run.diagnostic(None, run.workbook_state(FakeWorkbook()), {})
    assert "aucune mise à jour lancée" in text
    assert "onglet Astro non" in text


def test_the_assist_code_is_short_and_has_no_look_alike_character():
    codes = {run.assist_code() for _ in range(200)}
    assert len(codes) > 190
    assert all(re.fullmatch(r"[A-HJKMNP-TV-Z2-9]{3}-[A-HJKMNP-TV-Z2-9]{3}", c) for c in codes)


def test_the_vendored_macro_names_the_commit_it_comes_from():
    assert re.fullmatch(r"[0-9a-f]{7}", run.vendor_revision())


# -- l'accès à Astro --

def test_the_state_of_a_workbook_never_opened_with_astro():
    assert run.workbook_state(FakeWorkbook()) == {
        "read_only": False, "settings": False, "token": False, "address": False,
        "synced": False, "last": "", "result": ""}


def test_the_state_of_a_workbook_already_updated(workbook):
    settings = vendor.Reglages(workbook)
    settings.ecrire(vendor.QUAND, "27/12/2026 19:13")
    settings.ecrire(vendor.BILAN, "4 nouvelles")
    settings.ecrire(vendor.CURSEUR, 5)
    state = run.workbook_state(workbook)
    assert (state["token"], state["address"], state["synced"]) == (True, True, True)
    assert (state["last"], state["result"]) == ("27/12/2026 19:13", "4 nouvelles")


def test_saving_the_access_creates_the_astro_tab_and_fills_it():
    book = FakeWorkbook()
    run.save_access(book, "jeton-fictif", "https://astro.invalid")
    assert run.access(book) == ("https://astro.invalid", "jeton-fictif")


def test_the_agent_never_sees_the_technical_tab_once_the_access_is_saved(workbook):
    assert workbook.sheets["Astro · technique"].visible is False


def test_a_workbook_from_before_the_three_tabs_is_read_where_it_kept_things():
    """L'onglet unique d'avant (cette macro, ou celle de Resana) : le volet doit
    savoir où en est le classeur avant que la macro ne le range."""
    book = FakeWorkbook()
    sheet = book.creer_feuille("Astro")
    sheet.ecrire(3, 0, "Jeton (masqué une fois saisi)")
    for row, value in ((3, "jeton-fictif"), (4, "https://astro.invalid"), (11, 5), (8, "fait")):
        sheet.ecrire(row, 1, value)
    assert run.access(book) == ("https://astro.invalid", "jeton-fictif")
    state = run.workbook_state(book)
    assert (state["synced"], state["result"]) == (True, "fait")


def test_saving_a_new_token_keeps_the_address_in_place(workbook):
    run.save_access(workbook, "autre-jeton", "")
    assert run.access(workbook) == ("https://astro.invalid", "autre-jeton")


def test_checking_the_access_reads_the_head_of_astro_once():
    assert run.check_access("https://astro.invalid", "j", create_client=ScriptedAstro)[:2] == (
        "ok", 0)


def test_checking_the_access_names_the_refusal():
    def refused(_address, _token):
        return ScriptedAstro(error=vendor.ErreurAstro("JETON_REFUSE"))

    assert run.check_access("https://astro.invalid", "j", create_client=refused) == (
        "JETON_REFUSE", None, None)


def test_the_head_of_astro_names_the_organisation_read_and_dates_its_last_sync():
    source = run.source_of({"organisation": {"code": "93", "nom": "Préfecture fictive"},
                            "derniere_synchro": "2026-12-17T08:00:00+00:00"})
    assert source["name"] == "Préfecture fictive" and source["known"]
    assert source["last"].astimezone(UTC) == datetime(2026, 12, 17, 8, tzinfo=UTC)


def test_an_organisation_without_a_name_is_called_by_its_code():
    assert run.source_of({"organisation": {"code": "93", "nom": None}})["name"] == "Organisation 93"


def test_no_sync_finished_yet_is_told_apart_from_an_astro_that_does_not_say():
    nothing = {"name": "", "until": None, "last": None}
    assert run.source_of({"derniere_synchro": None}) == {**nothing, "known": True}
    assert run.source_of({"a_jour_jusqu_au": None}) == {**nothing, "known": True}
    assert run.source_of({}) == {**nothing, "known": False}


def test_the_head_of_astro_says_until_when_it_is_up_to_date():
    """Ce n'est pas la fin de la dernière synchro : celle d'une période passée
    finit aujourd'hui sans mettre Astro à jour d'aujourd'hui."""
    source = run.source_of({"a_jour_jusqu_au": "2026-12-15T23:00:00+00:00",
                            "derniere_synchro": "2026-12-17T08:00:00+00:00"})
    assert source["until"].astimezone(UTC) == datetime(2026, 12, 15, 23, tzinfo=UTC)
    assert source["last"].astimezone(UTC) == datetime(2026, 12, 17, 8, tzinfo=UTC)

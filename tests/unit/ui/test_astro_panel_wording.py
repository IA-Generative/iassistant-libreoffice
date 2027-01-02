"""Volet « Astro » : ce que l'agent lit après un essai, une mise à jour, un arrêt."""

from datetime import datetime, timedelta

from tests.stubs.uno_stubs import install

install()

from src.mirai.core import astro_run as run  # noqa: E402
from src.mirai.ui import astro as panel  # noqa: E402

COUNTS = {"nouvelles": 4, "modifiees": 1, "a_arbitrer": 1, "retirees": 0, "absentes": 0,
          "en_double": 0}


def outcome(mode=run.WRITE, done=True, motif="", message="", counts=COUNTS, waiting=None):
    result = run.Outcome(code="ABC-DEF", mode=mode, done=done, motif=motif, message=message,
                         counts=dict(counts))
    result.counters.waiting = waiting
    return result


def test_an_update_is_told_in_plain_counts_with_the_meaning_of_the_colours():
    text, tone = panel.explain(outcome())
    assert tone == "success"
    assert text.startswith("Tableau mis à jour : 4 lignes nouvelles, 1 modifiée, 1 à arbitrer, "
                           "0 retirée d'Astro.")
    assert "Jaune" in text and "Orange" in text


def test_a_trial_says_nothing_was_written_and_what_to_do_next():
    text, tone = panel.explain(outcome(mode=run.SIMULATION))
    assert tone == "success"
    assert "rien n'a été écrit" in text
    assert "passez à l'étape 3" in text


def test_duplicates_left_untouched_are_pointed_out():
    text, _tone = panel.explain(outcome(counts={**COUNTS, "en_double": 2}))
    assert "2 dossiers en double n'ont pas été touchés" in text


def test_astro_still_computing_asks_for_a_later_update():
    text, _tone = panel.explain(outcome(waiting=12))
    assert "refaites une mise à jour plus tard" in text


def test_a_refused_token_tells_whom_to_ask_and_where_to_click():
    text, tone = panel.explain(outcome(done=False, motif="JETON_REFUSE", message="Jeton refusé"))
    assert tone == "error"
    assert "référent Astro" in text and "Enregistrer mon accès" in text


def test_columns_to_match_are_a_step_to_take_not_a_failure():
    text, tone = panel.explain(outcome(done=False, motif="CORRESPONDANCE", message="…"))
    assert tone == "warning"
    assert "Colonnes reliées" in text and "Rien n'a été écrit" in text


def test_a_stop_the_macro_explains_itself_keeps_its_own_words():
    text, tone = panel.explain(outcome(done=False, motif="PROTEGE", message="L'onglet est protégé."))
    assert (text, tone) == ("L'onglet est protégé.", "error")


def test_an_unexplained_stop_sends_the_agent_to_the_assist_code():
    text, _tone = panel.explain(outcome(done=False, motif="KeyError"))
    assert "code d'assistance" in text


def test_astro_answering_and_idle_lets_the_agent_go_on():
    assert panel.explain_check("ok", 0) == (
        "✓ Astro répond et a fini ses calculs. Vous pouvez continuer.", "success")


def test_astro_still_computing_asks_to_wait_before_updating():
    text, tone = panel.explain_check("ok", 1)
    assert tone == "warning" and "calcule encore 1 ligne." in text


def test_astro_unreachable_says_what_to_check():
    text, tone = panel.explain_check("INJOIGNABLE", None)
    assert tone == "error" and "réseau du ministère" in text


NOW = datetime(2026, 12, 27, 10, 0).astimezone()


def _source(hours_ago, name="Préfecture fictive"):
    return {"name": name, "known": True, "last": NOW - timedelta(hours=hours_ago)}


def test_a_recent_sync_is_dated_under_the_name_of_the_organisation_read():
    text, tone = panel.explain_check("ok", 0, _source(2), NOW)
    assert tone == "success"
    assert "Préfecture fictive : dernière synchro avec Télérecours le 27/12/2026 à 08 h 00." in text


def test_an_old_sync_sends_the_agent_to_astro_before_updating():
    text, tone = panel.explain_check("ok", 0, _source(72), NOW)
    assert tone == "warning" and "C'est ancien." in text and "Ouvrir Astro" in text


def test_an_astro_that_never_finished_a_sync_is_a_warning():
    text, tone = panel.explain_check("ok", 0, {"name": "", "known": True, "last": None}, NOW)
    assert tone == "warning" and "aucune synchro" in text


def _up_to(days_ago, last_hours_ago=1):
    return {"name": "Préfecture fictive", "known": True,
            "until": NOW - timedelta(days=days_ago),
            "last": NOW - timedelta(hours=last_hours_ago)}


def test_the_agent_reads_until_when_astro_is_up_to_date_rather_than_its_last_sync():
    """Une synchro finie ce matin sur une période passée ne dit pas qu'Astro
    est à jour de ce matin."""
    text, tone = panel.explain_check("ok", 0, _up_to(3), NOW)
    assert tone == "success"
    assert "Préfecture fictive : à jour de Télérecours jusqu'au 24/12/2026 à 10 h 00." in text
    assert "dernière synchro" not in text


def test_an_astro_far_behind_sends_the_agent_to_astro_even_after_a_sync_today():
    text, tone = panel.explain_check("ok", 0, _up_to(9), NOW)
    assert tone == "warning" and "C'est ancien." in text and "Ouvrir Astro" in text


def test_an_astro_that_does_not_date_its_sync_still_lets_the_agent_go_on():
    assert panel.explain_check("ok", 0, {"name": "", "known": False, "last": None}, NOW) == (
        "✓ Astro répond et a fini ses calculs. Vous pouvez continuer.", "success")


def test_the_agent_reads_in_the_panel_what_the_update_noticed_in_the_table():
    """Un dossier resté sur deux lignes est dit dans le compte rendu, même
    quand Astro n'apportait rien pour lui cette fois."""
    result = run.Outcome(code="ABC-DEF", mode=run.WRITE, done=True,
                         counts={"nouvelles": 0, "en_double": 0},
                         remarks=("1 dossier en double (2 lignes non tenues)",))
    text, tone = panel.explain(result)
    assert tone == "success"
    assert "1 dossier en double (2 lignes non tenues)." in text


def test_a_duplicate_is_told_once():
    result = run.Outcome(code="ABC-DEF", mode=run.WRITE, done=True,
                         counts={"en_double": 1},
                         remarks=("1 dossier en double (2 lignes non tenues)",))
    assert panel.explain(result)[0].count("en double") == 1


def test_a_long_report_drops_the_legend_of_colours_rather_than_being_cut():
    result = run.Outcome(code="ABC-DEF", mode=run.WRITE, done=True, counts=dict(COUNTS),
                         remarks=("1 dossier en double (2 lignes non tenues, dites dans "
                                  "« Astro · changement »)",
                                  "2 colonnes d'Astro sans colonne dans ce tableau",
                                  "3 mémoires de ligne remises en ordre"))
    text, _tone = panel.explain(result)
    assert "en double" in text and "sans colonne" in text and "Jaune" not in text
    assert len(text) <= panel.RESULT_LINES * panel.LINE_CHARS

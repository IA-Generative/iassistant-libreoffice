"""Volet « Astro » : ce que l'agent lit après un essai, une mise à jour, un arrêt."""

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
    assert "ligne 16" in text and "Rien n'a été écrit" in text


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

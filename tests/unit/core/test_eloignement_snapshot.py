"""Actualiser un acte généré : l'ancienne valeur est retrouvée dans le texte, jamais
dans un mot plus long, et une valeur retouchée à la main n'est pas remplacée."""

import re

import pytest

from src.mirai.core.eloignement import fill, snapshot
from tests.stubs.fake_eloignement import FakeLinkedDoc, FakeWriterDoc


def _python(pattern):
    """La même expression pour `re` : \\p{L}\\p{N}_ y devient \\w."""
    return pattern.replace(r"\p{L}\p{N}_", r"\w")


@pytest.mark.parametrize("text,found", [
    ("Prénom : Karim", ["Karim"]),
    ("Karim, né le", ["Karim"]),
    ("Karimou", []),
    ("Abdel-Karim", []),
    ("l'Karim", []),
    ("Karim_2", []),
    ("Karim Karim", ["Karim", "Karim"]),
])
def test_a_value_counts_only_where_nothing_is_stuck_to_it(text, found):
    assert re.findall(_python(snapshot.bounded_pattern("Karim")), text) == found


def test_regex_characters_of_a_value_are_taken_literally():
    pattern = _python(snapshot.bounded_pattern("01/01/1990 (Ville-Fictive)"))
    assert re.search(pattern, "Né le 01/01/1990 (Ville-Fictive).")
    assert not re.search(pattern, "Né le 01x01x1990 (Ville-Fictive).")


def test_the_snapshot_keeps_the_inserted_text_and_remembers_empty_balises():
    assert snapshot.as_snapshot({"etranger.prenom": "Karim", "etranger.alias": None,
                                 "etranger.accord_sexe": "", "mauvais nom": "x",
                                 "etranger.date_naissance": "01/01/1990"}) == {
        "etranger.prenom": "Karim", "etranger.alias": "", "etranger.accord_sexe": "",
        "etranger.date_naissance": "01/01/1990"}


def test_only_changed_values_are_proposed_and_a_vanished_one_is_flagged():
    snap = {"etranger.prenom": "Karim", "etranger.nom": "EXEMPLE-FICTIF",
            "etranger.lieu_naissance": "Ville-Fictive"}
    values = {"etranger.prenom": "Karima", "etranger.nom": "EXEMPLE-FICTIF",
              "etranger.lieu_naissance": "Autre-Ville"}
    plan = snapshot.text_plan(snap, values, {"etranger.prenom": 1, "etranger.lieu_naissance": 0})
    by_balise = {c.balise: c for c in plan}
    assert set(by_balise) == {"etranger.prenom", "etranger.lieu_naissance"}
    assert (by_balise["etranger.prenom"].current, by_balise["etranger.prenom"].new) == (
        "Karim", "Karima")
    assert by_balise["etranger.prenom"].modified_by_hand is False
    assert by_balise["etranger.lieu_naissance"].modified_by_hand is True   # retouchée à la main
    assert all(c.bookmark == "" for c in plan)


def test_the_snapshot_lives_in_the_document_properties():
    doc = FakeLinkedDoc()
    assert snapshot.read_snapshot(doc) == {}
    snapshot.write_snapshot(doc, {"etranger.prenom": "Karim"})
    snapshot.write_snapshot(doc, {"etranger.prenom": "Karima"})
    assert snapshot.read_snapshot(doc) == {"etranger.prenom": "Karima"}


def test_an_empty_value_survives_the_round_trip_in_the_document():
    doc = FakeLinkedDoc()
    snapshot.write_snapshot(doc, {"etranger.prenom": "Karim", "etranger.accord_sexe": ""})
    assert snapshot.read_snapshot(doc) == {"etranger.prenom": "Karim", "etranger.accord_sexe": ""}


def test_a_value_that_appears_is_proposed_where_its_balise_is_still_in_the_text():
    snap = {"etranger.civilite": "", "etranger.accord_sexe": "", "etranger.alias": ""}
    doc = FakeWriterDoc(text="<etranger.civilite> EXEMPLE-FICTIF, né le 01/01/1990.")
    found = snapshot.count_occurrences(doc, snap)
    assert found == {"etranger.civilite": 1, "etranger.accord_sexe": 0, "etranger.alias": 0}
    plan = snapshot.text_plan(snap, {"etranger.civilite": "Madame", "etranger.accord_sexe": "e",
                                     "etranger.alias": None}, found)
    by_balise = {c.balise: c for c in plan}
    assert set(by_balise) == {"etranger.civilite", "etranger.accord_sexe"}   # alias : toujours vide
    assert (by_balise["etranger.civilite"].new, by_balise["etranger.civilite"].modified_by_hand) == (
        "Madame", False)
    # L'accord n'a laissé aucune trace dans le texte : signalé, jamais écrit.
    assert (by_balise["etranger.accord_sexe"].new,
            by_balise["etranger.accord_sexe"].modified_by_hand) == ("e", True)

    snapshot.write_snapshot(doc, snap)
    written = snapshot.apply_text_changes(doc, [c for c in plan if not c.modified_by_hand])
    assert written == 1
    assert doc.text == "Madame EXEMPLE-FICTIF, né le 01/01/1990."
    assert snapshot.read_snapshot(doc)["etranger.civilite"] == "Madame"
    assert snapshot.read_snapshot(doc)["etranger.accord_sexe"] == ""


def test_a_value_that_disappears_is_removed_and_can_come_back_as_a_report_only():
    doc = FakeWriterDoc(text="Alias : Karimou. Prénom : Karim, Karim.")
    snap = {"etranger.prenom": "Karim"}
    snapshot.write_snapshot(doc, snap)
    plan = snapshot.text_plan(snap, {"etranger.prenom": None},
                              snapshot.count_occurrences(doc, snap))
    assert [(c.current, c.new, c.modified_by_hand) for c in plan] == [("Karim", "", False)]
    assert snapshot.apply_text_changes(doc, plan) == 2
    assert doc.text == "Alias : Karimou. Prénom : , ."
    snap = snapshot.read_snapshot(doc)
    assert snap == {"etranger.prenom": ""}

    again = snapshot.text_plan(snap, {"etranger.prenom": "Karim"},
                               snapshot.count_occurrences(doc, snap))
    assert again == [fill.Change("etranger.prenom", "", "", "Karim", True)]
    assert snapshot.apply_text_changes(doc, again) == 0      # rien à écrire : pas d'emplacement
    assert doc.text == "Alias : Karimou. Prénom : , ."


@pytest.mark.parametrize("old,new", [("e", ""), ("M", "Mme"), ("Monsieur", "M")])
def test_a_very_short_value_is_never_searched_in_ordinary_text(old, new):
    text = "M. le préfet, Monsieur EXEMPLE-FICTIF né(e) le 01/01/1990, e"
    doc = FakeWriterDoc(text=text)
    snap = {"etranger.x": old}
    snapshot.write_snapshot(doc, snap)
    found = snapshot.count_occurrences(doc, snap)
    assert found["etranger.x"] == (0 if len(old) < 3 else 1)
    plan = snapshot.text_plan(snap, {"etranger.x": new}, {"etranger.x": 2})   # même « retrouvée »
    assert plan == [fill.Change("etranger.x", "", old, new, True)]
    assert snapshot.apply_text_changes(doc, plan) == 0       # même si on le lui demande
    assert doc.text == text
    assert snapshot.read_snapshot(doc) == snap


def test_a_short_value_is_written_where_its_balise_is_still_in_the_text():
    doc = FakeWriterDoc(text="né<etranger.accord_sexe> le 01/01/1990, né(e), e")
    snap = {"etranger.accord_sexe": ""}
    snapshot.write_snapshot(doc, snap)
    plan = snapshot.text_plan(snap, {"etranger.accord_sexe": "e"},
                              snapshot.count_occurrences(doc, snap))
    assert plan == [fill.Change("etranger.accord_sexe", "", "", "e", False)]
    assert snapshot.apply_text_changes(doc, plan) == 1
    assert doc.text == "née le 01/01/1990, né(e), e"


def test_a_short_value_without_its_balise_in_the_text_is_only_reported():
    doc = FakeWriterDoc(text="né le 01/01/1990")
    snap = {"etranger.accord_sexe": ""}
    plan = snapshot.text_plan(snap, {"etranger.accord_sexe": "e"},
                              snapshot.count_occurrences(doc, snap))
    assert plan == [fill.Change("etranger.accord_sexe", "", "", "e", True)]

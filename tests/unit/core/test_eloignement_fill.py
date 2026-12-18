"""Balises : valeurs insérées comme données, actualisation sans écraser la main de l'agent."""

import re
from unittest.mock import MagicMock

import pytest

from src.mirai.core.eloignement import fill
from tests.stubs.fake_eloignement import FakeWriterDoc


@pytest.mark.parametrize("raw,name", [
    ("<etranger.nom>", "etranger.nom"),
    ("etranger.date_naissance", "etranger.date_naissance"),
    ("<x>", "x"),
    ("<a b>", ""),
    ("<a.b>; DROP", ""),
    ("", ""),
])
def test_balise_name(raw, name):
    assert fill.balise_name(raw) == name


def test_values_become_plain_text():
    assert fill.as_text(None) == ""
    assert fill.as_text(True) == "oui"
    assert fill.as_text(["A", None, "B"]) == "A, B"
    assert fill.as_text("ligne 1\r\nligne 2") == "ligne 1\nligne 2"


def test_mark_name_round_trip():
    name = fill.mark_name("etranger.nom", "KOFFI", 3)
    assert fill.parse_mark(name) == ("etranger.nom", fill.digest("KOFFI"))
    assert fill.parse_mark("balise:etranger.nom") == ("etranger.nom", "")
    assert fill.parse_mark("Signet1") is None


def test_refresh_plan_proposes_only_differences_and_flags_hand_edits():
    marks = [
        fill.Mark(fill.mark_name("a.nom", "KOFFI", 1), "a.nom", fill.digest("KOFFI"), "KOFFI"),
        fill.Mark(fill.mark_name("a.ville", "Lyon", 2), "a.ville", fill.digest("Lyon"), "Lyon 3e"),
        fill.Mark(fill.mark_name("a.date", "01/01/1990", 3), "a.date", fill.digest("01/01/1990"),
                  "01/01/1990"),
        fill.Mark("balise:a.mesure", "a.mesure", "", "OQTF"),
    ]
    plan = fill.refresh_plan(marks, {"a.nom": "KOFFI", "a.ville": "Marseille",
                                     "a.date": "02/01/1990", "a.mesure": "IRTF"})
    by_balise = {c.balise: c for c in plan}
    assert set(by_balise) == {"a.ville", "a.date", "a.mesure"}
    assert by_balise["a.ville"].modified_by_hand is True       # « Lyon 3e » tapé à la main
    assert by_balise["a.date"].modified_by_hand is False
    assert by_balise["a.mesure"].modified_by_hand is True      # inconnu : prudence


def test_a_balise_absent_from_the_dossier_is_left_alone():
    marks = [fill.Mark("m", "a.nom", fill.digest("X"), "X")]
    assert fill.refresh_plan(marks, {}) == []


class _Field:
    def __init__(self, placeholder, text):
        self.PlaceHolder = placeholder
        self._text = text
        self.anchor = MagicMock()
        self.anchor.getText.return_value = text

    def supportsService(self, name):
        return name == "com.sun.star.text.TextField.JumpEdit"

    def getAnchor(self):
        return self.anchor


def _doc_with_fields(*placeholders):
    text = MagicMock()
    cursors = []

    def make_cursor(_range):
        cursor = MagicMock()
        cursors.append(cursor)
        return cursor

    text.createTextCursorByRange.side_effect = make_cursor
    fields = [_Field(p, text) for p in placeholders]
    enum = MagicMock()
    enum.hasMoreElements.side_effect = [True] * len(fields) + [False]
    enum.nextElement.side_effect = fields
    doc = MagicMock()
    doc.getText.return_value.compareRegionStarts.return_value = 0   # ordre déjà bon
    doc.getTextFields.return_value.createEnumeration.return_value = enum
    doc.findAll.return_value.getCount.return_value = 0
    doc.getBookmarks.return_value.getElementNames.return_value = ()
    created = []

    def create(service):
        created.append(service)
        return MagicMock()

    doc.createInstance.side_effect = create
    return doc, text, cursors, created


def test_fill_inserts_values_as_text_and_creates_only_bookmarks():
    doc, text, cursors, created = _doc_with_fields("<etranger.nom>", "<etranger.url>",
                                                   "<etranger.alias>")
    hostile = '=WEBSERVICE("https://x") vnd.sun.star.script:Standard.M.x?language=Basic'
    filled, empty = fill.fill(doc, {"etranger.nom": "KOFFI", "etranger.url": hostile,
                                    "etranger.alias": None})
    assert filled == ["etranger.nom", "etranger.url"]
    assert empty == ["etranger.alias"]
    assert [c.setString.call_args.args[0] for c in cursors] == ["KOFFI", hostile]
    assert created == ["com.sun.star.text.Bookmark", "com.sun.star.text.Bookmark"]
    assert text.removeTextContent.call_count == 2           # les deux champs remplis
    doc.getUndoManager.return_value.enterUndoContext.assert_called_once_with(fill.UNDO_LABEL)
    doc.getUndoManager.return_value.leaveUndoContext.assert_called_once()


# -- « À compléter » : ce que le document montre encore ---------------------------

@pytest.mark.parametrize("text,found", [
    ("Nom : <etranger.nom>", ["<etranger.nom>"]),
    ("Délai : <delai_depart_volontaire>.", ["<delai_depart_volontaire>"]),
    ("Entrée le <DATE_ENTREE_EN_FRANCE>", ["<DATE_ENTREE_EN_FRANCE>"]),
    ("si a < b > c alors", []),
    ("<a b>, <12>, <x-y>, <délai>, <>, <.a>", []),
    ("revenus <1 000 euros> par mois", []),
])
def test_the_text_pattern_takes_identifiers_between_angle_brackets_only(text, found):
    assert [m.group(0) for m in re.finditer(fill.LITERAL_PATTERN, text)] == found


def test_balises_without_a_dot_or_in_capitals_are_seen_as_text_and_as_fields():
    doc = FakeWriterDoc(
        text="<etranger.nom> <delai_depart_volontaire> <DATE_ENTREE_EN_FRANCE> a < b > c <a.>",
        fields=["<tribunal_administratif>", "<DELEGATION.SIGNATURE>", "saisir un texte libre"])
    found = fill.find_placeholders(doc)
    assert [(p.name, p.kind) for p in found] == [
        ("tribunal_administratif", "champ"), ("DELEGATION.SIGNATURE", "champ"),
        ("etranger.nom", "texte"), ("delai_depart_volontaire", "texte"),
        ("DATE_ENTREE_EN_FRANCE", "texte")]


def test_a_balise_reported_by_eloignement_stays_listed_while_it_is_in_the_document():
    reported = ["delai_depart_volontaire", "DATE_ENTREE_EN_FRANCE", "délai-recours",
                "etranger.alias"]
    doc = FakeWriterDoc(text="Délai <delai_depart_volontaire>, entrée <DATE_ENTREE_EN_FRANCE>, "
                             "recours <délai-recours>, nom <etranger.nom>.")
    # « etranger.alias » n'est pas dans le document ; « etranger.nom » n'a été vu que sur place.
    assert fill.remaining(doc, reported) == [
        "delai_depart_volontaire", "DATE_ENTREE_EN_FRANCE", "etranger.nom", "délai-recours"]

    doc.text = doc.text.replace("<delai_depart_volontaire>", "30 jours")   # rempli par l'agent
    doc.text = doc.text.replace("<délai-recours>", "48 heures")
    assert fill.remaining(doc, reported) == ["DATE_ENTREE_EN_FRANCE", "etranger.nom"]

    doc.text = doc.text.replace("30 jours", "<delai_depart_volontaire>")   # Ctrl+Z
    assert "delai_depart_volontaire" in fill.remaining(doc, reported)


def test_nothing_reported_and_nothing_in_the_document_means_nothing_to_complete():
    assert fill.remaining(FakeWriterDoc(text="Acte complet."), ["etranger.alias"]) == []
    assert fill.remaining(FakeWriterDoc(text="Acte complet.")) == []


def test_go_to_selects_a_balise_without_a_dot():
    doc = FakeWriterDoc(text="Délai <delai_depart_volontaire>, recours <délai-recours>.")
    assert fill.go_to(doc, "delai_depart_volontaire") is True
    assert fill.go_to(doc, "délai-recours") is True          # signalée, hors du motif
    assert [r.getString() for r in doc.selected] == ["<delai_depart_volontaire>",
                                                     "<délai-recours>"]
    assert fill.go_to(doc, "etranger.alias") is False

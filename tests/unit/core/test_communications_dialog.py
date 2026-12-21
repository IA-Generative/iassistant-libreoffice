"""Dialogue « Informations MIrAI » : ce que le Device Management a à dire, une
communication par page, et ce que l'utilisateur en a lu."""

import pytest

from tests.stubs.uno_stubs import install

install()

from src.mirai.ui import communications as dialog_module  # noqa: E402
from src.mirai.ui import dsfr  # noqa: E402
from tests.stubs.fake_palette_dialog import FakeDialog  # noqa: E402
from tests.stubs.fake_shell import FakeShell  # noqa: E402


class _Reader(FakeDialog):
    """Dialogue modal tenu par un lecteur : il clique sur `clicks`, dans
    l'ordre, puis ferme par la croix s'il n'a pas cliqué sur « Fermer »."""

    def __init__(self, *clicks):
        super().__init__()
        self.clicks = clicks
        self.seen = []
        self.closed = False
        self.disposed = False

    def page(self):
        return (self.getControl("title").model.Label, self.getControl("body").shown_text,
                self.getControl("counter").model.Label)

    def execute(self):
        self.seen.append(self.page())
        for name in self.clicks:
            control = self.getControl(name)
            if getattr(control.model, "Enabled", True) and control.visible:
                for listener in control.listeners:
                    listener.actionPerformed(None)
            if self.closed:
                break
            self.seen.append(self.page())
        return 0

    def endExecute(self):
        self.closed = True

    def dispose(self):
        self.disposed = True


def _item(identifier, body="Texte."):
    return {"id": identifier, "title": f"Titre {identifier}", "body": body}


def _shown_to(monkeypatch, reader, *items):
    """Le dialogue, ouvert sur `items` devant `reader` ; rend ce que le
    dialogue déclare lu une fois fermé."""
    def make_dialog(_uno_ctx, title, _width, _height):
        reader.setTitle(title)
        return reader, reader.model

    monkeypatch.setattr(dsfr, "make_dialog", make_dialog)
    monkeypatch.setattr(dsfr, "probe_font", lambda _toolkit: "Arial")
    return dialog_module.show(FakeShell(), list(items))


def test_each_communication_has_its_page_in_the_order_given(monkeypatch):
    reader = _Reader("next", "next")

    _shown_to(monkeypatch, reader, _item(4, "Premier."), _item(2, "Deuxième."),
              _item(9, "Troisième."))

    assert reader.seen == [("Titre 4", "Premier.", "1 / 3"), ("Titre 2", "Deuxième.", "2 / 3"),
                           ("Titre 9", "Troisième.", "3 / 3")]


@pytest.mark.parametrize("body, shown", [
    ("## Maintenance\n\nLe service est **coupé** `samedi`.\n- matin\n- soir",
     "Maintenance\n\nLe service est coupé samedi.\n• matin\n• soir"),
    ("Au programme :\n\n* ***un***\n+ __deux__\n- _trois_",
     "Au programme :\n\n• un\n• deux\n• trois"),
    ("> Coupure samedi\n> de 8 h à 12 h\n\n~~lundi~~ mardi",
     "Coupure samedi\nde 8 h à 12 h\n\nlundi mardi"),
    ("Avant\n\n---\n\nAprès", "Avant\n\nAprès"),
    ("Relancez :\n\n```bash\nsoffice --safe-mode\n```", "Relancez :\n\nsoffice --safe-mode")])
def test_the_body_is_shown_as_plain_text(monkeypatch, body, shown):
    """Titres, emphase, barré, citations, listes, filets et blocs de code
    perdent leur syntaxe Markdown, pas leur texte."""
    reader = _Reader()

    _shown_to(monkeypatch, reader, _item(1, body))

    assert reader.seen[0][1] == shown


@pytest.mark.parametrize("body", [
    "Les fichiers *.docx et *.xlsx restent pris en charge.",
    "2 * 3 * 4 = 24, et 5*3 puis 4*2",
    "Le réglage config_fetch_timeout_seconds et le fichier dm_snapshot.json",
    "Coût ~ 5 min, soit ~10 % du temps",
    "Tarif * : voir la note*.",
    "Renommez rapport_v1 en rapport_v2_.",
    "Le champ _id_utilisateur est requis."])
def test_a_text_that_only_looks_like_markdown_is_shown_as_written(monkeypatch, body):
    reader = _Reader()

    _shown_to(monkeypatch, reader, _item(1, body))

    assert reader.seen[0][1] == body


@pytest.mark.parametrize("body, shown", [
    ("Tapez `*.docx` ou `**gras**`.", "Tapez *.docx ou **gras**."),
    ("```\n**brut** et # dièse\n- tiret\n```", "**brut** et # dièse\n- tiret")])
def test_code_is_shown_as_written(monkeypatch, body, shown):
    """Dans du code, une étoile ou un tiret ne sont pas de la mise en forme."""
    reader = _Reader()

    _shown_to(monkeypatch, reader, _item(1, body))

    assert reader.seen[0][1] == shown


@pytest.mark.parametrize("clicks, read", [
    ((), [1]),
    (("close",), [1]),
    (("next",), [1, 2]),
    (("next", "previous", "close"), [1, 2]),
    (("next", "next", "close"), [1, 2, 3]),
    (("next", "next"), [1, 2, 3])])
def test_the_pages_displayed_are_reported_read_however_the_dialog_is_closed(
        monkeypatch, clicks, read):
    """Par « Fermer » comme par la croix ; une page jamais atteinte n'est pas lue."""
    reader = _Reader(*clicks)

    assert _shown_to(monkeypatch, reader, _item(1), _item(2), _item(3)) == read
    assert reader.disposed


def test_previous_goes_back_one_page(monkeypatch):
    reader = _Reader("next", "previous")

    _shown_to(monkeypatch, reader, _item(4, "Premier."), _item(2, "Deuxième."),
              _item(9, "Troisième."))

    assert reader.seen == [("Titre 4", "Premier.", "1 / 3"), ("Titre 2", "Deuxième.", "2 / 3"),
                           ("Titre 4", "Premier.", "1 / 3")]


def test_close_ends_the_dialog_and_no_page_is_shown_after_it(monkeypatch):
    reader = _Reader("close", "next")

    assert _shown_to(monkeypatch, reader, _item(1), _item(2)) == [1]
    assert [title for title, _body, _counter in reader.seen] == ["Titre 1"]


def test_previous_and_next_stop_at_the_first_and_the_last_page(monkeypatch):
    reader = _Reader("previous", "next", "next", "next")

    _shown_to(monkeypatch, reader, _item(1), _item(2))

    assert [counter for _title, _body, counter in reader.seen] == [
        "1 / 2", "1 / 2", "2 / 2", "2 / 2", "2 / 2"]


def test_a_single_communication_keeps_its_buttons_and_has_no_page_to_turn(monkeypatch):
    reader = _Reader("next", "previous")

    _shown_to(monkeypatch, reader, _item(1))

    assert all(reader.getControl(name).visible for name in ("previous", "next", "close"))
    assert [reader.getControl(name).model.Enabled for name in ("previous", "next")] == [
        False, False]
    assert [counter for _title, _body, counter in reader.seen] == ["1 / 1"] * 3


class _Failing(_Reader):
    def execute(self):
        raise RuntimeError("boîte en panne")


def test_a_dialog_failing_while_open_is_disposed_and_its_error_reaches_the_caller(monkeypatch):
    reader = _Failing()

    with pytest.raises(RuntimeError, match="boîte en panne"):
        _shown_to(monkeypatch, reader, _item(1))

    assert reader.disposed


class _WithoutWindow(_Reader):
    def createPeer(self, *_args):
        raise RuntimeError("pas de fenêtre")


def test_a_dialog_that_cannot_be_displayed_is_disposed(monkeypatch):
    reader = _WithoutWindow()

    with pytest.raises(RuntimeError, match="pas de fenêtre"):
        _shown_to(monkeypatch, reader, _item(1))

    assert reader.disposed


def test_the_dialog_and_its_buttons_are_named_in_the_language_of_the_interface(monkeypatch):
    reader = _Reader()

    _shown_to(monkeypatch, reader, _item(1), _item(2))

    assert reader.title == "Informations MIrAI"
    assert [reader.getControl(name).model.Label for name in ("previous", "next", "close")] == [
        "Précédent", "Suivant", "Fermer"]

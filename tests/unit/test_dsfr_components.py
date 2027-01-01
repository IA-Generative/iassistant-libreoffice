"""Les composants du DSFR que l'extension dessine : les valeurs de @gouvfr/dsfr 1.15.4,
thème clair, et ce qu'en font une souris, un clavier et un lecteur d'écran."""

import pytest

from tests.stubs.uno_stubs import install

install()

from src.mirai.ui import dsfr_components as dsfr  # noqa: E402
from tests.stubs.fake_uno_window import NOT_THE_KEYBOARD, TAB, FakeOffice  # noqa: E402

BLUE, WHITE, RING = 0x000091, 0xF5F5FE, 0x0A76F6

SUCCESS_ICON = (
    "M12 22C6.477 22 2 17.523 2 12S6.477 2 12 2s10 4.477 10 10-4.477 10-10 10zm-.997-6l7."
    "07-7.071-1.414-1.414-5.656 5.657-2.829-2.829-1.414 1.414L11.003 16z")
WARNING_ICON = (
    "m12.866 3 9.526 16.5a1 1 0 0 1-.866 1.5H2.474a1 1 0 0 1-.866-1.5L11.134 3a1 1 0 0 1 "
    "1.732 0ZM11 16v2h2v-2h-2Zm0-7v5h2V9h-2Z")
ERROR_ICON = (
    "M17.5,2.5h-11L1,12l5.5,9.5h11L23,12L17.5,2.5z M16.2,14.8l-1.4,1.4L12,13.4l-2.8,2.8l-"
    "1.4-1.4l2.8-2.8L7.8,9.2l1.4-1.4l2.8,2.8l2.8-2.8l1.4,1.4L13.4,12L16.2,14.8z")
REFRESH_ICON = (
    "M5.46 4.43a10 10 0 0 1 14.73 13.3L17 12.01h3A8 8 0 0 0 6.46 6.23l-1-1.8zm13.08 15.14"
    "A10 10 0 0 1 3.8 6.27L7 11.99H4a8 8 0 0 0 13.54 5.77l1 1.8z")


def _page(**office):
    office = FakeOffice(**office)
    return dsfr.Page(office.ctx, office.toolkit, "Fenêtre", 520)


def _button(page, kind="primary", label="Se connecter", press=lambda: None, **options):
    button = page.button("bouton", press, **options)
    page.open(None)
    button.show(label, kind, 24, 100)
    return page.dialog.controls["bouton"]


def _rects(items, colour):
    return [(item.x, item.y, item.width, item.height)
            for item in items if item.what == "rect" and item.colour == colour]


def _text(items):
    [text] = [item for item in items if item.what == "text"]
    return text


@pytest.mark.parametrize("kind, background, text, border", [
    ("primary", 0x000091, 0xF5F5FE, None),
    ("secondary", None, 0x000091, 0x000091),
    ("tertiary", None, 0x000091, 0xDDDDDD),
])
def test_a_button_at_rest(kind, background, text, border):
    drawn = _button(_page(), kind).drawing.content()
    # Quatre pixels de chaque côté restent à l'anneau de focus ; « Se connecter » en
    # fait 96, entre deux marges de 16.
    if background is not None:
        assert _rects(drawn, background) == [(4, 4, 128, 40)]
    if border is not None:
        assert _rects(drawn, border) == [
            (4, 4, 128, 1), (4, 43, 128, 1), (4, 4, 1, 40), (131, 4, 1, 40)]
    label = _text(drawn)
    assert (label.text, label.x, label.size, label.colour) == ("Se connecter", 20, 16, text)


@pytest.mark.parametrize("kind, hovered, pressed", [
    ("primary", 0x1212FF, 0x2323FF),
    ("secondary", 0xF6F6F6, 0xEDEDED),
    ("tertiary", 0xF6F6F6, 0xEDEDED),
])
def test_a_button_answers_the_mouse(kind, hovered, pressed):
    drawing = _button(_page(), kind).drawing
    drawing.mouse("mouseEntered")
    assert _rects(drawing.content(), hovered) == [(4, 4, 128, 40)]
    drawing.mouse("mousePressed")
    assert _rects(drawing.content(), pressed) == [(4, 4, 128, 40)]
    drawing.mouse("mouseReleased")
    drawing.mouse("mouseExited")
    assert not _rects(drawing.content(), hovered) and not _rects(drawing.content(), pressed)


@pytest.mark.parametrize("kind, background, border", [
    ("primary", 0xE5E5E5, None), ("secondary", None, 0xE5E5E5), ("tertiary", None, 0xE5E5E5)])
def test_a_button_that_cannot_be_used(kind, background, border):
    page, pressed = _page(), []
    button = page.button("bouton", lambda: pressed.append(1))
    page.open(None)
    button.show("Recharger", kind, 0, 0)
    button.enable(False)
    drawn = page.dialog.drawn("bouton")
    assert _text(drawn).colour == 0x929292
    assert len(_rects(drawn, 0xE5E5E5)) == (1 if background else 4)
    assert page.dialog.tab_order() == []
    page.dialog.click("Recharger")
    page.dialog.press("Recharger")
    assert pressed == []


def test_a_button_taken_away_under_the_mouse_comes_back_at_rest():
    """Aucun événement ne dit que la souris quitte un bouton qui disparaît."""
    page = _page()
    button = page.button("bouton", lambda: None)
    page.open(None)
    button.show("Se connecter", "primary", 0, 0)
    page.dialog.controls["bouton"].drawing.mouse("mouseEntered")
    button.hide()
    button.show("Se connecter", "primary", 0, 0)
    assert _rects(page.dialog.drawn("bouton"), BLUE) == [(4, 4, 128, 40)]


def test_only_the_keyboard_shows_the_focus_ring():
    page = _page()
    control = _button(page)
    page.dialog.focus_on(control, NOT_THE_KEYBOARD)
    assert _rects(control.drawing.content(), RING) == []
    page.dialog.focus_on(control, TAB)
    assert _rects(control.drawing.content(), RING) == [
        (0, 0, 136, 2), (0, 46, 136, 2), (0, 0, 2, 48), (134, 0, 2, 48)]


def test_the_ring_leaves_with_the_focus():
    page = _page()
    first, other = page.button("bouton", lambda: None), page.button("autre", lambda: None)
    page.open(None)
    first.show("Un", "primary", 0, 0)
    other.show("Deux", "primary", 200, 0)
    page.dialog.focus_on(page.dialog.controls["bouton"], TAB)
    page.dialog.focus_on(page.dialog.controls["autre"], TAB)
    assert _rects(page.dialog.drawn("bouton"), RING) == []
    assert _rects(page.dialog.drawn("autre"), RING)


def test_an_icon_precedes_the_label():
    drawn = _button(_page(), "tertiary", icon=REFRESH_ICON).drawing.content()
    [icon] = [item for item in drawn if item.what == "image"]
    assert (icon.x, icon.y, icon.width, icon.height) == (18, 16, 16, 16)
    assert REFRESH_ICON in icon.svg and "#000091" in icon.svg
    assert _text(drawn).x == 42


def test_the_refresh_icon_of_the_settings_window_is_the_dsfr_one():
    assert dsfr.REFRESH == REFRESH_ICON


@pytest.mark.parametrize("act", ["click", "press"])
def test_a_button_acts_once_per_gesture(act):
    page, pressed = _page(), []
    _button(page, press=lambda: pressed.append(act))
    getattr(page.dialog, act)("Se connecter")
    assert pressed == [act]


def test_a_double_click_acts_once():
    """Un bouton qui change de rôle au premier clic ne reçoit pas le second."""
    page, pressed = _page(), []
    _button(page, press=lambda: pressed.append(1))
    page.dialog.double_click("Se connecter")
    assert pressed == [1]


def test_releasing_the_mouse_elsewhere_gives_up():
    pressed = []
    drawing = _button(_page(), press=lambda: pressed.append(1)).drawing
    drawing.mouse("mousePressed")
    drawing.mouse("mouseReleased", x=500)
    drawing.mouse("mouseReleased")
    assert pressed == []


def test_a_right_click_is_not_a_press():
    pressed = []
    drawing = _button(_page(), press=lambda: pressed.append(1)).drawing
    drawing.mouse("mousePressed", buttons=2)
    drawing.mouse("mouseReleased", buttons=2)
    assert pressed == []


@pytest.mark.parametrize("gesture", [
    lambda dialog: dialog.click("Fermer"), lambda dialog: dialog.press("Fermer"),
    lambda dialog: dialog.escape()], ids=["mouse", "keyboard", "escape"])
def test_the_closing_button_ends_the_dialog(gesture):
    page = _page()
    _button(page, "secondary", "Fermer", press=None)
    assert not page.dialog.closed
    gesture(page.dialog)
    assert page.dialog.closed


@pytest.mark.parametrize("level, background, text, icon", [
    ("success", 0xB8FEC9, 0x18753C, SUCCESS_ICON),
    ("info", 0xE8EDFF, 0x0063CB, None),
    ("warning", 0xFFE9E6, 0xB34000, WARNING_ICON),
    ("error", 0xFFE9E9, 0xCE0500, ERROR_ICON),
])
def test_a_badge_has_the_colours_and_the_icon_of_its_level(level, background, text, icon):
    page = _page()
    badge = page.badge("badge")
    page.open(None)
    assert badge.show("Connecté", level, 24, 60) == 24
    drawn = page.dialog.drawn("badge")
    label = _text(drawn)
    assert (label.text, label.size, label.weight, label.colour) == ("CONNECTÉ", 14, 150.0, text)
    assert label.x == (26 if icon else 8)
    # « CONNECTÉ » fait 56 pixels, et la marge de droite 8.
    assert page.dialog.controls["badge"].area == (24, 60, label.x + 56 + 8, 24)
    assert _rects(drawn, background)
    icons = [item for item in drawn if item.what == "image" and item.width == 16]
    assert [(item.x, item.y) for item in icons] == ([(6, 4)] if icon else [])
    assert all(icon in item.svg and f"#{text:06x}" in item.svg for item in icons)


def test_a_badge_has_round_corners():
    """Un rayon de 4 pixels : rien n'est peint dans les angles que les arrondis."""
    page = _page()
    badge = page.badge("badge")
    page.open(None)
    badge.show("Connecté", "success", 0, 0)
    drawn = page.dialog.drawn("badge")
    assert _rects(drawn, 0xB8FEC9) == [(4, 0, 82, 24), (0, 4, 90, 16)]
    corners = [(item.x, item.y) for item in drawn if item.what == "image" and item.width == 8]
    assert corners == [(0, 0), (82, 0), (0, 16), (82, 16)]


@pytest.mark.parametrize("style, size, line, weight, colour", [
    (dsfr.TITLE, 20, 28, 150.0, 0x161616),
    (dsfr.BODY, 16, 24, 100.0, 0x3A3A3A),
    (dsfr.STRONG, 16, 24, 150.0, 0x3A3A3A),
    (dsfr.MENTION, 16, 24, 100.0, 0x666666),
    (dsfr.SMALL_MENTION, 14, 24, 100.0, 0x666666),
])
def test_a_text_has_the_size_and_the_line_of_its_style(style, size, line, weight, colour):
    page = _page()
    text = page.text("texte", style)
    page.open(None)
    assert text.show("un deux", 24, 0, 3 * size) == 2 * line
    first, second = page.dialog.drawn("texte")
    assert (first.text, second.text) == ("un", "deux")
    assert second.y - first.y == line
    assert (first.size, first.weight, first.colour) == (size, weight, colour)


def test_an_error_message_has_its_icon_before_the_text():
    page = _page()
    message = page.message("erreur")
    page.open(None)
    assert message.show("Réessayez.", 24, 0, 470) == 20
    drawn = page.dialog.drawn("erreur")
    label = _text(drawn)
    assert (label.x, label.size, label.colour) == (20, 12, 0xCE0500)
    [icon] = [item for item in drawn if item.what == "image"]
    assert (icon.x, icon.y, icon.width) == (0, 2, 16) and ERROR_ICON in icon.svg


def test_a_long_text_goes_on_the_next_line_then_is_cut():
    """Une lettre de 16 pixels en fait 8 de large : dix tiennent dans 80."""
    page = _page()
    assert page.wrap("un deux trois quatre", dsfr.BODY, 80) == ["un deux", "trois", "quatre"]
    assert page.wrap("un deux trois quatre", dsfr.BODY, 80, lines=2) == ["un deux", "trois qua…"]
    assert page.wrap("prenom.nom@exemple.fr", dsfr.BODY, 80) == ["prenom.no…"]
    assert page.wrap("un\ndeux", dsfr.BODY, 80) == ["un deux"]
    assert page.wrap("", dsfr.BODY, 80) == []


def test_an_endless_text_is_cut_in_a_few_measures():
    """Mesurer un texte prend du temps au thread principal."""
    page, measured = _page(), []
    measure = page.measure
    page.measure = lambda text, style: measured.append(text) or measure(text, style)
    assert page.wrap("mot " * 5000, dsfr.BODY, 80, lines=2) == ["mot mot", "mot mot m…"]
    assert page.wrap("m" * 20000, dsfr.BODY, 80) == ["mmmmmmmmm…"]
    assert len(measured) < 50


def test_a_screen_reader_gets_real_texts_and_buttons():
    """Le badge s'affiche en capitales et se lit en minuscules ; un texte coupé à
    l'écran se lit en entier."""
    page = _page()
    badge, text = page.badge("badge"), page.text("texte", dsfr.BODY, lines=1)
    button = page.button("bouton", lambda: None)
    hidden = page.button("absent", lambda: None)
    page.open(None)
    badge.show("Connecté", "success", 0, 0)
    text.show("un deux trois", 0, 30, 80)
    button.show("Fermer", "secondary", 0, 60)
    hidden.show("Annuler", "secondary", 0, 60)
    hidden.hide()
    assert page.dialog.read() == [
        ("FixedText", "Connecté"), ("FixedText", "un deux trois"), ("Button", "Fermer")]
    assert page.dialog.texts() == ["CONNECTÉ", "un deux t…", "Fermer"]


def test_everything_grows_with_the_density_of_the_screen():
    page = _page(dpi=144)
    page.resize(200)
    control = _button(page)
    assert page.dialog.size == (780, 300)
    assert control.area == (30, 144, 204, 72)
    drawn = control.drawing.content()
    assert _rects(drawn, BLUE) == [(6, 6, 192, 60)]
    assert (_text(drawn).x, _text(drawn).size) == (30, 24)


def test_on_a_dense_screen_a_focused_icon_button_doubles_its_border_ring_and_icon():
    """À 192 dpi, la bordure fait 2 pixels, l'anneau 4 et l'icône 32 : le double du 96."""
    page = _page(dpi=192)
    control = _button(page, "tertiary", icon=dsfr.REFRESH)
    page.dialog.focus_on(control, TAB)
    drawn = control.drawing.content()
    assert _rects(drawn, 0xDDDDDD) == [
        (8, 8, 300, 2), (8, 86, 300, 2), (8, 8, 2, 80), (306, 8, 2, 80)]
    assert _rects(drawn, RING) == [(0, 0, 316, 4), (0, 92, 316, 4), (0, 0, 4, 96), (312, 0, 4, 96)]
    [icon] = [item for item in drawn if item.what == "image"]
    assert (icon.x, icon.y, icon.width, icon.height) == (36, 32, 32, 32)
    assert 'width="32" height="32"' in icon.svg
    # Le texte est centré dans sa ligne de 48 pixels : 15 pixels CSS, doublés.
    assert _text(drawn).y == 30


@pytest.mark.parametrize("fonts, text, button", [
    (("Arial",), ("Arial", 100.0), ("Arial", 100.0)),
    (("Arial", "Marianne", "Marianne Medium"), ("Marianne", 100.0), ("Marianne Medium", 100.0)),
    (("Arial", "Marianne"), ("Marianne", 100.0), ("Marianne", 100.0)),
], ids=["arial", "marianne", "marianne-without-medium"])
def test_marianne_is_used_when_the_workstation_has_it(fonts, text, button):
    """Arial n'a pas de graisse moyenne : comme dans un navigateur, un bouton prend la
    normale."""
    page = _page(fonts=fonts)
    body = page.text("texte", dsfr.BODY)
    control = _button(page)
    body.show("un", 0, 0, 100)
    shown, label = _text(page.dialog.drawn("texte")), _text(control.drawing.content())
    assert (shown.family, shown.weight) == text
    assert (label.family, label.weight) == button

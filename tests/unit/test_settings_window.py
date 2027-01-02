"""La fenêtre Paramètres d'une version normale : où se place chaque élément, et ce
qu'en obtiennent une souris, un clavier et un lecteur d'écran."""

from types import SimpleNamespace

import pytest

from tests.stubs.uno_stubs import install

install()

from src.mirai import i18n  # noqa: E402
from src.mirai.ui.settings_window import SettingsWindow, View  # noqa: E402
from tests.stubs.fake_uno_window import NOT_THE_KEYBOARD, TAB, FakeOffice  # noqa: E402

CONNECTED = View("Connecté", "success", "prenom.nom@exemple.fr", model="nom-du-modele",
                 described="Description du modèle")
EXPIRED = CONNECTED._replace(badge="Connexion expirée", level="warning",
                             sentence="Reconnectez-vous pour utiliser l'assistant.",
                             action="Se reconnecter")
SIGNING_IN = EXPIRED._replace(badge="Connexion en cours…", level="info",
                              sentence="Terminez-la dans votre navigateur.",
                              action="Annuler", cancels=True, reloads=False)

BLUE, GREY, WHITE = 0x000091, 0xDDDDDD, 0xF5F5FE
REFRESH_ICON = (
    "M5.46 4.43a10 10 0 0 1 14.73 13.3L17 12.01h3A8 8 0 0 0 6.46 6.23l-1-1.8zm13.08 15.14"
    "A10 10 0 0 1 3.8 6.27L7 11.99H4a8 8 0 0 0 13.54 5.77l1 1.8z")


def _open(view=CONNECTED, on_action=None, on_reload=None, **office):
    office = FakeOffice(**office)
    window = SettingsWindow(office.ctx, office.toolkit, on_action, on_reload)
    window.open(None)
    window.show(view)
    return window, window.dialog


def _tops(dialog):
    """Le haut de chaque élément affiché, dans l'ordre de la fenêtre."""
    def top(control):
        # Un bouton laisse 4 pixels à son anneau de focus.
        return control.area[1] + (4 if control.model.kind == "Button" else 0)
    return [(control.model.Label, top(control)) for control in dialog.controls.values()
            if control.visible]


def test_a_connected_workstation():
    _, dialog = _open()
    assert dialog.title == "MIrAI — Paramètres"
    assert _tops(dialog) == [
        ("État de la connexion", 24), ("Connecté", 60), ("prenom.nom@exemple.fr", 94),
        ("Modèle", 142), ("nom-du-modele", 178), ("Description du modèle", 202),
        ("Recharger la configuration", 258), ("Fermer", 258)]
    assert dialog.size == (520, 322)


def test_an_expired_session_has_its_button_under_the_sentence():
    _, dialog = _open(EXPIRED)
    assert _tops(dialog) == [
        ("État de la connexion", 24), ("Connexion expirée", 60),
        ("Reconnectez-vous pour utiliser l'assistant.", 94), ("Se reconnecter", 134),
        ("Modèle", 198), ("nom-du-modele", 234), ("Description du modèle", 258),
        ("Recharger la configuration", 314), ("Fermer", 314)]
    assert dialog.size == (520, 378)


@pytest.mark.parametrize("view, button, text, border", [
    (EXPIRED, "action", WHITE, BLUE), (SIGNING_IN, "action", BLUE, BLUE),
    (CONNECTED, "close", BLUE, BLUE), (CONNECTED, "reload", BLUE, GREY)],
    ids=["sign-in", "cancel", "close", "reload"])
def test_only_signing_in_stands_out(view, button, text, border):
    drawn = _open(view)[1].drawn(button)
    assert [item.colour for item in drawn if item.what == "text"] == [text]
    assert border in {item.colour for item in drawn if item.what == "rect"}


def test_the_reload_button_has_the_refresh_icon():
    drawn = _open()[1].drawn("reload")
    [icon] = [item for item in drawn if item.what == "image"]
    assert REFRESH_ICON in icon.svg


def test_the_bottom_buttons_sit_at_both_ends():
    _, dialog = _open()
    reload, close = dialog.button("Recharger la configuration"), dialog.button("Fermer")
    assert reload.area[0] + 4 == 24
    assert close.area[0] + close.area[2] - 4 == 520 - 24


def test_a_missing_sentence_or_description_keeps_its_place():
    """Rien ne bouge quand l'état arrive après « Vérification… »."""
    _, full = _open()
    _, dialog = _open(CONNECTED._replace(sentence="", described=""))
    places = dict(_tops(full))
    assert all(places[label] == top for label, top in _tops(dialog))
    assert dialog.size == full.size
    assert "" not in [label for label, _ in _tops(dialog)]


def test_a_known_model_stands_out():
    _, dialog = _open()
    [name] = [item for item in dialog.drawn() if item.what == "text"
              and item.text == "nom-du-modele"]
    assert (name.weight, name.colour) == (150.0, 0x3A3A3A)
    _, dialog = _open(CONNECTED._replace(model="Non disponible", model_known=False))
    [name] = [item for item in dialog.drawn() if item.what == "text"
              and item.text == "Non disponible"]
    assert (name.weight, name.colour) == (100.0, 0x666666)


def test_a_long_description_takes_three_lines_and_is_read_whole():
    described = " ".join(["description"] * 40)
    _, dialog = _open(CONNECTED._replace(described=described))
    lines = [item for item in dialog.drawn("description") if item.what == "text"]
    assert len(lines) == 3 and lines[-1].text.endswith("…")
    assert ("FixedText", described) in dialog.read()
    assert dialog.size == (520, 322 + 2 * 24)


def test_an_error_stands_above_the_bottom_buttons_until_the_next_view():
    window, dialog = _open(CONNECTED._replace(error="Réessayez."))
    places = dict(_tops(dialog))
    assert (places["Réessayez."], places["Fermer"]) == (258, 294)
    assert dialog.size == (520, 358)
    window.show(CONNECTED)
    assert "Réessayez." not in dict(_tops(dialog))
    assert dialog.size == (520, 322)


def test_the_button_of_the_situation_changes_its_role_in_place():
    """Le même bouton se connecte puis annule : le clavier ne le perd pas."""
    actions = []
    window, dialog = _open(EXPIRED, on_action=lambda: actions.append(1))
    dialog.press("Se reconnecter")
    window.show(EXPIRED._replace(action="Annuler", cancels=True, reloads=False))
    assert dialog.focused is dialog.button("Annuler")
    dialog.press("Annuler")
    assert len(actions) == 2
    assert not dialog.button("Recharger la configuration").usable


def _ring_is_on(dialog, label):
    return any(item.what == "rect" and item.colour == 0x0A76F6
               for item in dialog.button(label).drawing.content())


@pytest.mark.parametrize("reason, ringed", [(TAB, True), (NOT_THE_KEYBOARD, False)],
                         ids=["keyboard", "mouse"])
def test_the_focus_goes_to_close_when_the_focused_button_leaves(reason, ringed):
    window, dialog = _open(EXPIRED)
    dialog.focus_on(dialog.button("Se reconnecter"), reason)
    window.show(CONNECTED)
    assert dialog.focused is dialog.button("Fermer")
    assert _ring_is_on(dialog, "Fermer") is ringed


def test_the_window_opens_with_the_focus_on_close_and_no_ring():
    _, dialog = _open()
    assert dialog.focused is dialog.button("Fermer")
    assert not _ring_is_on(dialog, "Fermer")


def test_tab_goes_from_top_to_bottom():
    _, dialog = _open(EXPIRED)
    assert dialog.tab_order() == ["Se reconnecter", "Recharger la configuration", "Fermer"]


@pytest.mark.parametrize("gesture", [
    lambda dialog: dialog.click("Fermer"), lambda dialog: dialog.press("Fermer"),
    lambda dialog: dialog.escape()], ids=["mouse", "keyboard", "escape"])
def test_the_window_closes(gesture):
    _, dialog = _open()
    gesture(dialog)
    assert dialog.closed


def test_reloading_is_one_gesture():
    reloads = []
    _, dialog = _open(on_reload=lambda: reloads.append(1))
    dialog.click("Recharger la configuration")
    dialog.press("Recharger la configuration")
    assert len(reloads) == 2


@pytest.mark.parametrize("code", i18n.SUPPORTED)
def test_the_bottom_buttons_never_meet(code):
    i18n.set_locale(code)
    _, dialog = _open()
    reload, close = [control for control in dialog.shown("Button")]
    assert reload.area[0] + reload.area[2] < close.area[0]
    assert close.area[0] + close.area[2] - 4 == dialog.size[0] - 24


def test_a_long_reload_label_widens_the_window_and_keeps_the_buttons_apart(monkeypatch):
    long_label = "Recharger la configuration, puis vérifier de nouveau la connexion au service"
    monkeypatch.setitem(i18n.CATALOG, "settings.reload", {"fr": long_label})
    _, dialog = _open()
    reload, close = dialog.button(long_label), dialog.button("Fermer")
    assert dialog.size[0] > 520
    assert reload.area[0] + reload.area[2] < close.area[0]
    assert close.area[0] + close.area[2] - 4 == dialog.size[0] - 24


def test_the_window_is_centred_on_the_document():
    office = FakeOffice()
    window = SettingsWindow(office.ctx, office.toolkit, None, None)
    window.open(SimpleNamespace(
        getPosSize=lambda: SimpleNamespace(X=100, Y=50, Width=1520, Height=922)))
    window.show(CONNECTED)
    assert window.dialog.position == (100 + 500, 50 + 200)


def test_the_window_stays_where_the_user_moved_it():
    office = FakeOffice()
    window = SettingsWindow(office.ctx, office.toolkit, None, None)
    window.open(SimpleNamespace(
        getPosSize=lambda: SimpleNamespace(X=0, Y=0, Width=1520, Height=922)))
    window.show(CONNECTED)
    window.dialog.setPosSize(7, 9, 0, 0, 3)
    window.show(EXPIRED)
    assert window.dialog.position == (7, 9)

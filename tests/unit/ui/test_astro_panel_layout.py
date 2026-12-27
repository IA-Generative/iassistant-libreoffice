"""Le parcours « Astro » se lit en entier : chaque texte a la place de ses
lignes, rien ne se chevauche, rien ne dépasse du volet."""

import math
from datetime import datetime
from types import SimpleNamespace

from tests.stubs import uno_stubs

uno_stubs.install()

from src.mirai.core import astro_run
from src.mirai.ui import astro

CHARS_PER_LINE = 52     # ce que tient une ligne à la largeur du parcours, mesuré à l'écran


class _Form:
    """Retient la place de chaque contrôle posé."""

    def __init__(self):
        self.boxes = {}

    def label(self, name, text, x, y, w, h, **_style):
        self.boxes[name] = (text, x, y, w, h)

    def button(self, name, text, x, y, w, h, _action, **_style):
        self.boxes[name] = (text, x, y, w, h)

    link = button


def _drawn():
    panel = astro.Panel.__new__(astro.Panel)
    panel.form = _Form()
    real = astro.danger_button
    astro.danger_button = lambda form, *args: form.button(*args)
    try:
        panel._build()
    finally:
        astro.danger_button = real
    return panel.form.boxes


def _lines(text):
    return math.ceil(len(text) / CHARS_PER_LINE)


def test_every_fixed_text_has_room_for_all_its_lines():
    for name, (text, _x, _y, _w, height) in _drawn().items():
        assert height >= _lines(text) * astro.LINE, name


def test_the_longest_reports_fit_in_the_result_zone():
    height = _drawn()["result"][4]
    counts = {"nouvelles": 1234, "modifiees": 1234, "a_arbitrer": 1234, "retirees": 1234,
              "en_double": 12}
    reports = [astro.explain(astro_run.Outcome(code="X", mode=mode, done=True, counts=counts))[0]
               for mode in (astro_run.SIMULATION, astro_run.WRITE)]
    reports += [astro.explain(astro_run.Outcome(code="X", mode=astro_run.WRITE, motif=reason,
                                                message=""))[0] for reason in astro.REASONS]
    for report in reports:
        assert height >= _lines(report) * astro.LINE, report


def test_the_states_of_step_one_fit_under_its_buttons():
    height = _drawn()["s1_state"][4]
    named = {"name": "Préfecture de la Seine-Maritime et de la région Normandie", "known": True,
             "last": datetime(2026, 1, 1).astimezone()}
    for text in (astro.READ_ONLY, astro.NO_ACCESS, astro.explain_check("ok", 1234, named)[0],
                 astro.explain_check("ok", 0, named)[0],
                 astro.explain_check("INJOIGNABLE", 0)[0]):
        assert height >= _lines(text) * astro.LINE, text


def test_nothing_overlaps_and_nothing_leaves_the_panel():
    boxes = _drawn()
    # Zones qui se remplacent au même endroit : une seule est montrée à la fois.
    swapped = [{"check", "access"}, {"check", "signin"}, {"access", "signin"},
               {"write", "stop"}]
    names = sorted(boxes)
    for name in names:
        _text, x, y, w, h = boxes[name]
        assert x >= 0 and x + w <= astro.Panel.WIDTH and y + h <= astro.Panel.HEIGHT, name
    for i, first in enumerate(names):
        for second in names[i + 1:]:
            if {first, second} in swapped:
                continue
            _, x1, y1, w1, h1 = boxes[first]
            _, x2, y2, w2, h2 = boxes[second]
            apart = x1 + w1 <= x2 or x2 + w2 <= x1 or y1 + h1 <= y2 or y2 + h2 <= y1
            assert apart, (first, second)


def test_the_assist_code_its_copy_button_and_what_the_click_did_come_before_the_first_step():
    """Le bas de l'onglet sort de l'écran sur une fenêtre basse : ce que l'agent
    donne au téléphone se lit sans faire défiler."""
    boxes = _drawn()
    first_step = boxes["s1"][2]
    for name in ("assist", "code", "copy", "note"):
        _text, _x, y, _w, h = boxes[name]
        assert y + h <= first_step, name


# -- le verrou du classeur épargne l'onglet -----------------------------------------------

class _Node:
    """Un maillon de la chaîne d'accessibilité : sa place dans son parent, sa taille."""

    def __init__(self, x, y, width, height, parent=None):
        self.box, self.parent = (x, y, width, height), parent

    def getAccessibleContext(self):
        return self

    def getLocation(self):
        return SimpleNamespace(X=self.box[0], Y=self.box[1])

    def getSize(self):
        return SimpleNamespace(Width=self.box[2], Height=self.box[3])

    def getAccessibleParent(self):
        return self.parent


class _Window:
    """Une fenêtre enfant du document : sa place seulement, pas d'accessibilité."""

    def __init__(self, x, y, width, height):
        self.box = (x, y, width, height)

    def getPosSize(self):
        return SimpleNamespace(X=self.box[0], Y=self.box[1], Width=self.box[2],
                               Height=self.box[3])


def _document(*children, size=(2560, 1221)):
    return SimpleNamespace(getWindows=lambda: children,
                           getPosSize=lambda: SimpleNamespace(Width=size[0], Height=size[1]))


def _panel_in_sidebar():
    """Le panneau, deux niveaux sous la barre latérale posée à droite du document."""
    document = _Node(0, 70, 2560, 1221)
    sidebar = _Node(2129, 0, 431, 1221, document)
    deck = _Node(0, 30, 395, 1191, sidebar)
    return _Node(8, 10, 364, 840, deck)


GRID, FORMULA, SIDEBAR = (_Window(0, 37, 2129, 1184), _Window(0, 0, 2129, 37),
                          _Window(2129, 0, 431, 1221))


def test_the_tab_is_placed_in_the_document_window_by_adding_up_its_ancestors():
    assert astro.place_in(_document(), _panel_in_sidebar()) == (2137, 40)


def test_the_lock_takes_every_window_of_the_document_but_the_one_holding_the_tab():
    document = _document(GRID, SIDEBAR, FORMULA, _Window(0, 0, 0, 0))
    assert astro.windows_beside(document, _panel_in_sidebar()) == [GRID, FORMULA,
                                                                   document.getWindows()[3]]


def test_a_tab_that_cannot_be_told_apart_is_reported_as_such():
    assert astro.windows_beside(_document(GRID), _panel_in_sidebar()) is None
    assert astro.windows_beside(_document(GRID, SIDEBAR, size=(1, 1)), _panel_in_sidebar()) is None
    assert astro.windows_beside(SimpleNamespace(), _panel_in_sidebar()) is None


class _Switch:
    def __init__(self, enabled):
        self.enabled, self.cut = enabled, 0

    def isEnabled(self):
        return self.enabled

    def setEnable(self, enabled):
        self.enabled, self.cut = enabled, self.cut + (not enabled)


def test_every_locked_window_is_cut_again_before_the_screen_gets_its_turn():
    """Y compris celles qui se disent encore coupées : Calc a pu rallumer une
    fenêtre qu'elles contiennent."""
    panel = astro.Panel.__new__(astro.Panel)
    still_cut, back_on = _Switch(False), _Switch(True)
    panel._locked, panel.embedded = (still_cut, back_on), False
    panel._hold_lock()
    assert (still_cut.enabled, back_on.enabled) == (False, False)
    assert (still_cut.cut, back_on.cut) == (1, 1)


class _Controller:
    def __init__(self):
        self.handlers = []

    def addKeyHandler(self, handler):
        self.handlers.append(handler)

    def removeKeyHandler(self, handler):
        self.handlers.remove(handler)


class _Workbook:
    def __init__(self):
        self.controller = _Controller()

    def getCurrentController(self):
        return self.controller


def _panel_on(workbook):
    panel = astro.Panel.__new__(astro.Panel)
    panel.doc, panel._deaf = workbook, None
    return panel


def test_the_workbook_swallows_every_keystroke_while_it_is_being_updated():
    """Une frappe faite pendant la mise à jour n'atteint aucune cellule."""
    workbook = _Workbook()
    panel = _panel_on(workbook)
    panel._mute_keyboard(True)
    panel._mute_keyboard(True)
    (handler,) = workbook.controller.handlers
    assert handler.keyPressed(object()) is True
    assert handler.keyReleased(object()) is True


def test_the_workbook_hears_the_keyboard_again_once_the_update_is_over():
    workbook = _Workbook()
    panel = _panel_on(workbook)
    panel._mute_keyboard(True)
    panel._mute_keyboard(False)
    panel._mute_keyboard(False)
    assert workbook.controller.handlers == []


class _Url:
    def __init__(self, complete):
        self.Complete = complete


class _Request:
    def __init__(self, url):
        self.FeatureURL = url


class _Sent:
    def __init__(self, sent):
        self.sent = sent

    def dispatch(self, url, _arguments):
        self.sent.append(url)


class _Frame:
    def __init__(self):
        self.gates, self.sent = [], []

    def queryDispatch(self, _url, _target, _flags):
        return _Sent(self.sent)

    def registerDispatchProviderInterceptor(self, gate):
        self.gates.append(gate)

    def releaseDispatchProviderInterceptor(self, gate):
        self.gates.remove(gate)


def _panel_in(frame):
    workbook = _Workbook()
    workbook.controller.getFrame = lambda: frame
    panel = _panel_on(workbook)
    panel._no_command = None
    return panel


def test_no_command_of_calc_reaches_the_workbook_while_it_is_being_updated():
    """Menus, barres d'outils et raccourcis : une ligne supprimée en cours de
    route ferait écrire la suite au mauvais endroit."""
    frame = _Frame()
    panel = _panel_in(frame)
    panel._refuse_commands(True)
    panel._refuse_commands(True)
    (gate,) = frame.gates
    delete_rows = _Url(".uno:DeleteRows")
    assert gate.queryDispatch(delete_rows, "_self", 0) is None
    assert gate.queryDispatches((_Request(delete_rows), _Request(delete_rows))) == (None, None)


def test_the_mirai_menu_keeps_its_entries_but_they_wait_for_the_end_of_the_update():
    """Une entrée rendue sans commande resterait grisée après la mise à jour."""
    frame = _Frame()
    panel = _panel_in(frame)
    panel._refuse_commands(True)
    url = _Url("service:fr.gouv.interieur.mirai.do?AstroSynchro")
    entry = frame.gates[0].queryDispatch(url, "_self", 0)
    entry.dispatch(url, ())
    assert frame.sent == []
    panel._refuse_commands(False)
    entry.dispatch(url, ())
    assert frame.sent == [url]


class _Tab:
    def __init__(self, active):
        self.active, self.activated = active, 0

    def isActive(self):
        return self.active

    def activate(self, _focus):
        self.active, self.activated = True, self.activated + 1


def _workbook_with(tab):
    workbook = _Workbook()
    decks = type("Decks", (), {"getByName": lambda _self, _name: tab})()
    sidebar = type("Sidebar", (), {"getDecks": lambda _self: decks})()
    workbook.controller.getSidebar = lambda: sidebar
    return workbook


def test_the_astro_tab_comes_back_in_front_when_the_agent_opened_another_one():
    """Styles et Propriétés agissent sur le classeur sans passer par ses commandes."""
    tab = _Tab(active=False)
    astro.deck.keep_front(_workbook_with(tab))
    assert tab.active and tab.activated == 1


def test_an_astro_tab_already_in_front_is_left_alone():
    """L'activer une seconde fois le refermerait."""
    tab = _Tab(active=True)
    astro.deck.keep_front(_workbook_with(tab))
    assert tab.activated == 0


def test_the_commands_of_calc_work_again_once_the_update_is_over():
    frame = _Frame()
    panel = _panel_in(frame)
    panel._refuse_commands(True)
    panel._refuse_commands(False)
    panel._refuse_commands(False)
    assert frame.gates == []

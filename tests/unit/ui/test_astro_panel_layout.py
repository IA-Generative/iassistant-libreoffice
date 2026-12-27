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
    swapped = [{"check", "access"}, {"write", "stop"}]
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


# -- le verrou du classeur épargne l'onglet -----------------------------------------------

class _Window:
    def __init__(self, x, y, width, height):
        self.box = (x, y, width, height)

    def getAccessibleContext(self):
        return SimpleNamespace(getLocationOnScreen=lambda: SimpleNamespace(
            X=self.box[0], Y=self.box[1]))

    def getPosSize(self):
        return SimpleNamespace(Width=self.box[2], Height=self.box[3])


def _document(*children):
    return SimpleNamespace(getWindows=lambda: children)


def test_the_lock_takes_every_window_of_the_document_but_the_one_holding_the_tab():
    grid, formula, sidebar = _Window(0, 37, 2129, 1184), _Window(0, 0, 2129, 37), \
        _Window(2129, 0, 431, 1221)
    panel = _Window(2145, 40, 364, 820)
    assert astro.windows_beside(_document(grid, sidebar, formula), panel) == [grid, formula]


def test_a_tab_that_cannot_be_told_apart_is_reported_as_such():
    grid = _Window(0, 37, 2129, 1184)
    assert astro.windows_beside(_document(grid), _Window(2145, 40, 364, 820)) is None
    assert astro.windows_beside(SimpleNamespace(), _Window(0, 0, 1, 1)) is None

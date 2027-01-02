"""Les textes du parcours « Astro » gardent leur place quelle que soit la police :
ce qui est trop grand pousse la suite, ce qui tient ne bouge rien."""

from types import SimpleNamespace

from tests.stubs import uno_stubs

uno_stubs.install()

from src.mirai.ui import eloignement, measured

BOXES = {"title": (16, 12, 332, 22), "left": (16, 36, 162, 26), "right": (186, 36, 162, 26),
         "state": (16, 66, 332, 92), "end": (16, 162, 332, 18)}


def _arranged(widths=None, heights=None, elastic=()):
    return measured.arrange(BOXES, lambda n: (widths or {}).get(n, 0),
                            lambda n, _w: (heights or {}).get(n), elastic)


def test_texts_that_fit_stay_where_they_are_drawn():
    assert _arranged() == BOXES
    assert _arranged(widths={"left": 150, "right": 162},
                     heights={name: 10 for name in BOXES}) == BOXES


def test_a_taller_text_pushes_everything_below_it_by_what_it_lacked():
    placed = _arranged(heights={"title": 52})
    assert placed["title"] == (16, 12, 332, 52)
    assert [placed[n][1] - BOXES[n][1] for n in ("left", "right", "state", "end")] == [30] * 4


def test_a_changing_text_takes_the_height_of_what_it_says_and_none_when_empty():
    assert _arranged(heights={"state": 23}, elastic=("state",))["end"][1] == 162 - 69
    assert _arranged(heights={"state": 0}, elastic=("state",))["end"][1] == 162 - 92
    assert _arranged(heights={"state": 115}, elastic=("state",))["end"][1] == 162 + 23


def test_a_wide_button_takes_the_room_its_neighbour_leaves():
    placed = _arranged(widths={"left": 80, "right": 200})
    (x1, y1, w1, _), (x2, y2, w2, _) = placed["left"], placed["right"]
    assert w1 >= 80 and w2 >= 200 and y1 == y2
    assert x1 == 16 and x1 + w1 + 8 == x2 and x2 + w2 == 348


def test_two_buttons_too_wide_for_one_row_go_one_under_the_other():
    placed = _arranged(widths={"left": 180, "right": 180})
    assert placed["left"] == (16, 36, 332, 26)
    assert placed["right"] == (16, 66, 332, 26)
    assert placed["state"][1] == 96


def test_controls_that_replace_each_other_keep_the_same_place():
    boxes = dict(BOXES, other=(16, 36, 162, 26))
    placed = measured.arrange(boxes, lambda n: {"other": 190}.get(n, 0), lambda _n, _w: None)
    assert placed["other"] == placed["left"]


class _Control:
    def __init__(self, width, peer=True):
        self.width, self.peer, self.placed = width, peer, []

    def getPreferredSize(self):
        return SimpleNamespace(Width=self.width, Height=23)

    def getPeer(self):
        return self if self.peer else None

    def calcAdjustedSize(self, _size):
        return SimpleNamespace(Width=self.width, Height=46)

    def setPosSize(self, *place):
        self.placed.append(place[:4])

    def setVisible(self, _visible):
        pass


def _form(**controls):
    form = eloignement.Form.__new__(eloignement.Form)
    form.dialog = SimpleNamespace(getControl=controls.get)
    form.models = {n: SimpleNamespace(Label="texte", MultiLine=False) for n in controls}
    form.boxes = {n: BOXES[n] for n in controls}
    form._placed, form._grown, form._hidden = {}, 0, set()
    return form


def test_a_hidden_button_does_not_split_the_row_of_the_shown_ones(monkeypatch):
    monkeypatch.setattr(eloignement.uno, "createUnoStruct",
                        lambda _name, *args: SimpleNamespace(args=args), raising=False)
    form = _form(left=_Control(300), right=_Control(100))
    form.settle()
    assert form._placed["right"][1] > form._placed["left"][1]
    form.show("left", False)
    form.settle()
    assert form._placed["right"][1] == form._placed["left"][1]


def test_a_control_not_on_screen_yet_keeps_its_drawn_place():
    form = _form(title=_Control(100, peer=False))
    assert form.settle() == 34
    assert form._placed["title"] == BOXES["title"]


def test_a_control_already_in_place_is_not_moved_again():
    control = _Control(100, peer=False)
    form = _form(title=control)
    form.settle()
    form.settle()
    assert len(control.placed) == 1

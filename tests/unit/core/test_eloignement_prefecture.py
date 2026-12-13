"""Préfecture au nom de laquelle l'agent agit : le choix proposé à l'agent
rattaché à plusieurs préfectures (ou administrateur), gardé d'une session à
l'autre, et la préfecture d'un acte qui suit ses envois."""

from types import SimpleNamespace

from src.mirai.core.eloignement import api, link, outbox
from src.mirai.core.eloignement import session as session_mod
from src.mirai.ui import eloignement as ui
from tests.stubs.fake_eloignement import FakeEloignementShell, FakeLinkedDoc, ScriptedRelay

OFFER = {"prefectures": [{"code": "gard", "nom": "Préfecture du Gard"},
                         {"code": "lozere", "nom": None}, {"code": "vaucluse", "nom": ""}],
         "courante": None, "administrateur": True}
CODES = {"prefectures": ["gard", "lozere", "vaucluse"],
         "noms": {"gard": "Préfecture du Gard"}, "courante": "", "administrateur": True}


def _session(tmp_path, *responses):
    session_mod.reset_for_tests()
    relay = ScriptedRelay(*responses)
    shell = FakeEloignementShell(relay, data_dir=str(tmp_path / "data"))
    return session_mod.Session(shell), relay


# -- client ----------------------------------------------------------------------------

def test_calls_name_the_chosen_prefecture_and_none_without_a_choice():
    relay = ScriptedRelay((200, {}, {"items": []}), (200, {}, {"items": []}))
    client = api.Client(relay)
    client.modeles()
    client.within("lozere").modeles()
    assert "X-Agent-Prefecture" not in relay.calls[0]["headers"]
    assert relay.calls[1]["headers"]["X-Agent-Prefecture"] == "lozere"


def test_the_offer_reads_the_list_and_whether_the_agent_is_an_admin():
    client = api.Client(ScriptedRelay((200, {}, OFFER)))
    assert client.prefectures() == {
        "prefectures": ["gard", "lozere", "vaucluse"],
        "noms": {"gard": "Préfecture du Gard", "lozere": "", "vaucluse": ""},
        "courante": "", "administrateur": True}


def test_an_eloignement_without_the_choice_offers_nothing_to_choose():
    client = api.Client(ScriptedRelay((404, {}, {"detail": "Not Found"})))
    assert client.prefectures()["prefectures"] == []


# -- session ---------------------------------------------------------------------------

def test_the_choice_survives_a_restart_and_goes_with_every_call(tmp_path):
    sess, _ = _session(tmp_path)
    sess.choose_prefecture("lozere")
    again, relay = _session(tmp_path, (200, {}, {"items": []}))
    again.client.modeles()
    assert again.prefecture == "lozere"
    assert relay.calls[0]["headers"]["X-Agent-Prefecture"] == "lozere"


def test_a_choice_no_longer_granted_is_forgotten(tmp_path):
    sess, relay = _session(tmp_path, (200, {}, {**OFFER, "prefectures": [{"code": "gard"}]}))
    sess.choose_prefecture("lozere")
    offer = sess.prefectures()
    assert sess.prefecture == ""
    assert offer["choisie"] == ""
    assert "X-Agent-Prefecture" not in relay.calls[0]["headers"]


def test_the_offer_names_the_kept_choice(tmp_path):
    sess, _ = _session(tmp_path, (200, {}, OFFER))
    sess.choose_prefecture("gard")
    assert sess.prefectures()["choisie"] == "gard"


def test_a_linked_document_is_read_in_the_prefecture_of_its_folder(tmp_path):
    sess, relay = _session(tmp_path, (200, {}, {"id": 12}))
    sess.choose_prefecture("gard")
    sess.client_for("lozere").dossier("12")
    assert relay.calls[0]["headers"]["X-Agent-Prefecture"] == "lozere"
    assert sess.client_for("").prefecture == "gard"


# -- lien et file d'envoi -----------------------------------------------------------------

def test_an_act_of_a_single_prefecture_agent_carries_no_prefecture_property():
    doc = FakeLinkedDoc()
    link.write_link(doc, link.Link(dossier="12"))
    assert link.PROPERTIES["prefecture"] not in doc.props.user.values
    link.write_link(doc, link.Link(dossier="12", prefecture="lozere"))
    assert link.read_link(doc).prefecture == "lozere"


def test_a_queued_save_is_sent_in_the_prefecture_of_its_act(tmp_path):
    source = tmp_path / "acte.odt"
    source.write_bytes(b"PK-odt")
    box = outbox.Outbox(str(tmp_path / "box"))
    box.put("k", "12", "a-1", "3", "acte.odt", str(source), prefecture="lozere")
    relay = ScriptedRelay((200, {"ETag": '"4"'}, {"id": "a-1", "version": "4"}))
    [result] = outbox.send_due(box, api.Client(relay).within("gard"), now=10**10)
    assert result.state == outbox.SENT
    assert relay.calls[0]["headers"]["X-Agent-Prefecture"] == "lozere"


def test_a_save_saved_before_the_choice_existed_is_still_readable(tmp_path):
    source = tmp_path / "acte.odt"
    source.write_bytes(b"PK-odt")
    box = outbox.Outbox(str(tmp_path / "box"))
    box.put("k", "12", "a-1", "3", "acte.odt", str(source))
    assert outbox.Outbox(str(tmp_path / "box")).get("k").prefecture == ""


# -- liste « Préfecture » des dialogues -----------------------------------------------------

class _Form:
    def __init__(self, session):
        self.session = session
        self.visible = {}
        self.items = {}
        self.picked = []

    def label(self, *_args, **_kwargs):
        pass

    def listbox(self, *_args, **_kwargs):
        pass

    def show(self, name, visible):
        self.visible[name] = visible

    def set_items(self, name, lines, selected=()):
        self.items[name] = list(lines)
        self.picked = list(selected)

    def selected(self, _name):
        return self.picked


def _picker(monkeypatch, offer):
    monkeypatch.setattr(ui, "background", lambda _s, work, done: done(work(), None))
    choices = []
    session = SimpleNamespace(
        prefectures=lambda: offer, log=lambda _m: None,
        choose_prefecture=choices.append)
    form = _Form(session)
    ready = []
    picker = ui.PrefecturePicker(form, 0, 0, ready.append)
    return picker, form, ready, choices


def test_an_agent_of_one_prefecture_sees_no_list_and_goes_on(monkeypatch):
    _, form, ready, _ = _picker(monkeypatch, {"prefectures": ["vaucluse"], "noms": {},
                                                    "choisie": "vaucluse"})
    assert form.visible == {"pref_label": False, "pref": False}
    assert ready == [True]


def test_an_admin_sees_every_prefecture_and_must_choose_first(monkeypatch):
    picker, form, ready, _ = _picker(monkeypatch, {**CODES, "choisie": ""})
    assert form.items["pref"] == ["gard — Préfecture du Gard", "lozere", "vaucluse"]
    assert form.visible["pref"] is True
    assert ready == [False]
    assert picker.missing() is True


def test_the_kept_choice_is_preselected(monkeypatch):
    _, form, ready, _ = _picker(monkeypatch, {**CODES, "choisie": "lozere"})
    assert form.picked == [1]
    assert ready == [True]


def test_choosing_a_prefecture_keeps_it_and_reloads(monkeypatch):
    picker, form, ready, choices = _picker(monkeypatch, {**CODES, "choisie": ""})
    form.picked = [2]
    picker.changed()
    assert choices == ["vaucluse"]
    assert ready == [False, True]


def test_an_unreadable_offer_lets_eloignement_decide(monkeypatch):
    monkeypatch.setattr(ui, "background", lambda _s, work, done: done(None, OSError("relais")))
    ready = []
    session = SimpleNamespace(prefectures=lambda: None, log=lambda _m: None)
    ui.PrefecturePicker(_Form(session), 0, 0, ready.append)
    assert ready == [True]

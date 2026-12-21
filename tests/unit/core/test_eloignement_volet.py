"""Onglet « Éloignement » du volet latéral : le parcours d'un nouvel acte
(dossier, puis modèle proposé d'après la mesure envisagée, puis création), et
la présence de l'onglet selon l'interrupteur."""

from types import SimpleNamespace

from tests.stubs import uno_stubs

uno_stubs.install()

from src.mirai.core.tool_calls import ToolResult
from src.mirai.ui import eloignement as ui
from src.mirai.ui import eloignement_deck as deck
from src.mirai.ui import eloignement_volet as volet

OQTF = {"id": "m1", "nom": "OQTF sans délai", "chemin": "Éloignement", "natures": ["OQTF"]}
CRA = {"id": "m2", "nom": "Placement en rétention", "chemin": "Rétention",
       "natures": ["PLACEMENT_CRA"]}
COURRIER = {"id": "m3", "nom": "Courrier libre", "chemin": "Divers", "natures": []}
CATALOGUE = [OQTF, CRA, COURRIER]
DUPONT = {"id": 7, "identite": {"nom": "Dupont", "prenom": "Ana"},
          "mesure_envisagee": "OQTF", "statut": "en_instruction"}


# -- mesure envisagée → modèles ----------------------------------------------------------

def test_a_measure_is_recognised_by_its_code_or_by_its_usual_names():
    assert volet.natures_of("OQTF") == {"OQTF"}
    assert volet.natures_of("placement_cra") == {"PLACEMENT_CRA"}
    assert volet.natures_of("Placement en rétention administrative") == {"PLACEMENT_CRA"}
    assert volet.natures_of("Assignation à résidence") == {"AAR"}
    assert volet.natures_of("IRTF de deux ans") == {"RETURN_BAN"}


def test_a_measure_can_name_several_acts():
    assert volet.natures_of("OQTF avec IRTF") == {"OQTF", "RETURN_BAN"}


def test_an_unknown_or_missing_measure_names_nothing():
    assert volet.natures_of("") == set()
    assert volet.natures_of("à définir") == set()
    assert volet.natures_of("sacrament") == set()      # « cra » n'est pas un mot ici


def test_only_the_models_of_the_measure_are_proposed():
    assert volet.proposed(CATALOGUE, "OQTF") == [OQTF]
    assert volet.proposed(CATALOGUE, "à définir") == []
    assert volet.proposed(CATALOGUE, "Assignation à résidence") == []


def test_the_filter_ignores_case_and_accents_and_wants_every_word():
    assert volet.filtered(CATALOGUE, "retention") == [CRA]
    assert volet.filtered(CATALOGUE, "ELOIGNEMENT oqtf") == [OQTF]
    assert volet.filtered(CATALOGUE, "") == CATALOGUE
    assert volet.filtered(CATALOGUE, "oqtf retention") == []


def test_a_dossier_line_is_short_enough_for_the_panel():
    dossier = {**DUPONT, "identite": {"nom": "Dupont", "prenom": "Ana",
                                      "date_naissance": "1990-04-12"}}
    assert volet.dossier_line(dossier) == "DUPONT Ana · 12/04/1990 · OQTF · n° 7"
    assert volet.dossier_line({"id": 3}) == "identité non renseignée · n° 3"


# -- parcours d'un nouvel acte -------------------------------------------------------------

class _Form:
    """Les contrôles du volet, sans fenêtre : ce qui est écrit, montré, choisi."""

    def __init__(self, session):
        self.session = session
        self.labels, self.visible, self.items = {}, {}, {}
        self.picked, self.texts, self.clicks = {}, {}, {}

    def label(self, name, text, *_args, **_kwargs):
        self.labels[name] = text

    def set_label(self, name, text, _tone=None):
        self.labels[name] = text

    def edit(self, name, *_args, **_kwargs):
        self.texts.setdefault(name, "")

    def on_typing(self, name, on_change):
        self.clicks["typing:" + name] = on_change

    def text(self, name):
        return self.texts.get(name, "")

    def listbox(self, name, *_args, on_select=None, **_kwargs):
        self.items[name] = []

    def set_items(self, name, lines, selected=()):
        self.items[name] = list(lines)
        self.picked[name] = list(selected)

    def selected(self, name):
        return self.picked.get(name, [])

    def button(self, name, text, _x, _y, _w, _h, on_click, primary=False):
        self.labels[name] = text
        self.clicks[name] = on_click

    def link(self, name, text, _x, _y, _w, _h, on_click):
        self.labels[name] = text
        self.clicks[name] = on_click

    def show(self, name, visible):
        self.visible[name] = bool(visible)


class _Ui:
    def __init__(self):
        self.generated, self.filled, self.reconnected = [], [], []

    def generate(self, model, modele, dossier, chosen=None):
        self.generated.append((model, modele["id"], dossier["id"], chosen))

    def fill_from(self, model, dossier):
        self.filled.append((model, dossier["id"]))

    def reconnect(self, model=None):
        self.reconnected.append(model)


def _result(**data):
    return ToolResult("", True, "", data=data)


def _new_act(monkeypatch, dossiers=(DUPONT,), catalogue=CATALOGUE, read=None,
             offer=None, signed_out=False, recents=()):
    """Un parcours ouvert sur un document vierge, Éloignement répondant aussitôt."""
    monkeypatch.setattr(ui, "background", lambda _s, work, done: done(work(), None))
    monkeypatch.setattr(volet.fill, "find_placeholders", lambda _doc: [])
    session = SimpleNamespace(
        prefectures=lambda: offer or {"prefectures": ["gard"]}, log=lambda _m: None,
        choose_prefecture=lambda _p: None,
        session_line=lambda _m=None: ("Session MirAI expirée", "error", signed_out))
    calls = []

    def tool(name, args, then):
        calls.append((name, args))
        if name == "eloignement_lister_modeles":
            then(_result(modeles=list(catalogue)))
        elif name == "eloignement_rechercher_dossier":
            then(_result(dossiers=list(dossiers)))
        elif name == "eloignement_lire_dossier":
            then(_result(dossier=read or {}))
        elif name == "eloignement_dossiers_recents":
            then(recents if isinstance(recents, ToolResult) else _result(dossiers=list(recents)))

    form, fake_ui = _Form(session), _Ui()
    act = volet.NewAct(form, fake_ui, "doc", tool)
    return act, form, fake_ui, calls


def _pick_dossier(act, form, index=0):
    form.texts["q"] = "dupont"
    act.search()
    form.picked["dossiers"] = [index]
    act.dossier_picked()


def test_the_panel_opens_on_the_whole_catalogue_and_asks_for_a_dossier(monkeypatch):
    _, form, _, calls = _new_act(monkeypatch)
    assert calls[0] == ("eloignement_lister_modeles", {"q": ""})
    assert len(form.items["modeles"]) == 3
    assert form.labels["header"] == volet.NO_DOSSIER
    assert form.visible["scope"] is False


def test_choosing_a_dossier_proposes_the_models_of_its_measure(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    _pick_dossier(act, form)
    assert form.items["modeles"] == ["Éloignement › OQTF sans délai"]
    assert form.picked["modeles"] == [0]             # seul proposé : déjà choisi
    assert "OQTF" in form.labels["m_hint"]
    assert "Mesure envisagée : OQTF" in form.labels["header"]
    assert form.visible["scope"] is True


def test_every_model_stays_one_click_away(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    _pick_dossier(act, form)
    act.toggle_scope()
    assert len(form.items["modeles"]) == 3
    assert form.labels["scope"] == volet.ONLY_PROPOSED
    act.toggle_scope()
    assert len(form.items["modeles"]) == 1


def test_a_measure_no_model_answers_shows_every_model_and_says_so(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": "AAR"}])
    _pick_dossier(act, form)
    assert len(form.items["modeles"]) == 3
    assert "AAR" in form.labels["m_hint"]
    assert form.visible["scope"] is False


def test_the_measure_read_from_the_full_dossier_counts(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}],
                               read={"mesure_envisagee": "Placement en CRA"})
    _pick_dossier(act, form)
    assert form.items["modeles"] == ["Rétention › Placement en rétention"]


def test_typing_narrows_the_list_shown(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    form.texts["filter"] = "courrier"
    form.clicks["typing:filter"]()
    assert form.items["modeles"] == ["Divers › Courrier libre"]


def test_creating_sends_the_chosen_dossier_and_model(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch)
    _pick_dossier(act, form)
    act.create()
    assert fake_ui.generated == [("doc", "m1", 7, {})]


def test_creating_without_a_dossier_or_a_model_says_what_is_missing(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch)
    act.create()
    assert form.labels["status"] == volet.PICK_DOSSIER
    _pick_dossier(act, form)
    act.toggle_scope()                                # trois modèles, aucun choisi
    act.create()
    assert form.labels["status"] == volet.PICK_MODELE
    assert fake_ui.generated == []


def test_an_archived_dossier_cannot_receive_an_act(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch,
                                     dossiers=[{**DUPONT, "statut_detaille": "archive"}])
    _pick_dossier(act, form)
    act.create()
    assert form.labels["status"] == ui.ARCHIVED
    assert fake_ui.generated == []


def test_selecting_the_dossier_already_shown_reads_nothing_again(monkeypatch):
    act, form, _, calls = _new_act(monkeypatch)
    _pick_dossier(act, form)
    act.dossier_picked()
    assert [name for name, _ in calls].count("eloignement_lire_dossier") == 1


def test_a_new_search_forgets_the_dossier_chosen_before(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch)
    _pick_dossier(act, form)
    act.search()
    act.create()
    assert form.labels["status"] == volet.PICK_DOSSIER
    assert len(form.items["modeles"]) == 3


def _slow_act(monkeypatch):
    """Un parcours dont Éloignement répond quand le test le décide : `answer(i, …)`
    rend la réponse de la i-ième demande restée en attente."""
    act, form, fake_ui, _ = _new_act(monkeypatch)
    waiting = []
    act.tool = lambda name, args, then: waiting.append((name, args, then))

    def answer(index, **data):
        waiting.pop(index)[2](_result(**data))

    return act, form, waiting, answer


def test_an_older_search_answering_late_does_not_replace_the_newer_one(monkeypatch):
    martin = {**DUPONT, "id": 9, "identite": {"nom": "Martin", "prenom": "Léa"}}
    act, form, _, answer = _slow_act(monkeypatch)
    form.texts["q"] = "dupont"
    act.search()
    form.texts["q"] = "martin"
    act.search()
    answer(1, dossiers=[martin])
    answer(0, dossiers=[DUPONT])
    assert form.items["dossiers"] == [volet.dossier_line(martin)]


def test_the_dossiers_of_the_prefecture_just_left_are_not_listed(monkeypatch):
    act, form, waiting, answer = _slow_act(monkeypatch)
    form.texts["q"] = "dupont"
    act.search()
    act._prefecture("lozere")                 # le choix que rend le sélecteur
    answer(0, dossiers=[DUPONT])
    assert form.items["dossiers"] == []
    assert [name for name, _, _ in waiting] == ["eloignement_lister_modeles",
                                                "eloignement_dossiers_recents"]


def test_a_dossier_read_late_does_not_come_back_over_a_new_search(monkeypatch):
    act, form, _, answer = _slow_act(monkeypatch)
    form.texts["q"] = "dupont"
    act.search()
    answer(0, dossiers=[DUPONT])
    form.picked["dossiers"] = [0]
    act.dossier_picked()
    act.search()
    answer(1, dossiers=[DUPONT])
    form.picked["dossiers"] = [0]             # même ligne, mais plus rien n'est choisi
    answer(0, dossier={"mesure_envisagee": "Placement en CRA"})
    assert form.labels["header"].startswith(volet.NO_DOSSIER)


def test_an_answer_arriving_after_the_content_left_the_tab_writes_nothing(monkeypatch):
    act, form, _, answer = _slow_act(monkeypatch)
    form.texts["q"] = "dupont"
    act.search()
    act.close()
    answer(0, dossiers=[DUPONT])
    assert form.items["dossiers"] == []


def test_a_linked_document_has_one_panel_even_if_it_already_had_one(monkeypatch):
    closed = []

    class _Panel:
        def __init__(self, owner, model, form=None):
            self.owner, self.doc = owner, model

        def close(self):
            closed.append(self)
            self.owner.panels.clear()

    monkeypatch.setattr(ui, "Panel", _Panel)
    controller = ui.EloignementUI(SimpleNamespace())
    monkeypatch.setattr(controller, "load_context", lambda _model: None)
    first = controller.embed_panel("doc", "form")
    second = controller.embed_panel("doc", "form")
    assert closed == [first]
    assert list(controller.panels.values()) == [second]


# -- dossiers récents ------------------------------------------------------------------------

SIGNED = {"id": 4, "identite": {"nom": "Benali", "prenom": "Sam"}, "statut_detaille": "signe"}
MINE = {**DUPONT, "statut_detaille": "en_instruction", "traite_par_agent": True}


def test_a_line_starts_with_the_sign_of_the_status_and_marks_the_agent_s_dossiers():
    assert volet.dossier_line(SIGNED) == "✓ BENALI Sam · n° 4"
    assert volet.dossier_line(MINE) == "● ★ DUPONT Ana · OQTF · n° 7"
    assert volet.dossier_line({"id": 3, "statut_detaille": "inconnu"}) == (
        "identité non renseignée · n° 3")


def test_every_sign_a_listed_dossier_can_show_is_explained_under_the_list(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "statut_detaille": "brouillon"}])
    form.texts["q"] = "dupont"
    act.search()
    assert form.items["dossiers"][0].startswith("□ ")
    for statut in ("brouillon", "en_construction", "en_instruction", "signe"):
        assert volet.STATUS_SIGNS[statut] in form.labels["header"]


def test_the_tab_opens_on_the_recent_dossiers_without_any_search(monkeypatch):
    _, form, _, calls = _new_act(monkeypatch, recents=[MINE, SIGNED])
    assert ("eloignement_dossiers_recents", {}) in calls
    assert form.items["dossiers"] == [volet.dossier_line(MINE), volet.dossier_line(SIGNED)]
    assert volet.LEGEND in form.labels["header"]


def test_a_recent_dossier_is_chosen_like_a_found_one(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch, recents=[MINE])
    form.picked["dossiers"] = [0]
    act.dossier_picked()
    act.create()
    assert fake_ui.generated == [("doc", "m1", 7, {})]


def test_searching_nothing_brings_the_recent_dossiers_back(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, recents=[SIGNED])
    form.texts["q"] = "dupont"
    act.search()
    assert form.items["dossiers"] == [volet.dossier_line(DUPONT)]
    form.texts["q"] = ""
    act.search()
    assert form.items["dossiers"] == [volet.dossier_line(SIGNED)]


def test_recent_dossiers_answering_after_a_search_do_not_replace_its_result(monkeypatch):
    act, form, waiting, answer = _slow_act(monkeypatch)
    act.show_recents()
    form.texts["q"] = "dupont"
    act.search()
    answer(1, dossiers=[DUPONT])
    answer(0, dossiers=[SIGNED])
    assert form.items["dossiers"] == [volet.dossier_line(DUPONT)]


def test_recent_dossiers_that_cannot_be_read_leave_the_tab_as_it_was(monkeypatch):
    failed = ToolResult("", False, "", error="Session MirAI expirée")
    _, form, _, _ = _new_act(monkeypatch, recents=failed)
    assert form.items["dossiers"] == []
    assert form.labels["header"] == volet.NO_DOSSIER
    assert form.labels["status"] == ""


def test_an_agent_of_several_prefectures_chooses_before_anything_loads(monkeypatch):
    offer = {"prefectures": ["gard", "lozere"], "noms": {}, "choisie": ""}
    act, form, _, calls = _new_act(monkeypatch, offer=offer)
    assert calls == []
    assert form.labels["status"] == ui.CHOOSE_PREFECTURE
    form.texts["q"] = "dupont"
    act.search()
    assert calls == []
    form.picked["pref"] = [1]
    act.picker.changed()
    assert calls == [("eloignement_lister_modeles", {"q": ""}),
                     ("eloignement_dossiers_recents", {})]


def test_filling_is_offered_only_to_a_document_with_placeholders(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch)
    assert form.visible["fill"] is False
    monkeypatch.setattr(volet.fill, "find_placeholders", lambda _doc: ["nom"])
    act.render()
    assert form.visible["fill"] is True
    _pick_dossier(act, form)
    act.fill_document()
    assert fake_ui.filled == [("doc", 7)]


def test_a_lost_session_offers_to_reconnect_in_the_panel(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch, signed_out=True)
    assert form.visible["reconnect"] is True
    assert form.labels["session"] == "Session MirAI expirée"
    act.reconnect()
    assert fake_ui.reconnected == ["doc"]


def test_a_live_session_takes_no_room_in_the_panel(monkeypatch):
    _, form, _, _ = _new_act(monkeypatch)
    assert form.visible["reconnect"] is False
    assert form.labels["session"] == ""


# -- présence et ouverture de l'onglet ------------------------------------------------------

class _Access:
    def __init__(self, store, path):
        self.store, self.path = store, path

    def getPropertyValue(self, _name):
        return self.store.get(self.path, ())

    def commitChanges(self):
        self.store["commits"] = self.store.get("commits", 0) + 1


def _config(monkeypatch):
    """Une configuration LibreOffice en mémoire, où l'onglet n'a aucun contexte."""
    store = {}

    class Provider:
        def createInstanceWithArguments(self, _service, args):
            return _Access(store, args[0].Value)

    def invoke(access, _method, args):
        access.store[access.path] = tuple(args[1].value)

    monkeypatch.setattr(deck, "PropertyValue", lambda: SimpleNamespace(Name="", Value=""))
    monkeypatch.setattr(deck.uno, "invoke", invoke, raising=False)
    monkeypatch.setattr(deck.uno, "Any", lambda _t, value: SimpleNamespace(value=value),
                        raising=False)
    monkeypatch.setattr(deck, "_written", [None])
    manager = SimpleNamespace(createInstanceWithContext=lambda _s, _c: Provider())
    shell = SimpleNamespace(uno_ctx=SimpleNamespace(getServiceManager=lambda: manager))
    return shell, store


def _contexts(store):
    return {path.rsplit("/", 1)[-1]: value for path, value in store.items() if "/" in path}


def test_the_tab_appears_when_eloignement_is_switched_on(monkeypatch):
    shell, store = _config(monkeypatch)
    assert deck.sync_deck(shell, True) is True
    assert _contexts(store) == {deck.DECK: deck.VISIBLE, deck.PANEL: deck.VISIBLE}


def test_the_tab_goes_away_when_eloignement_is_switched_off(monkeypatch):
    shell, store = _config(monkeypatch)
    deck.sync_deck(shell, True)
    deck.sync_deck(shell, False)
    assert _contexts(store) == {deck.DECK: (), deck.PANEL: ()}


def test_the_configuration_is_written_once_per_switch(monkeypatch):
    shell, store = _config(monkeypatch)
    deck.sync_deck(shell, True)
    assert deck.sync_deck(shell, True) is False
    assert store["commits"] == 2                      # l'onglet et son panneau, une fois


class _Decks:
    def __init__(self, names, active=False):
        self.names, self.active, self.activated = names, active, []

    def hasByName(self, name):
        return name in self.names

    def getByName(self, name):
        return SimpleNamespace(isActive=lambda: self.active,
                               activate=lambda _b: self.activated.append(name))


def _window(names, active=False):
    decks = _Decks(names, active)
    shown = []
    sidebar = SimpleNamespace(getDecks=lambda: decks, setVisible=shown.append)
    model = SimpleNamespace(
        getCurrentController=lambda: SimpleNamespace(getSidebar=lambda: sidebar))
    return model, decks, shown


def test_opening_shows_the_tab_and_brings_its_content_up_to_date(monkeypatch):
    model, decks, shown = _window([deck.DECK])
    rebuilt = []
    monkeypatch.setattr(deck, "volets", [SimpleNamespace(
        doc=model, rebuild=lambda: rebuilt.append(True))])
    assert deck.show_deck(model) is True
    assert (shown, decks.activated, rebuilt) == ([True], [deck.DECK], [True])


def test_a_tab_already_open_stays_open(monkeypatch):
    """LibreOffice referme un onglet qu'on active alors qu'il est ouvert."""
    model, decks, _ = _window([deck.DECK], active=True)
    monkeypatch.setattr(deck, "volets", [])
    assert deck.show_deck(model) is True
    assert decks.activated == []


def test_a_window_without_the_tab_keeps_the_dialogs(monkeypatch):
    model, decks, shown = _window([])
    assert deck.show_deck(model) is False
    assert (shown, decks.activated) == ([], [])
    assert deck.show_deck(SimpleNamespace()) is False     # ni contrôleur ni volet latéral

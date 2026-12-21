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
        self.picked, self.texts, self.clicks, self.places = {}, {}, {}, {}
        self.rows = {}              # hauteur de ligne que rendrait la mesure, par liste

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
        self.clicks["select:" + name] = on_select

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

    def place(self, name, x, y, w, h):
        self.places[name] = (x, y, w, h)

    def row_height(self, name):
        return self.rows.get(name) if self.items.get(name) else None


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
             offer=None, signed_out=False, recents=(), saved=None):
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
        elif name == "eloignement_changer_mesure":
            then(saved or _result(dossier={"id": int(args["dossier"]),
                                           "mesure_envisagee": args["mesure"]}))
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
    assert form.items["modeles"] == ["☑ Éloignement › OQTF sans délai"]   # seul proposé : coché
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
    assert form.items["modeles"] == ["☑ Rétention › Placement en rétention"]


# -- changer la mesure envisagée ---------------------------------------------------------

def _pick_measure(act, form, text):
    form.picked["mesure"] = [form.items["mesure"].index(text)]
    act.measure_picked()


def test_every_measure_offered_names_exactly_one_kind_of_act():
    for mesure in volet.MESURES:
        assert len(volet.natures_of(mesure)) == 1, mesure


def test_the_measure_list_stays_hidden_until_a_dossier_is_chosen(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    assert form.visible["mesure"] is False
    _pick_dossier(act, form)
    assert form.visible["mesure"] is True and form.visible["mesure_label"] is True
    form.texts["q"] = "martin"
    act.search()
    assert form.visible["mesure"] is False


def test_the_measure_of_the_chosen_dossier_is_the_one_selected(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": "placement en cra"}])
    _pick_dossier(act, form)
    assert form.items["mesure"] == list(volet.MESURES)
    assert form.picked["mesure"] == [volet.MESURES.index("Placement en CRA")]


def test_a_measure_written_in_the_agent_s_own_words_is_offered_as_it_is(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": "OQTF sans délai"}])
    _pick_dossier(act, form)
    assert form.items["mesure"] == ["OQTF sans délai"] + list(volet.MESURES)
    assert form.picked["mesure"] == [0]


def test_a_dossier_without_a_measure_offers_the_list_with_nothing_selected(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    assert form.items["mesure"] == list(volet.MESURES) and form.picked["mesure"] == []


def test_choosing_another_measure_writes_it_in_the_dossier_and_proposes_its_models(monkeypatch):
    act, form, _, calls = _new_act(monkeypatch)
    _pick_dossier(act, form)
    _pick_measure(act, form, "Placement en CRA")
    assert calls[-1] == ("eloignement_changer_mesure", {"dossier": "7", "mesure": "Placement en CRA"})
    assert form.items["modeles"] == ["☑ Rétention › Placement en rétention"]
    assert "Mesure envisagée : Placement en CRA" in form.labels["header"]
    assert "Placement en CRA" in form.items["dossiers"][0]
    assert form.picked["dossiers"] == [0]            # le dossier reste choisi dans la liste
    assert "enregistrée" in form.labels["status"]


def test_the_measure_eloignement_kept_is_the_one_shown_when_it_is_not_the_one_asked(monkeypatch):
    kept = _result(dossier={"id": 7, "mesure_envisagee": "OQTF"})
    act, form, _, _ = _new_act(monkeypatch, saved=kept)
    _pick_dossier(act, form)
    _pick_measure(act, form, "Placement en CRA")
    assert form.picked["mesure"] == [volet.MESURES.index("OQTF")]
    assert "enregistrée" not in form.labels["status"] and "OQTF" in form.labels["status"]


def test_choosing_the_measure_the_dossier_already_has_writes_nothing(monkeypatch):
    act, form, _, calls = _new_act(monkeypatch)
    _pick_dossier(act, form)
    before = len(calls)
    _pick_measure(act, form, "OQTF")
    assert len(calls) == before


def test_a_measure_eloignement_refuses_leaves_the_dossier_as_it_was_and_says_why(monkeypatch):
    refusal = ToolResult("", False, "", error="Ce dossier est archivé")
    act, form, _, _ = _new_act(monkeypatch, saved=refusal)
    _pick_dossier(act, form)
    _pick_measure(act, form, "Placement en CRA")
    assert form.picked["mesure"] == [volet.MESURES.index("OQTF")]
    assert "Mesure envisagée : OQTF" in form.labels["header"]
    assert "Ce dossier est archivé" in form.labels["status"]


def test_showing_a_dossier_writes_nothing_even_if_the_list_echoes_its_selection(monkeypatch):
    for written in ("OQTF", "placement en cra", "Assignation a residence", "OQTF sans délai", ""):
        act, form, _, calls = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": written}])
        _pick_dossier(act, form)
        act.measure_picked()             # ce que fait l'écouteur quand le code pose la sélection
        assert "eloignement_changer_mesure" not in [name for name, _ in calls], written


def test_models_stay_ticked_when_the_new_measure_names_the_same_act(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": "OQTF sans délai"}])
    _pick_dossier(act, form)
    act.toggle_scope()
    _click_modele(form, 2)
    _pick_measure(act, form, "OQTF")
    assert act.checked == ["m1", "m3"]


def _measure_being_saved(monkeypatch):
    """Dossier choisi, « Placement en CRA » demandé, Éloignement n'a pas encore répondu."""
    act, form, waiting, answer = _slow_act(monkeypatch)
    form.texts["q"] = "dupont"
    act.search()
    answer(0, dossiers=[DUPONT])
    form.picked["dossiers"] = [0]
    act.dossier_picked()
    _pick_measure(act, form, "Placement en CRA")
    return act, form, waiting, answer


def test_a_second_choice_waits_for_the_first_measure_to_be_saved(monkeypatch):
    act, form, waiting, _ = _measure_being_saved(monkeypatch)
    _pick_measure(act, form, "Assignation à résidence")
    assert [args["mesure"] for name, args, _ in waiting
            if name == "eloignement_changer_mesure"] == ["Placement en CRA"]


def test_the_dossier_read_before_the_change_does_not_bring_the_old_measure_back(monkeypatch):
    act, form, waiting, answer = _measure_being_saved(monkeypatch)
    names = [name for name, _, _ in waiting]
    answer(names.index("eloignement_changer_mesure"),
           dossier={"id": 7, "mesure_envisagee": "Placement en CRA"})
    answer([name for name, _, _ in waiting].index("eloignement_lire_dossier"),
           dossier={"id": 7, "mesure_envisagee": "OQTF"})
    assert "Mesure envisagée : Placement en CRA" in form.labels["header"]
    assert form.picked["mesure"] == [volet.MESURES.index("Placement en CRA")]


def test_a_measure_saved_after_another_dossier_was_chosen_does_not_change_the_one_shown(monkeypatch):
    martin = {"id": 9, "identite": {"nom": "Martin", "prenom": "Léa"}, "mesure_envisagee": "AAR"}
    act, form, _, _ = _new_act(monkeypatch, dossiers=[DUPONT, martin])
    _pick_dossier(act, form, 1)
    act._measure_saved(_result(dossier={"id": 7, "mesure_envisagee": "Placement en CRA"}), 7,
                       "Placement en CRA")
    assert "MARTIN" in form.labels["header"] and "AAR" in form.labels["header"]
    assert "Placement en CRA" in form.items["dossiers"][0]      # sa ligne, elle, est à jour


def test_typing_narrows_the_list_shown(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    form.texts["filter"] = "courrier"
    form.clicks["typing:filter"]()
    assert form.items["modeles"] == ["☐ Divers › Courrier libre"]


def test_creating_sends_the_chosen_dossier_and_model(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch)
    _pick_dossier(act, form)
    act.create()
    assert fake_ui.generated == [("doc", "m1", 7, {})]


def test_creating_without_a_dossier_or_a_model_says_what_is_missing(monkeypatch):
    act, form, fake_ui, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    act.create()
    assert form.labels["status"] == volet.PICK_DOSSIER
    _pick_dossier(act, form)                          # trois modèles, aucun coché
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


# -- plusieurs actes d'un geste ----------------------------------------------------------------

def _click_modele(form, index):
    form.picked["modeles"] = [index]
    form.clicks["select:modeles"]()


def _lots(monkeypatch, answers=None):
    """Les lots lancés, et Éloignement qui répond à chaque demande d'acte :
    `answers` donne l'erreur d'un modèle, les autres réussissent."""
    answers, asked, said = answers or {}, [], []
    monkeypatch.setattr(ui, "Progress", lambda _s, _text: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(ui, "message", lambda _s, _title, text: said.append(text))
    monkeypatch.setattr(ui, "offer_reconnect", lambda _s, _error: False)

    def call_tool(_session, _model, name, args, then):
        asked.append((name, args["dossier"], args["modele"], args.get("options")))
        error = answers.get(args["modele"])
        then(ToolResult("", False, "", error=error) if error else _result())

    monkeypatch.setattr(ui, "call_tool", call_tool)
    return asked, said


def test_a_click_on_a_model_ticks_it_and_a_second_click_unticks_it(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    _click_modele(form, 1)
    assert form.items["modeles"][1].startswith("☑ ")
    assert form.picked["modeles"] == []               # plus de ligne choisie après le clic
    _click_modele(form, 1)
    assert form.items["modeles"][1].startswith("☐ ")


def test_the_button_says_how_many_acts_it_will_create(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    assert form.labels["create"] == volet.CREATE_ONE
    _click_modele(form, 0)
    _click_modele(form, 2)
    assert form.labels["create"] == "③ Créer les 2 actes"


def test_a_ticked_model_stays_ticked_when_the_filter_hides_it(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    _click_modele(form, 0)
    form.texts["filter"] = "courrier"
    form.clicks["typing:filter"]()
    _click_modele(form, 0)
    assert form.labels["create"] == "③ Créer les 2 actes"


def test_every_ticked_model_becomes_an_act_of_the_dossier_in_one_go(monkeypatch):
    asked, said = _lots(monkeypatch)
    act, form, fake_ui, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 2)
    _click_modele(form, 0)
    act.create()
    assert asked == [("eloignement_generer_acte", "7", "m3", None),
                     ("eloignement_generer_acte", "7", "m1", None)]
    assert form.labels["status"] == "2 acte(s) créé(s) et rattaché(s) au dossier n° 7."
    assert said == [] and fake_ui.generated == []
    assert form.labels["create"] == volet.CREATE_ONE  # plus rien de coché


def test_an_act_that_fails_does_not_stop_the_others_and_is_named(monkeypatch):
    asked, said = _lots(monkeypatch, answers={"m1": "mesure incompatible"})
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 0)
    _click_modele(form, 1)
    act.create()
    assert [modele for _, _, modele, _ in asked] == ["m1", "m2"]
    assert form.labels["status"].startswith("1 acte(s) créé(s)")
    assert "Éloignement › OQTF sans délai : mesure incompatible" in said[0]


def test_the_options_of_each_ticked_model_are_asked_before_anything_is_created(monkeypatch):
    asked, _ = _lots(monkeypatch)
    with_options = [{**OQTF, "options_requises": [{"option": "delai", "champ": "mesure.delai"}]},
                    CRA]
    answers = iter([{"mesure": {"delai": "30"}}])
    monkeypatch.setattr(ui, "OptionsDialog",
                        lambda _s, _m, _w: SimpleNamespace(run=lambda: next(answers)))
    act, form, _, _ = _new_act(monkeypatch, catalogue=with_options,
                               dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 0)
    _click_modele(form, 1)
    act.create()
    assert [options for _, _, _, options in asked] == [{"mesure": {"delai": "30"}}, None]


def test_giving_up_the_options_of_one_model_creates_nothing(monkeypatch):
    asked, _ = _lots(monkeypatch)
    with_options = [{**OQTF, "options_requises": [{"option": "delai", "champ": "mesure.delai"}]},
                    CRA]
    monkeypatch.setattr(ui, "OptionsDialog",
                        lambda _s, _m, _w: SimpleNamespace(run=lambda: None))
    act, form, _, _ = _new_act(monkeypatch, catalogue=with_options,
                               dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 1)
    _click_modele(form, 0)
    act.create()
    assert asked == []


def test_a_session_found_again_asks_the_same_act_once_more(monkeypatch):
    asked, said = _lots(monkeypatch, answers={"m1": "Session MirAI expirée"})
    seen = []

    def reconnect(_session, error):
        seen.append(error)
        return len(seen) == 1                         # reconnecté une fois, puis plus proposé

    monkeypatch.setattr(ui, "offer_reconnect", reconnect)
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 0)
    _click_modele(form, 1)
    act.create()
    assert [modele for _, _, modele, _ in asked] == ["m1", "m1", "m2"]
    assert len(said) == 1


def test_a_session_lost_again_on_the_same_act_fails_it_instead_of_asking_forever(monkeypatch):
    asked, said = _lots(monkeypatch, answers={"m1": "Session MirAI expirée"})
    monkeypatch.setattr(ui, "offer_reconnect", lambda _s, _error: True)
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 0)
    _click_modele(form, 1)
    act.create()
    assert [modele for _, _, modele, _ in asked] == ["m1", "m1", "m2"]
    assert form.labels["status"] == (
        "1 acte(s) créé(s) et rattaché(s) au dossier n° 7, 1 non créé(s).")


def _pending_lot(monkeypatch):
    """Un lot de deux actes dont Éloignement n'a pas encore répondu au premier."""
    asked, said = _lots(monkeypatch)
    waiting = []
    monkeypatch.setattr(ui, "call_tool", lambda _s, _m, _name, args, then: (
        asked.append(args["modele"]), waiting.append(then)))
    act, form, _, _ = _new_act(monkeypatch, dossiers=[{**DUPONT, "mesure_envisagee": ""},
                                                      {**DUPONT, "id": 8, "mesure_envisagee": ""}])
    _pick_dossier(act, form)
    _click_modele(form, 0)
    _click_modele(form, 1)
    act.create()
    return act, form, asked, said, waiting


def test_asking_again_while_acts_are_being_created_creates_none_twice(monkeypatch):
    act, form, asked, _, waiting = _pending_lot(monkeypatch)
    act.create()
    waiting.pop(0)(_result())
    waiting.pop(0)(_result())
    assert asked == ["m1", "m2"]
    act.create()                                      # le lot fini, plus rien n'est coché
    assert form.labels["status"] == volet.PICK_MODELE


def test_ticks_made_for_another_dossier_meanwhile_survive_the_end_of_the_lot(monkeypatch):
    act, form, _, _, waiting = _pending_lot(monkeypatch)
    form.picked["dossiers"] = [1]
    act.dossier_picked()
    _click_modele(form, 2)
    waiting.pop(0)(_result())
    waiting.pop(0)(_result())
    assert form.items["modeles"][2].startswith("☑ ")
    assert "dossier n° 7" in form.labels["status"]


def test_the_report_is_shown_in_a_box_when_the_tab_was_closed_meanwhile(monkeypatch):
    act, _, _, said, waiting = _pending_lot(monkeypatch)
    act.close()
    waiting.pop(0)(_result())
    waiting.pop(0)(_result())
    assert said == ["2 acte(s) créé(s) et rattaché(s) au dossier n° 7."]


def test_ticks_survive_the_full_reading_of_the_dossier_just_chosen(monkeypatch):
    act, form, waiting, answer = _slow_act(monkeypatch)
    act.catalogue = list(CATALOGUE)
    form.texts["q"] = "dupont"
    act.search()
    answer(0, dossiers=[{**DUPONT, "mesure_envisagee": ""}])
    form.picked["dossiers"] = [0]
    act.dossier_picked()
    _click_modele(form, 1)
    _click_modele(form, 2)
    form.picked["dossiers"] = [0]
    answer(0, dossier={"mesure_envisagee": "OQTF"})
    assert act.checked == ["m2", "m3"]


# -- taille de l'onglet -----------------------------------------------------------------------

def _bottom(place):
    return place[1] + place[3]


def test_at_its_smallest_the_tab_keeps_the_sizes_it_was_drawn_with():
    at = volet.layout(volet.WIDTH, volet.BASE_HEIGHT)
    assert at["dossiers"] == (16, 116, 298, 92)
    assert _bottom(at["reconnect"]) < volet.BASE_HEIGHT
    assert volet.layout(200, 300) == at              # jamais plus petit que le minimum


def test_a_taller_tab_gives_its_extra_height_to_the_two_lists():
    small, tall = volet.layout(330, volet.BASE_HEIGHT), volet.layout(330, volet.BASE_HEIGHT + 200)
    assert tall["dossiers"][3] == small["dossiers"][3] + 100
    assert tall["modeles"][3] == small["modeles"][3] + 100
    assert tall["create"][3] == small["create"][3]
    assert _bottom(tall["reconnect"]) == _bottom(small["reconnect"]) + 200


def test_no_control_overlaps_the_one_below_whatever_the_height():
    order = ["d_title", "d_hint", "q", "dossiers", "grow", "header", "mesure", "m_title", "m_hint",
             "filter", "modeles", "scope", "status", "create", "fill", "session", "reconnect"]
    for height in (volet.BASE_HEIGHT, 901, 1400):
        for grow in (None, -500, 0, 37, 5000):
            at = volet.layout(330, height, grow)
            for above, below in zip(order, order[1:], strict=False):
                assert _bottom(at[above]) <= at[below][1], (height, grow, above, below)


MANY = [{"id": f"m{n}", "nom": f"Modèle {n}", "chemin": "Divers", "natures": []}
        for n in range(30)]


def test_a_short_list_of_models_does_not_grow_and_leaves_its_room_to_the_dossiers():
    tall = volet.BASE_HEIGHT + 400
    few, many = volet.layout(330, tall, lines=(30, 3)), volet.layout(330, tall, lines=(30, 30))
    assert few["modeles"][3] == volet.M_BASE          # trois lignes tiennent déjà
    assert few["dossiers"][3] == volet.D_BASE + 400
    assert many["modeles"][3] == volet.M_BASE + 200


def test_a_list_never_grows_beyond_its_lines_even_when_room_is_left():
    at = volet.layout(330, volet.BASE_HEIGHT + 400, lines=(7, 11))
    assert at["dossiers"][3] == 7 * volet.ROW + 26
    assert at["modeles"][3] == 11 * volet.ROW + 26
    assert _bottom(at["reconnect"]) < volet.BASE_HEIGHT + 400


def test_the_room_of_the_hidden_bottom_buttons_goes_to_the_lists():
    shown = volet.layout(330, volet.BASE_HEIGHT, tail=(True, True))
    hidden = volet.layout(330, volet.BASE_HEIGHT, tail=(False, False))
    gained = volet.FILL_ROOM + volet.SESSION_ROOM
    assert (hidden["dossiers"][3] + hidden["modeles"][3]
            == shown["dossiers"][3] + shown["modeles"][3] + gained)
    assert _bottom(hidden["create"]) <= volet.BASE_HEIGHT
    assert _bottom(shown["reconnect"]) <= volet.BASE_HEIGHT


def test_the_lists_share_the_height_again_when_their_content_changes(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, catalogue=MANY, recents=[DUPONT] * 12)
    act.resize(330, 930)
    long = form.places["modeles"][3]
    form.texts["filter"] = "modèle 29"
    form.clicks["typing:filter"]()
    assert form.places["modeles"][3] == volet.M_BASE < long
    assert form.places["dossiers"][3] > volet.D_BASE + 100


def _tall_act(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, catalogue=MANY, recents=[DUPONT] * 40)
    act.resize(330, 930)
    return act, form


def test_enlarging_gives_the_dossiers_three_more_lines_taken_from_the_models(monkeypatch):
    act, form = _tall_act(monkeypatch)
    before, step = dict(form.places), volet.STEP_LINES * volet.ROW
    form.clicks["grow"]()
    assert form.places["dossiers"][3] == before["dossiers"][3] + step
    assert form.places["modeles"][3] == before["modeles"][3] - step
    assert form.places["create"] == before["create"]
    form.clicks["shrink"]()
    assert form.places == before


def test_lines_are_counted_at_the_height_the_lists_really_draw_them(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, recents=[DUPONT] * 7)
    form.rows = {"modeles": 13, "dossiers": 13}       # lignes plus serrées que prévu
    act.resize(330, 1300)
    assert form.places["dossiers"][3] == 7 * 13 + 26


def test_a_click_on_enlarge_adds_three_lines_as_the_list_draws_them(monkeypatch):
    act, form = _tall_act(monkeypatch)
    act.row = 13
    act.resize(330, 930)
    before = form.places["dossiers"][3]
    form.clicks["grow"]()
    assert form.places["dossiers"][3] == before + volet.STEP_LINES * 13


def test_a_list_that_already_shows_all_its_dossiers_does_not_grow(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, recents=[DUPONT] * 7)
    act.resize(330, 1300)
    before = dict(form.places)
    form.clicks["grow"]()
    assert form.places == before
    form.clicks["shrink"]()                          # réduire reste possible
    assert form.places["dossiers"][3] < before["dossiers"][3]


def test_enlarging_stops_at_the_last_dossier(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch, catalogue=MANY, recents=[DUPONT] * 8)
    act.resize(330, 800)
    for _ in range(10):
        form.clicks["grow"]()
    assert form.places["dossiers"][3] == 8 * volet.ROW + 26


def test_neither_list_can_be_resized_down_to_nothing(monkeypatch):
    act, form = _tall_act(monkeypatch)
    for _ in range(30):
        form.clicks["grow"]()
    assert form.places["modeles"][3] == volet.LIST_MIN
    for _ in range(30):
        form.clicks["shrink"]()
    assert form.places["dossiers"][3] == volet.LIST_MIN


def test_the_size_set_by_hand_is_kept_when_the_tab_changes_size(monkeypatch):
    act, form = _tall_act(monkeypatch)
    form.clicks["grow"]()
    tall = form.places["dossiers"][3]
    act.resize(400, 1000)
    assert form.places["dossiers"][3] == tall


def test_a_wider_tab_widens_the_lists_and_keeps_the_search_button_on_the_right():
    at = volet.layout(500, volet.BASE_HEIGHT)
    assert at["dossiers"][2] == at["modeles"][2] == 500 - 2 * volet.MARGIN
    assert at["go"][0] + at["go"][2] == 500 - volet.MARGIN
    assert at["q"][0] + at["q"][2] < at["go"][0]


def test_resizing_the_tab_moves_every_control_of_the_flow(monkeypatch):
    act, form, _, _ = _new_act(monkeypatch)
    act.resize(480, 900)
    assert form.places == volet.layout(480, 900, lines=(0, 3), tail=(False, False))


def test_models_that_could_not_be_read_are_asked_again_at_the_next_search(monkeypatch):
    act, form, waiting, answer = _slow_act(monkeypatch)
    act._prefecture("gard")
    waiting.pop(0)[2](ToolResult("", False, "", error="service injoignable"))
    assert "service injoignable" in form.labels["status"]
    form.texts["q"] = ""
    act.search()
    asked = [name for name, _, _ in waiting]
    assert asked.count("eloignement_lister_modeles") == 1
    answer(asked.index("eloignement_lister_modeles"), modeles=CATALOGUE)
    assert len(form.items["modeles"]) == 3


def test_models_already_read_are_not_asked_again_by_a_search(monkeypatch):
    act, form, _, calls = _new_act(monkeypatch)
    form.texts["q"] = "dupont"
    act.search()
    assert [name for name, _ in calls].count("eloignement_lister_modeles") == 1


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

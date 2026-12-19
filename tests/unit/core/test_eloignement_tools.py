"""Tools Éloignement : la liste « À compléter » à la génération, le refus de
« Remplir depuis un dossier » sur un modèle à blocs conditionnels."""

from types import SimpleNamespace

from src.mirai.core.eloignement import fill, tools
from tests.stubs.fake_eloignement import FakeWriterDoc


def _ctx(model=None):
    return SimpleNamespace(shell=None, model=model,
                           on_main=lambda work, timeout=None: work())


def _session(monkeypatch, tmp_path, doc, acte, opened=None, handled=None):
    state = SimpleNamespace(empty=[], labels={})
    opened = [] if opened is None else opened
    handled = [] if handled is None else handled
    client = SimpleNamespace(
        prefecture="lozere",
        generer=lambda dossier, modele, options: acte,
        contenu=lambda dossier, document: (b"PK-odt", "1"),
        balises=lambda dossier, modele="": ({"etranger.nom": "EXEMPLE-FICTIF"}, {}))
    session = SimpleNamespace(
        require=lambda: None, client=client, workdir=str(tmp_path), ui=None,
        open_linked=lambda path, link, **_kwargs: opened.append(link) or doc,
        attach=lambda _model: state,
        remember_dossier=lambda dossier, prefecture=None: handled.append((dossier, prefecture)),
        log=lambda _message: None)
    monkeypatch.setattr(tools, "get_session", lambda _shell: session)
    return state


def test_the_generated_act_lists_what_the_server_reported_and_what_the_document_shows(
        monkeypatch, tmp_path):
    doc = FakeWriterDoc(
        text="Délai : <delai_depart_volontaire>. Entrée : <DATE_ENTREE_EN_FRANCE>. "
             "Signataire : <prefecture.delegation>.",
        fields=["<tribunal_administratif>"])
    acte = {"id": "7", "nom": "oqtf.odt", "version": "1", "modele": {"nom": "OQTF"},
            "balises_vides": [
                {"nom": "delai_depart_volontaire", "libelle": "Délai de départ volontaire"},
                {"nom": "DATE_ENTREE_EN_FRANCE", "libelle": "Date d'entrée en France"},
                {"nom": "etranger.alias", "libelle": "Alias"}]}     # absente du document
    state = _session(monkeypatch, tmp_path, doc, acte)

    result = tools.generer_acte(_ctx(), {"dossier": "13", "modele": "4"})

    assert result.ok and result.data["vides"] == [
        "tribunal_administratif", "delai_depart_volontaire", "DATE_ENTREE_EN_FRANCE",
        "prefecture.delegation"]
    assert result.content == "acte ouvert, 4 balise(s) à compléter"
    assert state.labels["delai_depart_volontaire"] == "Délai de départ volontaire"

    # Le volet recalcule avec ce que le serveur a signalé : rien ne se perd,
    # et la balise que l'agent remplit quitte la liste.
    assert fill.remaining(doc, state.empty) == result.data["vides"]
    doc.text = doc.text.replace("<delai_depart_volontaire>", "30 jours")
    assert fill.remaining(doc, state.empty) == [
        "tribunal_administratif", "DATE_ENTREE_EN_FRANCE", "prefecture.delegation"]


def test_filling_a_template_with_conditional_blocks_points_to_the_new_act_screen(monkeypatch):
    monkeypatch.setattr(tools, "get_session", lambda _shell: SimpleNamespace(require=lambda: None))
    monkeypatch.setattr(fill, "has_template_logic", lambda _model: True)
    result = tools.remplir_depuis_dossier(_ctx(FakeWriterDoc(text="<etranger.nom>")),
                                          {"dossier": "13"})
    assert not result.ok
    assert "« Nouvel acte depuis Éloignement »" in result.error


def test_the_generated_act_remembers_the_prefecture_it_was_made_for(monkeypatch, tmp_path):
    acte = {"id": "7", "nom": "oqtf.odt", "version": "1", "modele": {"nom": "OQTF"},
            "balises_vides": []}
    opened = []
    _session(monkeypatch, tmp_path, FakeWriterDoc(text="Acte."), acte, opened)

    tools.generer_acte(_ctx(), {"dossier": "12", "modele": "oqtf"})

    assert opened[0].prefecture == "lozere"


def test_the_dossier_of_a_generated_act_joins_the_agent_s_recent_dossiers(monkeypatch, tmp_path):
    acte = {"id": "7", "nom": "oqtf.odt", "version": "1", "modele": {"nom": "OQTF"},
            "balises_vides": []}
    handled = []
    _session(monkeypatch, tmp_path, FakeWriterDoc(text="Acte."), acte, handled=handled)

    tools.generer_acte(_ctx(), {"dossier": "12", "modele": "oqtf"})

    assert handled == [("12", "lozere")]

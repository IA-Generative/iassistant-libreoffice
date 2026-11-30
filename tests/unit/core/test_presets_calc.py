"""Golden iso-fonctionnels Calc : transform (colonne Résultat IA), analyse
(cellule fusionnée sous la sélection), formule agentique (via orchestrateur)."""

import threading

import pytest

from src.mirai.core import presets
from src.mirai.core.context import ToolContext
from src.mirai.core.llm_client import LLMClient
from src.mirai.core.orchestrator import Orchestrator, error_message
from src.mirai.core.progress import RunProgress
from src.mirai.core.registry import ToolRegistry
from src.mirai.core.sinks import PaletteSink
from src.mirai.core.tools import register_all
from src.mirai.i18n import t as _t
from tests.stubs.fake_docs import FakeCalcDoc, FakeCalcSheet
from tests.stubs.fake_shell import (
    FakeShell,
    FakeSSEResponse,
    StoppedSSEResponse,
    native_tool_call_chunks,
    text_chunks,
)
from tests.stubs.thread_pinned_dispatcher import ThreadPinnedDispatcher

_ABSENT = object()


class _CalcUndo:
    """Annulation de Calc réduite à ce que les presets en attendent : chaque
    contexte fermé devient UNE action, qu'un seul Ctrl+Z défait en entier.

    La grille de la feuille lui signale chaque écriture : `writes` les garde
    dans l'ordre, `outside` celles faites hors de tout contexte."""

    def __init__(self, sheet):
        self.sheet = sheet
        self.actions = []
        self.writes = []
        self.outside = []
        self._open = None
        sheet.grid = _JournaledGrid(sheet.grid, self)

    def enterUndoContext(self, label):
        self._open = []

    def leaveUndoContext(self):
        self.actions.append(self._open)
        self._open = None

    def note(self, key, previous):
        self.writes.append(key)
        if self._open is None:
            self.outside.append(key)
        else:
            self._open.append((key, previous))

    def undo(self):
        grid = self.sheet.grid
        for key, previous in reversed(self.actions.pop()):
            if previous is _ABSENT:
                dict.pop(grid, key, None)
            else:
                dict.__setitem__(grid, key, previous)


class _JournaledGrid(dict):
    def __init__(self, cells, undo):
        super().__init__(cells)
        self._undo = undo

    def __setitem__(self, key, value):
        self._undo.note(key, self.get(key, _ABSENT))
        super().__setitem__(key, value)


def _undoable(doc):
    doc.undo = _CalcUndo(doc.sheet)
    return doc.undo


def _ctx(doc, shell):
    return ToolContext(doc, doc.controller, "calc", shell)


def test_transform_writes_adjacent_free_column():
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire", (0, 2): "prune"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A3")
    shell = FakeShell(responses=[
        FakeSSEResponse(text_chunks("APPLE")),
        FakeSSEResponse(text_chunks("PEAR")),
        FakeSSEResponse(text_chunks("PLUM")),
    ])
    message = presets.run_transform(_ctx(doc, shell), shell,
                                    "traduire en anglais", None)
    assert sheet.grid[(1, 0)] == "APPLE"
    assert sheet.grid[(1, 1)] == "PEAR"
    assert sheet.grid[(1, 2)] == "PLUM"
    assert "3 ligne(s)" in message
    prompt = shell.requests[0]["messages"][-1]["content"]
    assert prompt.startswith("VALEUR SOURCE :")
    assert "INSTRUCTION : traduire en anglais" in prompt
    spans = dict(shell.telemetry_events)
    assert spans["TransformToColumn"]["via"] == "palette"


def test_transform_occupied_column_gets_result_header():
    sheet = FakeCalcSheet(grid={(0, 1): "a", (1, 1): "déjà pris",
                                (0, 0): "Nom", (1, 0): "Autre"})
    doc = FakeCalcDoc(sheet, selection_ref="A2:A2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("X"))])
    presets.run_transform(_ctx(doc, shell), shell, "majuscules", None)
    # colonne B occupée → C reçoit l'en-tête « Résultat IA » et le résultat
    assert sheet.grid[(2, 0)] == "Résultat IA"
    assert sheet.grid[(2, 1)] == "X"


def test_transform_skips_empty_rows():
    sheet = FakeCalcSheet(grid={(0, 0): "seul"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("SEUL"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "majuscule", None)
    assert "1 ligne(s)" in message
    assert (1, 1) not in sheet.grid and (1, 2) not in sheet.grid


def test_transform_sends_each_formula_with_the_value_it_shows():
    """Le modèle reçoit la valeur d'une cellule calculée suivie de sa formule,
    et apprend ce que veut dire « (formule =…) »."""
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (1, 0): "Err:502"})
    sheet.formulas[(1, 0)] = "=LOG10(C1)"
    doc = FakeCalcDoc(sheet, selection_ref="A1:B1")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE"))])
    presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    messages = shell.requests[0]["messages"]
    assert messages[-1]["content"].startswith(
        "VALEUR SOURCE :\npomme | Err:502 (formule =LOG10(C1))\n")
    assert "(formule =…)" in messages[0]["content"]


def test_transform_leaves_out_a_row_whose_formulas_show_nothing():
    """Une ligne dont aucune cellule n'affiche de valeur n'a rien à
    transformer, même si des formules y rendent "" : une feuille modèle aux
    formules recopiées sous les données ne coûte pas un appel par ligne."""
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (1, 0): "POMME", (0, 1): "", (1, 1): ""})
    sheet.formulas.update({(1, 0): "=UPPER(A1)", (1, 1): "=UPPER(A2)"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=1, col="C")
    assert len(shell.requests) == 1


def test_transform_shows_each_row_on_its_own_line_in_the_palette():
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                                 FakeSSEResponse(text_chunks("PEAR"))])
    shown = []
    presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", shown.append)
    assert "".join(shown) == "APPLE\nPEAR\n"


def test_stopped_transform_leaves_the_cells_untouched():
    """« Arrêter » pendant la première ligne : ni texte tronqué ni #ERREUR, et
    aucune ligne suivante n'est demandée."""
    cancel = threading.Event()
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[
        StoppedSSEResponse(text_chunks("APP", "LE"), cancel),
        FakeSSEResponse(text_chunks("PEAR")),
    ])
    message = presets.run_transform(_ctx(doc, shell), shell,
                                    "traduire en anglais", None,
                                    cancel_event=cancel)
    assert sheet.grid.get((1, 0), "") == ""
    assert sheet.grid.get((1, 1), "") == ""
    assert shell.urlopen_calls == 1
    assert message == _t("run.stopped")


def test_failed_transform_flags_the_cell():
    sheet = FakeCalcSheet(grid={(0, 0): "pomme"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A1")
    shell = FakeShell(responses=[OSError("connexion refusée")])
    message = presets.run_transform(_ctx(doc, shell), shell,
                                    "traduire en anglais", None)
    assert sheet.grid[(1, 0)].startswith("#ERREUR")
    assert message == _t("run.err_network")


def test_transform_without_instruction():
    sheet = FakeCalcSheet(grid={(0, 0): "x"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A1")
    shell = FakeShell()
    message = presets.run_transform(_ctx(doc, shell), shell, "  ", None)
    assert "instruction" in message.lower()


def test_an_empty_instruction_is_refused_before_the_sheet_is_read():
    sheet = FakeCalcSheet(grid={(0, 0): "x"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A1")
    shell = FakeShell()
    presets.run_transform(_ctx(doc, shell), shell, "  ", None)
    assert sheet.cells_asked == 0


def test_a_selection_without_values_does_not_look_for_an_output_column():
    sheet = FakeCalcSheet(grid={(0, 0): "Nom", (1, 0): "Autre", (1, 1): "pris"})
    doc = FakeCalcDoc(sheet, selection_ref="A2:A3")
    shell = FakeShell()
    presets.run_transform(_ctx(doc, shell), shell, "majuscules", None)
    assert sheet.cells_asked == 2       # A2 et A3, rien d'autre


def test_analyze_writes_merged_cell_below_selection():
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100",
                                (0, 2): "Lyon", (1, 2): "60"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B3")
    shell = FakeShell(responses=[FakeSSEResponse(
        text_chunks("**Tendance** : Paris domine."))])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    # 2 lignes sous la sélection (EndRow=2 → ligne 4, index 4)
    assert sheet.grid[(0, 4)] == "Tendance : Paris domine."   # markdown nettoyé
    assert sheet.merged, "la ligne de résultat doit être fusionnée"
    merged_area = sheet.merged[0][0]
    assert (merged_area.StartColumn, merged_area.EndColumn) == (0, 1)
    assert "sous la sélection" in message
    prompt = shell.requests[0]["messages"][-1]["content"]
    assert "Paris | 100" in prompt


def test_analyze_sends_each_formula_with_the_value_it_shows():
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100",
                                (0, 2): "Total", (1, 2): "100"})
    sheet.formulas[(1, 2)] = "=SUM(B2:B2)"
    doc = FakeCalcDoc(sheet, selection_ref="A1:B3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    presets.run_analyze(_ctx(doc, shell), shell, "", None)
    messages = shell.requests[0]["messages"]
    assert ("DONNÉES :\nVille | Ventes\nParis | 100\nTotal | 100 (formule =SUM(B2:B2))\n\n"
            in messages[-1]["content"])
    assert "(formule =…)" in messages[0]["content"]


def test_analyze_of_a_template_sheet_sends_all_its_data():
    """Des formules recopiées sous les données, qui n'affichent rien, ne
    prennent pas la place des données : l'analyse porte sur tout le tableau,
    sans mention d'extrait."""
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes", (2, 0): "Double",
                                (0, 1): "Paris", (1, 1): "100", (2, 1): "200"})
    sheet.formulas.update({(2, row): f'=IF(A{row + 1}="";"";B{row + 1}*2)'
                           for row in range(1, 30)})
    doc = FakeCalcDoc(sheet, selection_ref="A1:C30")
    shell = FakeShell(config={"document_chunk_max_chars": 300},
                      responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert message == _t("preset.done_analyze")
    assert sheet.grid[(0, 31)] == "Paris domine."
    prompt = shell.requests[0]["messages"][-1]["content"]
    assert 'Paris | 100 | 200 (formule =IF(A2="";"";B2*2))\n |  | \n' in prompt


def test_analyze_of_formulas_that_show_nothing_asks_for_data():
    sheet = FakeCalcSheet(grid={(0, 0): "", (0, 1): ""})
    sheet.formulas.update({(0, 0): '=IF(B1>0;B1;"")', (0, 1): '=IF(B2>0;B2;"")'})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell()
    assert presets.run_analyze(_ctx(doc, shell), shell, "", None) == _t("preset.need_range")
    assert shell.requests == []


@pytest.mark.parametrize("runner,instruction", [(presets.run_transform, "en majuscules"),
                                                (presets.run_analyze, "")],
                         ids=["transform", "analyze"])
def test_the_gauge_follows_the_reply_of_a_calc_action(runner, instruction):
    """Pendant la génération, la jauge quitte « Connexion… » et compte les
    jetons du texte reçu."""
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("POMME")),
                                 FakeSSEResponse(text_chunks("POIRE"))])
    progress = RunProgress()

    runner(_ctx(doc, shell), shell, instruction, None, progress=progress)

    assert progress.phase == _t("progress.writing")
    assert progress.tokens > 0


def test_the_gauge_adds_up_what_the_relay_counts_for_each_row():
    """Un relais qui envoie `usage` compte chaque ligne transformée : la jauge
    affiche leur total, comme une mesure."""
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[
        FakeSSEResponse(text_chunks("POMME") + [{"usage": {"completion_tokens": 3}}]),
        FakeSSEResponse(text_chunks("POIRE") + [{"usage": {"completion_tokens": 4}}])])
    progress = RunProgress()

    presets.run_transform(_ctx(doc, shell), shell, "en majuscules", None,
                          progress=progress)

    assert progress.tokens == 7
    assert progress.is_exact


def test_analyze_empty_selection():
    sheet = FakeCalcSheet()
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell()
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert "Sélectionnez" in message


def test_formula_agentic_applies_and_explains():
    sheet = FakeCalcSheet(grid={(0, 0): "Prix", (1, 0): "Qté",
                                (0, 1): "10", (1, 1): "3"})
    sheet.formula_results["=A2*B2"] = "30"
    doc = FakeCalcDoc(sheet, selection_ref="C2:C2")
    shell = FakeShell(
        config={"llm_tool_mode": "native"},
        responses=[
            FakeSSEResponse(native_tool_call_chunks(
                "calc_set_formula", '{"ref": "C2", "formula": "=A2*B2"}')),
            FakeSSEResponse(text_chunks("Multiplication du prix par la quantité.")),
        ])
    ctx = _ctx(doc, shell)
    registry = register_all(ToolRegistry())
    preset = next(p for p in presets.PRESETS if p.id == "formula")
    extra = preset.build_extra(ctx, shell, "prix fois quantité")
    sink = PaletteSink()
    orchestrator = Orchestrator(LLMClient(shell), registry, ctx)
    result = orchestrator.run_agentic("prix fois quantité", sink,
                                      preset_extra=extra)
    assert result.ok
    assert sheet.formulas[(2, 1)] == "=A2*B2"
    assert sheet.grid[(2, 1)] == "30"
    assert "Multiplication" in sink.text
    # le contexte de feuille est bien injecté dans le prompt système
    system = shell.requests[0]["messages"][0]["content"]
    assert "Target cell: C2" in system
    assert "POINT-VIRGULE" in system


def test_formula_error_feedback_loop():
    sheet = FakeCalcSheet(grid={(0, 1): "5"})
    sheet.formula_results["=SUM(A2:A9;B2:B9)"] = "Err:522"
    sheet.formula_errors["=SUM(A2:A9;B2:B9)"] = 522
    sheet.formula_results["=SUM(A2:B9)"] = "5"
    doc = FakeCalcDoc(sheet, selection_ref="C2:C2")
    shell = FakeShell(
        config={"llm_tool_mode": "native"},
        responses=[
            FakeSSEResponse(native_tool_call_chunks(
                "calc_set_formula",
                '{"ref": "C2", "formula": "=SUM(A2:A9;B2:B9)"}')),
            FakeSSEResponse(native_tool_call_chunks(
                "calc_set_formula",
                '{"ref": "C2", "formula": "=SUM(A2:B9)"}', call_id="call_2")),
            FakeSSEResponse(text_chunks("Corrigé.")),
        ])
    ctx = _ctx(doc, shell)
    registry = register_all(ToolRegistry())
    orchestrator = Orchestrator(LLMClient(shell), registry, ctx)
    result = orchestrator.run_agentic("somme", PaletteSink())
    assert result.ok and result.iterations == 3
    assert sheet.grid[(2, 1)] == "5"


# Lire avant, écrire après : le modèle répond dans le worker, la feuille n'est
# écrite qu'une fois chaque réponse complète.

def test_transform_writes_each_row_once_its_reply_is_complete():
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    undo = _undoable(doc)
    seen = []

    class _Shell(FakeShell):
        def urlopen(self, request, timeout=None):
            seen.append(dict(sheet.grid))
            return super().urlopen(request, timeout)

    shell = _Shell(responses=[FakeSSEResponse(text_chunks("AP", "PLE")),
                              FakeSSEResponse(text_chunks("PE", "AR"))])
    teed = []
    presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", teed.append)
    assert undo.writes == [(1, 0), (1, 1)]
    assert sheet.grid[(1, 0)] == "APPLE" and sheet.grid[(1, 1)] == "PEAR"
    assert seen[1][(1, 0)] == "APPLE", "la ligne finie est écrite avant la suivante"
    assert "".join(teed) == "APPLE\nPEAR\n"


def test_one_undo_removes_the_whole_transform():
    """L'en-tête et toutes les lignes forment une seule action."""
    original = {(0, 0): "Nom", (1, 0): "Autre", (0, 1): "pomme", (1, 1): "pris",
                (0, 2): "poire"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A2:A3")
    undo = _undoable(doc)
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                                 FakeSSEResponse(text_chunks("PEAR"))])
    presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert sheet.grid[(2, 0)] == "Résultat IA"
    assert sheet.grid[(2, 1)] == "APPLE" and sheet.grid[(2, 2)] == "PEAR"
    assert len(undo.actions) == 1
    undo.undo()
    assert sheet.grid == original


def test_stopped_transform_keeps_the_finished_rows():
    """« Arrêter » pendant la deuxième ligne : la première reste, la deuxième
    et la suivante ne reçoivent rien, et un Ctrl+Z retire le tout."""
    cancel = threading.Event()
    original = {(0, 0): "Nom", (1, 0): "Autre", (0, 1): "pomme", (1, 1): "pris",
                (0, 2): "poire", (0, 3): "prune"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A2:A4")
    undo = _undoable(doc)
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                                 StoppedSSEResponse(text_chunks("PE", "AR"), cancel),
                                 FakeSSEResponse(text_chunks("PLUM"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais",
                                    None, cancel_event=cancel)
    assert message == _t("run.stopped")
    assert sheet.grid[(2, 0)] == "Résultat IA"
    assert sheet.grid[(2, 1)] == "APPLE"
    assert (2, 2) not in undo.writes and (2, 3) not in undo.writes
    assert shell.urlopen_calls == 2
    undo.undo()
    assert sheet.grid == original


def test_transform_stopped_on_its_first_row_leaves_the_sheet_as_it_was():
    cancel = threading.Event()
    original = {(0, 0): "Nom", (1, 0): "Autre", (0, 1): "pomme", (1, 1): "pris"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A2:A2")
    undo = _undoable(doc)
    shell = FakeShell(responses=[StoppedSSEResponse(text_chunks("APP", "LE"), cancel)])
    presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None,
                          cancel_event=cancel)
    assert undo.writes == []
    assert sheet.grid == original


def test_an_empty_reply_is_not_counted_as_transformed():
    sheet = FakeCalcSheet(grid={(0, 0): "x", (0, 1): "y"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("X")),
                                 FakeSSEResponse(text_chunks())])
    message = presets.run_transform(_ctx(doc, shell), shell, "majuscules", None)
    assert message == _t("preset.done_transform", count=1, col="B")
    assert (1, 1) not in sheet.grid


def test_analysis_is_written_once_its_reply_is_complete():
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    undo = _undoable(doc)
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris ", "domine."))])
    teed = []
    message = presets.run_analyze(_ctx(doc, shell), shell, "", teed.append)
    assert undo.writes == [(0, 3)]
    assert undo.outside == []
    assert sheet.grid[(0, 3)] == "Paris domine."
    assert "".join(teed) == "Paris domine.\n"
    assert message == _t("preset.done_analyze")


def test_stopped_analysis_leaves_the_sheet_untouched():
    cancel = threading.Event()
    original = {(0, 0): "Ville", (1, 0): "Ventes", (0, 1): "Paris", (1, 1): "100"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell(responses=[
        StoppedSSEResponse(text_chunks("Paris ", "domine."), cancel)])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None,
                                  cancel_event=cancel)
    assert sheet.grid == original
    assert sheet.merged == []
    assert message == _t("run.stopped")


def test_an_empty_analysis_is_not_announced_as_written():
    original = {(0, 0): "Ville", (0, 1): "Paris"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks())])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert message == error_message("empty_response")
    assert sheet.grid == original
    assert sheet.merged == []


def test_a_row_whose_source_moved_during_the_run_is_not_written():
    """Une ligne insérée pendant le run décale les sources : les lignes qui ne
    portent plus la valeur lue avant le run ne reçoivent pas de résultat, et
    la palette dit combien."""
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (0, 1): "poire",
                                (0, 2): "prune", (0, 3): "cerise"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A4")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks(word))
                                 for word in ("APPLE", "PEAR", "PLUM", "CHERRY")])

    def insert_a_row_above_row_3(chunk):
        if chunk == "PLUM":        # la troisième réponse arrive : l'utilisateur insère une ligne
            shifted = {(col, row + 1 if row >= 2 else row): value
                       for (col, row), value in sheet.grid.items()}
            sheet.grid.clear()
            sheet.grid.update(shifted)

    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais",
                                    insert_a_row_above_row_3)

    assert message == (_t("preset.done_transform", count=2, col="B") + " "
                       + _t("preset.skipped_transform", count=2))
    assert [sheet.grid.get((1, row)) for row in range(5)] == ["APPLE", "PEAR", None, None, None]
    assert [sheet.grid.get((0, row)) for row in range(5)] == ["pomme", "poire", None, "prune", "cerise"]


# Sur une feuille protégée, Calc refuse la saisie dans une cellule verrouillée :
# l'assistant n'y écrit pas davantage, et le dit avant d'interroger le modèle.

def _protect(sheet, unlocked=()):
    """Protège la feuille : toute cellule y est verrouillée, sauf `unlocked`."""
    sheet.protected = True
    sheet.unlocked.update(unlocked)
    return sheet


@pytest.mark.parametrize("unlocked", [{(2, 0), (2, 1)}, {(2, 0), (2, 2)}, {(2, 1), (2, 2)}],
                         ids=["derniere_cellule_de_resultat_verrouillee",
                              "premiere_cellule_de_resultat_verrouillee",
                              "seul_en_tete_verrouille"])
def test_transform_into_locked_cells_is_refused_before_the_model_is_asked(unlocked):
    # Colonne B occupée : les résultats iraient en C, sous un en-tête en C1.
    original = {(0, 0): "Nom", (1, 0): "Autre", (0, 1): "pomme", (1, 1): "pris",
                (0, 2): "poire"}
    sheet = _protect(FakeCalcSheet(grid=original), unlocked)
    doc = FakeCalcDoc(sheet, selection_ref="A2:A3")
    shell = FakeShell()
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.transform_locked_column", col="C")
    assert "(C)" in message
    assert shell.requests == []
    assert sheet.grid == original


def test_rows_whose_cell_gets_locked_during_the_run_are_not_written():
    """La feuille est protégée pendant le run : les lignes qui restent ne
    reçoivent rien, et la palette dit combien."""
    original = {(0, 0): "pomme", (0, 1): "poire", (0, 2): "prune"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A1:A3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks(word))
                                 for word in ("APPLE", "PEAR", "PLUM")])

    def protect_the_sheet(chunk):
        if chunk == "PEAR":        # la deuxième réponse arrive : l'utilisateur protège la feuille
            sheet.protected = True

    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais",
                                    protect_the_sheet)

    assert message == (_t("preset.done_transform", count=1, col="B") + " "
                       + _t("preset.locked_transform", count=2))
    assert "2 ligne(s)" in message
    # Une ligne est écrite : la palette annonce un document modifié.
    assert isinstance(message, presets.Written)
    assert sheet.grid == {**original, (1, 0): "APPLE"}


def test_a_row_locked_during_the_run_does_not_hold_the_next_ones_back():
    """Chaque ligne est jugée sur sa propre cellule : une cellule verrouillée
    au milieu de la colonne laisse écrire les lignes suivantes."""
    original = {(0, 0): "pomme", (0, 1): "poire", (0, 2): "prune"}
    sheet = FakeCalcSheet(grid=original)
    sheet.unlocked.update({(1, 0), (1, 2)})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks(word))
                                 for word in ("APPLE", "PEAR", "PLUM")])

    def protect_the_sheet(chunk):
        if chunk == "APPLE":       # la première réponse arrive : l'utilisateur protège la feuille
            sheet.protected = True

    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais",
                                    protect_the_sheet)

    assert message == (_t("preset.done_transform", count=2, col="B") + " "
                       + _t("preset.locked_transform", count=1))
    assert sheet.grid == {**original, (1, 0): "APPLE", (1, 2): "PLUM"}


def test_an_error_marker_is_not_written_into_a_cell_locked_during_the_run():
    """La feuille est protégée après la première ligne : l'erreur de la
    deuxième ligne ne s'écrit pas dans sa cellule verrouillée."""
    original = {(0, 0): "pomme", (0, 1): "poire"}
    sheet = FakeCalcSheet(grid=original)
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")

    class _Shell(FakeShell):
        def urlopen(self, request, timeout=None):
            if self.urlopen_calls == 1:
                sheet.protected = True
            return super().urlopen(request, timeout)

    shell = _Shell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                              OSError("connexion refusée")])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert sheet.grid == {**original, (1, 0): "APPLE"}
    assert message == _t("run.err_network")


def test_a_header_locked_during_the_run_writes_no_row():
    """La feuille est protégée pendant le run, avant l'en-tête : rien n'est
    écrit, et la palette dit combien de lignes ont été retenues."""
    original = {(0, 0): "Nom", (1, 0): "Autre", (0, 1): "pomme", (1, 1): "pris",
                (0, 2): "poire"}
    sheet = FakeCalcSheet(grid=original)
    sheet.unlocked.update({(2, 1), (2, 2)})
    doc = FakeCalcDoc(sheet, selection_ref="A2:A3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks(word))
                                 for word in ("APPLE", "PEAR")])

    def protect_the_sheet(chunk):
        if chunk == "APPLE":       # la première réponse arrive : l'utilisateur protège la feuille
            sheet.protected = True

    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais",
                                    protect_the_sheet)

    assert message == (_t("preset.done_transform", count=0, col="C") + " "
                       + _t("preset.locked_transform", count=2))
    # Rien n'est écrit : la palette ne doit pas annoncer un document modifié.
    assert not isinstance(message, presets.Written)
    assert sheet.grid == original


def test_transform_writes_in_the_unlocked_cells_of_a_protected_sheet():
    """L'assistant écrit là où l'utilisateur peut saisir."""
    original = {(0, 0): "pomme", (0, 1): "poire"}
    sheet = _protect(FakeCalcSheet(grid=original), unlocked={(1, 0), (1, 1)})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                                 FakeSSEResponse(text_chunks("PEAR"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=2, col="B")
    assert sheet.grid == {**original, (1, 0): "APPLE", (1, 1): "PEAR"}


def test_transform_without_a_header_ignores_a_locked_title_row():
    original = {(0, 1): "pomme", (0, 2): "poire"}
    sheet = _protect(FakeCalcSheet(grid=original), unlocked={(1, 1), (1, 2)})
    doc = FakeCalcDoc(sheet, selection_ref="A2:A3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                                 FakeSSEResponse(text_chunks("PEAR"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=2, col="B")
    assert sheet.grid[(1, 1)] == "APPLE" and sheet.grid[(1, 2)] == "PEAR"
    assert (1, 0) not in sheet.grid


def test_a_locked_result_cell_on_a_row_without_source_does_not_hold_the_run_back():
    original = {(0, 0): "pomme", (0, 2): "prune"}
    sheet = _protect(FakeCalcSheet(grid=original), unlocked={(1, 0), (1, 2)})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A3")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE")),
                                 FakeSSEResponse(text_chunks("PLUM"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=2, col="B")
    assert sheet.grid[(1, 0)] == "APPLE" and sheet.grid[(1, 2)] == "PLUM"
    assert (1, 1) not in sheet.grid


_TABLE = {(0, 0): "Ville", (1, 0): "Ventes", (0, 1): "Paris", (1, 1): "100"}


@pytest.mark.parametrize("unlocked", [{(0, 3)}, {(1, 3)}],
                         ids=["cellule_fusionnee_verrouillee",
                              "cellule_recevant_le_texte_verrouillee"])
def test_analysis_under_locked_cells_is_refused_before_the_model_is_asked(unlocked):
    """L'analyse occuperait A4:B4, fusionnées : une seule cellule verrouillée
    de cette ligne suffit à la retenir, qu'elle soit la voisine fusionnée ou
    celle qui reçoit le texte."""
    sheet = _protect(FakeCalcSheet(grid=_TABLE), unlocked)
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell()
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert message == _t("preset.analyze_locked_cells", range="A4:B4")
    assert "(A4:B4)" in message
    assert shell.requests == []
    assert sheet.grid == _TABLE
    assert sheet.merged == []


@pytest.mark.parametrize("unlocked", [set(), {(0, 3)}, {(1, 3)}],
                         ids=["toute_la_ligne_verrouillee", "cellule_fusionnee_verrouillee",
                              "cellule_recevant_le_texte_verrouillee"])
def test_an_analysis_whose_cells_get_locked_during_the_run_is_not_written(unlocked):
    sheet = FakeCalcSheet(grid=_TABLE)
    sheet.unlocked.update(unlocked)
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris ", "domine."))])

    def protect_the_sheet(chunk):
        sheet.protected = True     # la réponse arrive : l'utilisateur protège la feuille

    message = presets.run_analyze(_ctx(doc, shell), shell, "", protect_the_sheet)

    assert message == _t("preset.locked_analyze")
    assert not isinstance(message, presets.Written)
    assert sheet.grid == _TABLE
    assert sheet.merged == []


def test_analysis_is_written_in_the_unlocked_cells_of_a_protected_sheet():
    sheet = _protect(FakeCalcSheet(grid=_TABLE), unlocked={(0, 3), (1, 3)})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert message == _t("preset.done_analyze")
    assert sheet.grid == {**_TABLE, (0, 3): "Paris domine."}


# Une sélection de colonnes ou de lignes entières est lue sur le thread
# principal, d'un seul appel : seule sa partie utilisée doit l'être.

def _full_size_sheet(grid):
    """Feuille aux dimensions de Calc : 16 384 colonnes, 1 048 576 lignes."""
    return FakeCalcSheet(grid=grid, num_cols=16384, num_rows=1048576)


def test_a_whole_column_transform_reads_only_the_used_rows():
    sheet = _full_size_sheet({(0, 0): "pomme", (0, 1): "poire", (0, 2): "prune"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A1048576")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks(word))
                                 for word in ("APPLE", "PEAR", "PLUM")])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=3, col="B")
    assert [sheet.grid[(1, row)] for row in range(3)] == ["APPLE", "PEAR", "PLUM"]
    assert dict(shell.telemetry_events)["TransformToColumn"]["rows"] == "3"
    assert sheet.cells_asked < 30


def test_a_whole_row_transform_reads_only_the_used_columns():
    sheet = _full_size_sheet({(0, 1): "pomme", (1, 1): "rouge"})
    doc = FakeCalcDoc(sheet, selection_ref="A2:XFD2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("RED APPLE"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=1, col="C")
    assert "VALEUR SOURCE :\npomme | rouge\n" in shell.requests[0]["messages"][-1]["content"]
    assert sheet.grid[(2, 1)] == "RED APPLE"
    assert sheet.cells_asked < 30


def test_a_whole_column_analysis_reads_only_the_used_rows():
    sheet = _full_size_sheet({(0, 0): "Ville", (1, 0): "Ventes",
                            (0, 1): "Paris", (1, 1): "100",
                            (0, 2): "Lyon", (1, 2): "60"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B1048576")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert message == _t("preset.done_analyze")
    prompt = shell.requests[0]["messages"][-1]["content"]
    assert "DONNÉES :\nVille | Ventes\nParis | 100\nLyon | 60\n\n" in prompt
    assert sheet.grid[(0, 4)] == "Paris domine."
    merged_area = sheet.merged[0][0]
    assert (merged_area.StartRow, merged_area.EndColumn) == (4, 1)
    assert sheet.cells_asked < 30


def test_a_selection_inside_the_used_area_is_read_whole():
    """Les lignes vides de la sélection restent lues tant qu'une autre
    colonne de la feuille descend plus bas : l'analyse garde sa place."""
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100", (3, 9): "note"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B5")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    presets.run_analyze(_ctx(doc, shell), shell, "", None)
    prompt = shell.requests[0]["messages"][-1]["content"]
    assert "DONNÉES :\nVille | Ventes\nParis | 100\n | \n | \n |\n\n" in prompt
    assert sheet.grid[(0, 6)] == "Paris domine."


def test_a_selection_wider_than_its_data_writes_right_of_the_selection():
    """Les colonnes vides sélectionnées à droite des données font partie de la
    sélection : le résultat va après elles, jamais entre les données et le
    bord de la sélection."""
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (1, 0): "rouge",
                                (0, 1): "poire", (1, 1): "verte"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:E2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks(word))
                                 for word in ("APPLE", "PEAR")])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=2, col="F")
    assert [sheet.grid[(5, row)] for row in range(2)] == ["APPLE", "PEAR"]
    assert shell.requests[0]["messages"][-1]["content"].startswith(
        "VALEUR SOURCE :\npomme | rouge\n")


def test_a_second_transform_of_the_same_selection_ignores_its_first_result():
    sheet = FakeCalcSheet(grid={(0, 0): "pomme", (1, 0): "rouge"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:E1")
    first = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE"))])
    presets.run_transform(_ctx(doc, first), first, "traduire en anglais", None)
    second = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE"))])
    presets.run_transform(_ctx(doc, second), second, "traduire en anglais", None)
    assert "APPLE" not in second.requests[0]["messages"][-1]["content"]


def test_a_selection_taller_than_its_data_writes_the_analysis_below_the_selection():
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B10")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert sheet.grid[(0, 11)] == "Paris domine."
    assert not [key for key, value in sheet.grid.items() if value and key[1] in range(2, 10)]


@pytest.mark.parametrize("selection", ["A10:A1048576", "C1:C1048576", "A3:A3"],
                         ids=["below", "right", "empty_cells"])
def test_a_selection_without_values_asks_for_filled_cells(selection):
    original = {(0, 0): "pomme", (0, 1): "poire", (0, 3): "prune"}
    sheet = _full_size_sheet(original)
    doc = FakeCalcDoc(sheet, selection_ref=selection)
    shell = FakeShell()
    assert presets.run_transform(_ctx(doc, shell), shell, "majuscules", None) \
        == _t("preset.need_transform_values")
    assert presets.run_analyze(_ctx(doc, shell), shell, "", None) == _t("preset.need_range")
    assert shell.requests == []
    assert sheet.grid == original
    assert sheet.cells_asked < 30


# Une sélection partielle est lue telle quelle, quelle que soit sa taille.

@pytest.mark.parametrize("selection,rows,cols", [("A1:A501", 501, 1),
                                                 ("A1:CW500", 500, 101)],
                         ids=["rows", "cells"])
def test_a_transform_over_its_cap_is_refused_before_any_cell_is_read(selection, rows, cols):
    sheet = _full_size_sheet({(0, 0): "pomme"})
    doc = FakeCalcDoc(sheet, selection_ref=selection)
    shell = FakeShell()
    message = presets.run_transform(_ctx(doc, shell), shell, "majuscules", None)
    assert message == _t("preset.transform_too_large", rows=rows, cols=cols,
                         max_rows=500, max_cells=50000)
    assert shell.requests == []
    assert sheet.grid == {(0, 0): "pomme"}
    assert sheet.cells_asked == 0


def test_a_transform_of_500_rows_runs():
    sheet = _full_size_sheet({(0, 499): "pomme"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A500")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APPLE"))])
    message = presets.run_transform(_ctx(doc, shell), shell, "traduire en anglais", None)
    assert message == _t("preset.done_transform", count=1, col="B")
    assert sheet.grid[(1, 499)] == "APPLE"


def test_an_analysis_over_its_budget_sends_the_first_rows_and_says_so():
    """Le budget est celui d'un envoi Writer, `document_chunk_max_chars` ;
    l'analyse s'écrit toujours sous tout le tableau, et sa cellule dit en
    première ligne qu'elle ne porte que sur un extrait."""
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100",
                                (0, 2): "Lyon", (1, 2): "60",
                                (0, 3): "Nice", (1, 3): "40"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B4")
    shell = FakeShell(config={"document_chunk_max_chars": 30},
                      responses=[FakeSSEResponse(text_chunks("Paris domine."))])
    message = presets.run_analyze(_ctx(doc, shell), shell, "", None)
    prompt = shell.requests[0]["messages"][-1]["content"]
    assert ("DONNÉES :\nVille | Ventes\nParis | 100\n"
            "[... tableau tronqué : seules les 2 premières lignes sur 4 sont fournies ...]\n\n"
            in prompt)
    assert "Lyon" not in prompt
    assert message == _t("preset.done_analyze_partial", rows=2, total=4)
    assert sheet.grid[(0, 5)] == (_t("preset.analysis_excerpt", rows=2, total=4)
                                  + "\nParis domine.")


def test_an_analysis_stops_reading_once_its_budget_is_spent():
    sheet = _full_size_sheet({(0, row): f"valeur {row}" for row in range(5000)})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A1048576")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Croissant."))])
    presets.run_analyze(_ctx(doc, shell), shell, "", None)
    assert sheet.cells_asked < 2000


# Les presets Calc lancés comme par la palette, dans un worker : la feuille
# n'est touchée que depuis le thread principal simulé.

def _in_worker(fn):
    """Exécute fn dans un thread « mirai-run » et rend son résultat."""
    outcome = {}

    def target():
        try:
            outcome["value"] = fn()
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=target, name="mirai-run")
    thread.start()
    thread.join(timeout=10)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def _guarded_ctx(thread_guard, doc, shell, dispatcher):
    """Document et contrôleur n'acceptent que le thread principal simulé."""
    return ToolContext(thread_guard(doc, dispatcher.thread),
                       thread_guard(doc.controller, dispatcher.thread, "controller"),
                       "calc", shell, dispatcher=dispatcher)


def test_transform_touches_the_sheet_only_on_the_main_thread(thread_guard):
    dispatcher = ThreadPinnedDispatcher()
    # Colonne B occupée : le résultat va en C, sous un en-tête « Résultat IA ».
    sheet = FakeCalcSheet(grid={(0, 0): "Nom", (1, 0): "Autre", (0, 1): "pomme",
                                (1, 1): "pris", (0, 3): "prune"})
    doc = FakeCalcDoc(sheet, selection_ref="A2:A4")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("APP", "LE")),
                                 FakeSSEResponse(text_chunks("PLUM"))])
    ctx = _guarded_ctx(thread_guard, doc, shell, dispatcher)
    try:
        message = _in_worker(lambda: presets.run_transform(
            ctx, shell, "traduire en anglais", None, dispatcher=dispatcher))
    finally:
        dispatcher.close()

    assert sheet.grid[(2, 0)] == "Résultat IA"
    assert sheet.grid[(2, 1)] == "APPLE"
    assert sheet.grid[(2, 3)] == "PLUM"
    assert message == _t("preset.done_transform", count=2, col="C")


@pytest.mark.parametrize("make_response,expected", [
    (lambda cancel: OSError("connexion refusée"), "#ERREUR: network_error"),
    (lambda cancel: StoppedSSEResponse(text_chunks("APP", "LE"), cancel), None),
], ids=["error", "stopped"])
def test_interrupted_transform_touches_the_sheet_only_on_the_main_thread(
        thread_guard, make_response, expected):
    cancel = threading.Event()
    dispatcher = ThreadPinnedDispatcher()
    sheet = FakeCalcSheet(grid={(0, 0): "pomme"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:A1")
    shell = FakeShell(responses=[make_response(cancel)])
    ctx = _guarded_ctx(thread_guard, doc, shell, dispatcher)
    try:
        _in_worker(lambda: presets.run_transform(
            ctx, shell, "traduire en anglais", None, cancel_event=cancel,
            dispatcher=dispatcher))
    finally:
        dispatcher.close()

    assert sheet.grid.get((1, 0)) == expected


def test_analyze_touches_the_sheet_only_on_the_main_thread(thread_guard):
    dispatcher = ThreadPinnedDispatcher()
    sheet = FakeCalcSheet(grid={(0, 0): "Ville", (1, 0): "Ventes",
                                (0, 1): "Paris", (1, 1): "100"})
    doc = FakeCalcDoc(sheet, selection_ref="A1:B2")
    shell = FakeShell(responses=[FakeSSEResponse(text_chunks("Paris ", "domine."))])
    ctx = _guarded_ctx(thread_guard, doc, shell, dispatcher)
    try:
        message = _in_worker(lambda: presets.run_analyze(
            ctx, shell, "", None, dispatcher=dispatcher))
    finally:
        dispatcher.close()

    assert "Paris | 100" in shell.requests[0]["messages"][-1]["content"]
    assert sheet.grid[(0, 3)] == "Paris domine."
    assert sheet.merged
    assert message == _t("preset.done_analyze")


def test_formula_preparation_reads_the_sheet_on_the_main_thread(thread_guard):
    dispatcher = ThreadPinnedDispatcher()
    sheet = FakeCalcSheet(grid={(0, 0): "Prix", (1, 0): "Qté",
                                (0, 1): "10", (1, 1): "3"})
    doc = FakeCalcDoc(sheet, selection_ref="C2:C2")
    shell = FakeShell()
    ctx = _guarded_ctx(thread_guard, doc, shell, dispatcher)
    formula = next(p for p in presets.PRESETS if p.id == "formula")
    try:
        extra = _in_worker(lambda: formula.build_extra(ctx, shell, "prix fois quantité"))
    finally:
        dispatcher.close()

    assert "Target cell: C2" in extra
    assert "A='Prix', B='Qté'" in extra

"""Dossiers récents de l'onglet Éloignement : ce que le poste retient, et la
liste montrée avant toute recherche."""

import json
import threading
from types import SimpleNamespace

from tests.stubs import uno_stubs

uno_stubs.install()

from src.mirai.core.eloignement import api, recents, tools

A = {"id": 1, "statut_detaille": "en_instruction"}
B = {"id": 2, "statut_detaille": "signe"}
C = {"id": 3, "statut_detaille": "en_construction"}


def test_the_last_dossier_handled_comes_first_and_only_once(tmp_path):
    for dossier in ("5", "9", "5"):
        recents.remember(str(tmp_path), "gard", dossier)
    assert recents.handled(str(tmp_path), "gard") == ["5", "9"]


def test_each_prefecture_keeps_its_own_dossiers(tmp_path):
    recents.remember(str(tmp_path), "gard", "5")
    recents.remember(str(tmp_path), "lozere", "8")
    assert recents.handled(str(tmp_path), "gard") == ["5"]
    assert recents.handled(str(tmp_path), "") == []


def test_only_the_number_of_a_dossier_is_kept_on_the_workstation(tmp_path):
    recents.remember(str(tmp_path), "gard", "5")
    assert json.loads((tmp_path / recents.FILE).read_text()) == {"gard": ["5"]}


def test_the_memory_is_bounded_and_survives_an_unreadable_file(tmp_path):
    (tmp_path / recents.FILE).write_text("{pas du json")
    for number in range(recents.KEPT + 3):
        recents.remember(str(tmp_path), "gard", number)
    assert len(recents.handled(str(tmp_path), "gard")) == recents.KEPT


def test_dossiers_handled_at_the_same_time_are_all_kept(tmp_path):
    threads = [threading.Thread(target=recents.remember, args=(str(tmp_path), "gard", n))
               for n in range(recents.KEPT)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(recents.handled(str(tmp_path), "gard")) == [str(n) for n in range(recents.KEPT)]


def test_a_dossier_without_a_number_is_not_listed():
    assert recents.merged([], [{"identite": {}}], [A]) == [A]


def test_the_agent_s_dossiers_come_first_marked_and_none_twice():
    listed = recents.merged([B], [A, B], [C, A])
    assert [d["id"] for d in listed] == [2, 1, 3]
    assert [bool(d.get(recents.MARK)) for d in listed] == [True, True, False]
    assert recents.MARK not in C                      # la réponse reçue n'est pas modifiée


class _Client:
    prefecture = "gard"

    def __init__(self, mine, others, readable):
        self._mine, self._others, self._readable = mine, others, readable
        self.read = []

    def recents(self, mine=False):
        return list(self._mine if mine else self._others)

    def dossier(self, dossier_id):
        self.read.append(dossier_id)
        api.safe_id(dossier_id)
        if dossier_id not in self._readable:
            raise api.EloignementError(404, "dossier introuvable")
        return self._readable[dossier_id]


def _recent(monkeypatch, client, handled):
    session = SimpleNamespace(require=lambda: None, client=client,
                              handled_dossiers=lambda: list(handled))
    monkeypatch.setattr(tools, "get_session", lambda _shell: session)
    result = tools.dossiers_recents(SimpleNamespace(shell=object()), {})
    return result.data["dossiers"]


def test_a_dossier_handled_here_is_listed_first_even_if_eloignement_did_not_return_it(monkeypatch):
    old = {"id": 40, "statut_detaille": "en_instruction"}
    client = _Client(mine=[A], others=[B], readable={"40": old})
    listed = _recent(monkeypatch, client, handled=["40", "2"])
    assert [d["id"] for d in listed] == [40, 2, 1]
    assert all(d[recents.MARK] for d in listed)
    assert client.read == ["40"]                      # le n° 2 était déjà rendu


def test_a_handled_dossier_now_archived_or_gone_is_left_out(monkeypatch):
    archived = {"id": 41, "statut_detaille": "archive"}
    client = _Client(mine=[], others=[C], readable={"41": archived})
    listed = _recent(monkeypatch, client, handled=["41", "42"])
    assert [d["id"] for d in listed] == [3]


def test_a_tampered_memory_file_costs_only_its_own_lines(monkeypatch):
    client = _Client(mine=[], others=[C], readable={"7": A})
    listed = _recent(monkeypatch, client, handled=["../../admin", "1?x=1", "7"])
    assert [d["id"] for d in listed] == [1, 3]

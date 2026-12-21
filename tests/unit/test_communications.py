"""Communications du Device Management : ce que le poste montre, ce qu'il
retient avoir lu, et les acquittements qu'il doit encore au Device Management.
"""

import os
import threading

import pytest

from src.mirai import local_config
from src.mirai.shell.communications import ACKS_FILE, Communications

DM = "https://dm.example"
OTHER_DM = "https://autre-dm.example"


def _item(identifier, kind="announcement", body="Texte."):
    return {"id": identifier, "type": kind, "title": f"Titre {identifier}", "body": body,
            "priority": "normal"}


def _answer(*items):
    return {"meta": {"schema_version": 2}, "config": {}, "communications": list(items)}


def _device(tmp_path, *items):
    """Configuration locale d'un poste dont l'instantané liste `items`."""
    config = local_config.LocalConfig(str(tmp_path), [])
    if items:
        config.save_dm_snapshot(_answer(*items))
    return config


def _shown(process, config, base=DM):
    return [item["id"] for item in process.to_show(config, base)]


def _on_disk(config):
    return local_config.read_json(os.path.join(config.dir, ACKS_FILE))


class _Dm:
    """Device Management qui répond `status` à chaque acquittement ; `None`
    tient lieu de panne réseau ou de paire relais absente."""

    def __init__(self, status=200):
        self.status = status
        self.received = []
        self.threads = []

    def send(self, identifier):
        self.received.append(identifier)
        self.threads.append(threading.current_thread())
        return self.status


def _settle():
    for thread in threading.enumerate():
        if thread.name == "mirai-acks":
            thread.join(5)


def _read(process, config, dm, *identifiers, base=DM):
    """L'utilisateur a lu ces communications et fermé le dialogue."""
    process.acknowledge(config, base, list(identifiers), dm.send)
    _settle()


def _next_config(process, config, dm, *items, base=DM):
    """Le Device Management `base` répond à /config en listant `items`."""
    process.answered(config, base, list(items), dm.send)
    _settle()


def test_announcements_alerts_and_changelogs_are_shown_in_the_served_order(tmp_path):
    """Un sondage, un type inconnu et une entrée sans identifiant ne sont pas
    montrés : le poste ne saurait ni y répondre ni les acquitter."""
    config = _device(
        tmp_path, _item(3, "alert"), _item(8, "survey"), _item(1, "announcement"),
        _item(5, "inconnu"), {"type": "alert", "title": "Sans identifiant"},
        _item(2, "changelog"), "pas une communication")

    assert Communications().to_show(config, DM) == [
        {"id": 3, "title": "Titre 3", "body": "Texte."},
        {"id": 1, "title": "Titre 1", "body": "Texte."},
        {"id": 2, "title": "Titre 2", "body": "Texte."}]


def test_a_device_that_never_reached_the_device_management_shows_nothing(tmp_path):
    assert Communications().to_show(_device(tmp_path), DM) == []


def test_the_last_answer_of_this_process_wins_over_the_snapshot(tmp_path):
    config = _device(tmp_path, _item(1))
    process = Communications()
    assert _shown(process, config) == [1]

    _next_config(process, config, _Dm(), _item(2))

    assert _shown(process, config) == [2]


def test_an_answer_without_communications_keeps_the_last_ones(tmp_path):
    """Une réponse d'un autre schéma ne porte pas ce bloc : elle n'efface pas
    ce que le Device Management avait à dire."""
    config = _device(tmp_path)
    process = Communications()
    _next_config(process, config, _Dm(), _item(1))

    process.answered(config, DM, None, _Dm().send)

    assert _shown(process, config) == [1]


def test_a_communication_read_here_is_not_shown_again(tmp_path):
    """Tant que l'instantané la liste et que l'acquittement n'est pas arrivé,
    d'un redémarrage à l'autre."""
    config = _device(tmp_path, _item(1), _item(2))
    process = Communications()

    _read(process, config, _Dm(status=500), 1, 2)

    assert _shown(process, config) == []
    assert _shown(Communications(), config) == []


def test_a_page_never_reached_comes_back(tmp_path):
    config = _device(tmp_path, _item(1), _item(2))
    process = Communications()

    _read(process, config, _Dm(), 1)

    assert _shown(process, config) == [2]


def test_the_acknowledgement_leaves_without_holding_the_caller(tmp_path):
    """L'envoi part dans un autre thread : la palette s'ouvre pendant que le
    Device Management tarde à répondre."""
    config = _device(tmp_path, _item(1))
    answered = threading.Event()
    dm = _Dm()

    def slow_send(identifier):
        answered.wait(5)
        return dm.send(identifier)

    Communications().acknowledge(config, DM, [1], slow_send)
    returned_before_the_answer = dm.received == []
    answered.set()
    _settle()

    assert returned_before_the_answer
    assert dm.received == [1]
    assert dm.threads[0] is not threading.current_thread()


@pytest.mark.parametrize("status, sent_again", [
    (200, False), (204, False), (400, False), (403, False), (404, False),
    (401, True), (307, True), (500, True), (503, True), (None, True)])
def test_an_acknowledgement_is_sent_again_until_the_device_management_has_ruled(
        tmp_path, status, sent_again):
    """Accepté ou refusé pour de bon, il quitte la boîte d'envoi ; sur un refus
    de la paire relais, une erreur du serveur ou une panne réseau, il repart
    après le /config suivant."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    dm = _Dm(status)
    _read(process, config, dm, 1)
    dm.status = 200

    _next_config(process, config, dm, _item(1))
    _next_config(process, config, dm, _item(1))

    assert dm.received == ([1, 1] if sent_again else [1])


def test_a_kept_acknowledgement_leaves_after_a_restart(tmp_path):
    config = _device(tmp_path, _item(1))
    dm = _Dm(status=503)
    _read(Communications(), config, dm, 1)
    dm.status = 200

    _next_config(Communications(), config, dm, _item(1))

    assert dm.received == [1, 1]


@pytest.mark.parametrize("status, attempts", [(None, [1]), (401, [1]), (500, [1, 2])])
def test_a_device_management_that_cannot_take_acknowledgements_is_not_insisted_on(
        tmp_path, status, attempts):
    """Sans réponse, ou paire relais refusée, les suivants auraient le même
    sort : la passe s'arrête. Une erreur du serveur peut ne tenir qu'à une
    communication : les autres sont tentées."""
    config = _device(tmp_path, _item(1), _item(2))
    dm = _Dm(status)

    _read(Communications(), config, dm, 1, 2)

    assert dm.received == attempts


def test_the_file_holds_identifiers_and_no_text(tmp_path):
    config = _device(tmp_path, _item(1, body="Maintenance samedi."), _item(2))

    _read(Communications(), config, _Dm(status=500), 1)

    assert _on_disk(config) == {"dm": DM, "seen": [1], "pending": [1]}


def test_a_device_without_communications_has_no_file(tmp_path):
    config = _device(tmp_path)

    _next_config(Communications(), config, _Dm())

    assert not os.path.exists(os.path.join(config.dir, ACKS_FILE))


def test_another_device_management_is_owed_nothing(tmp_path):
    """Les identifiants sont ceux d'un Device Management : après une bascule,
    rien de l'ancien n'est envoyé au nouveau, et sa communication de même
    numéro est montrée."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    _read(process, config, _Dm(status=500), 1)
    other = _Dm()

    _next_config(process, config, other, _item(1), base=OTHER_DM)

    assert other.received == []
    assert _on_disk(config) == {"dm": OTHER_DM, "seen": [], "pending": []}
    assert _shown(process, config, base=OTHER_DM) == [1]


def test_a_communication_the_device_management_no_longer_lists_is_forgotten(tmp_path):
    """Le poste ne garde pas indéfiniment ce qu'il a lu : un numéro que le
    Device Management réattribue plus tard désigne une autre communication."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    dm = _Dm()
    _read(process, config, dm, 1)

    _next_config(process, config, dm)
    _next_config(process, config, dm, _item(1))

    assert _shown(process, config) == [1]


def test_a_read_communication_stays_read_while_its_acknowledgement_waits(tmp_path):
    """Une réponse qui ne la liste pas ne dit pas que le Device Management a
    reçu l'acquittement."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    dm = _Dm(status=None)
    _read(process, config, dm, 1)

    _next_config(process, config, dm)
    _next_config(process, config, dm, _item(1))

    assert _shown(process, config) == []

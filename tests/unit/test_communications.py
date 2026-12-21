"""Communications du Device Management : ce que le poste montre, ce qu'il
retient avoir lu, et les acquittements qu'il doit encore au Device Management.
"""

import os
import threading

import pytest

from src.mirai import local_config
from src.mirai.shell.communications import ACKS_FILE, SEEN_KEPT, Communications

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
        self.asked_at = []

    def send(self, identifier):
        self.received.append(identifier)
        self.threads.append(threading.current_thread())
        return self.status

    def sender(self, base):
        self.asked_at.append(base)
        return self.send


class _SlowDm(_Dm):
    """Device Management dont la réponse n'arrive qu'une fois `answer()` appelé."""

    def __init__(self, status=200):
        super().__init__(status)
        self.asked = threading.Event()
        self._answers = threading.Event()

    def send(self, identifier):
        self.asked.set()
        self._answers.wait(5)
        return super().send(identifier)

    def answer(self):
        self._answers.set()
        _settle()


def _settle():
    for thread in threading.enumerate():
        if thread.name == "mirai-acks":
            thread.join(5)


def _close_dialog(process, config, dm, *identifiers, base=DM):
    """Le dialogue s'est ouvert sur ce que le poste avait à montrer, et
    l'utilisateur le ferme après avoir lu ces communications."""
    process.to_show(config, base)
    process.acknowledge(config, base, list(identifiers), dm.sender)


def _read(process, config, dm, *identifiers, base=DM):
    _close_dialog(process, config, dm, *identifiers, base=base)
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


@pytest.mark.parametrize("identifier", [True, "", 1.5, [1], None])
def test_a_communication_whose_identifier_cannot_be_acknowledged_is_not_shown(
        tmp_path, identifier):
    config = _device(tmp_path, _item(identifier), _item(2))

    assert _shown(Communications(), config) == [2]


def test_string_and_integer_identifiers_are_both_shown(tmp_path):
    config = _device(tmp_path, _item("note/7 bis"), _item(7))

    assert _shown(Communications(), config) == ["note/7 bis", 7]


def test_a_communication_without_title_or_body_is_shown_with_empty_text(tmp_path):
    config = _device(tmp_path, {"id": 1, "type": "announcement", "title": None, "body": None})

    assert Communications().to_show(config, DM) == [{"id": 1, "title": "", "body": ""}]


def test_a_device_that_never_reached_the_device_management_shows_nothing(tmp_path):
    assert Communications().to_show(_device(tmp_path), DM) == []


def test_the_last_answer_of_this_process_wins_over_the_snapshot(tmp_path):
    config = _device(tmp_path, _item(1))
    process = Communications()
    assert _shown(process, config) == [1]

    _next_config(process, config, _Dm(), _item(2))

    assert _shown(process, config) == [2]


@pytest.mark.parametrize("base", [DM, OTHER_DM])
def test_an_answer_without_communications_leaves_nothing_to_show(tmp_path, base):
    """Une réponse d'un autre schéma ne porte pas ce bloc : rien de ce qu'une
    réponse précédente annonçait, de ce Device Management ou d'un autre, n'est
    montré, comme après un redémarrage."""
    config = _device(tmp_path)
    process = Communications()
    _next_config(process, config, _Dm(), _item(1))

    process.answered(config, base, None, _Dm().send)

    assert _shown(process, config, base=base) == []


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


@pytest.mark.parametrize("status", [200, None])
def test_a_read_communication_stays_read_when_the_device_management_stops_listing_it(
        tmp_path, status):
    """Une liste servie vide ne dit pas que la communication a disparu : le
    Device Management la sert de nouveau dès que son acquittement lui manque."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    dm = _Dm(status)
    _read(process, config, dm, 1)

    _next_config(process, config, dm)
    _next_config(process, config, dm, _item(1))

    assert _shown(process, config) == []


def test_the_acknowledgement_leaves_without_holding_the_caller(tmp_path):
    """L'envoi part dans un autre thread : la palette s'ouvre pendant que le
    Device Management tarde à répondre."""
    config = _device(tmp_path, _item(1))
    dm = _SlowDm()

    _close_dialog(Communications(), config, dm, 1)
    returned_before_the_answer = dm.received == []
    dm.answer()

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


def test_a_communication_read_while_others_are_being_sent_is_acknowledged_too(tmp_path):
    """Le dialogue se referme pendant qu'un envoi attend la réponse du Device
    Management : le nouvel acquittement part à la suite, sans attendre le
    /config suivant."""
    config = _device(tmp_path, _item(1), _item(2))
    process = Communications()
    dm = _SlowDm()
    _close_dialog(process, config, dm, 1)
    assert dm.asked.wait(5)

    _close_dialog(process, config, dm, 2)
    dm.answer()

    assert dm.received == [1, 2]
    assert _on_disk(config)["pending"] == []


def test_the_file_holds_identifiers_and_no_text(tmp_path):
    config = _device(tmp_path, _item(1, body="Maintenance samedi."), _item(2))

    _read(Communications(), config, _Dm(status=500), 1)

    assert _on_disk(config) == {"dm": DM, "pending": [1], "seen": {DM: [1]}}


def test_a_device_without_communications_has_no_file(tmp_path):
    config = _device(tmp_path)

    _next_config(Communications(), config, _Dm())

    assert not os.path.exists(os.path.join(config.dir, ACKS_FILE))


def test_a_file_that_cannot_be_understood_counts_as_empty(tmp_path):
    config = _device(tmp_path, _item(1), _item(2))
    local_config.write_json_atomic(os.path.join(config.dir, ACKS_FILE),
                                   {"dm": 4, "pending": "1", "seen": [1, 2]})
    process = Communications()
    assert _shown(process, config) == [1, 2]

    _read(process, config, _Dm(), 1)

    assert _shown(process, config) == [2]


def _already_read(config, *identifiers):
    """Le fichier d'un poste qui a déjà lu ces communications du Device Management."""
    local_config.write_json_atomic(os.path.join(config.dir, ACKS_FILE),
                                   {"dm": DM, "pending": [], "seen": {DM: list(identifiers)}})


def test_the_oldest_identifiers_read_are_forgotten_once_no_longer_listed(tmp_path):
    """Le fichier ne grossit pas sans fin : au-delà de SEEN_KEPT identifiants
    lus, les plus anciens que le Device Management ne liste plus sont oubliés."""
    older = list(range(1, SEEN_KEPT + 1))
    config = _device(tmp_path, _item(SEEN_KEPT + 1))
    _already_read(config, *older)

    _read(Communications(), config, _Dm(), SEEN_KEPT + 1)

    assert _on_disk(config)["seen"][DM] == older[1:] + [SEEN_KEPT + 1]


def test_a_communication_still_listed_stays_read_however_many_others_are_read(tmp_path):
    """Son acquittement a été refusé ou n'est jamais arrivé : le Device
    Management la liste toujours, et le poste oublie une autre à sa place."""
    older = list(range(1, SEEN_KEPT + 1))
    config = _device(tmp_path, _item(1), _item(SEEN_KEPT + 1))
    _already_read(config, *older)
    process = Communications()

    _read(process, config, _Dm(), SEEN_KEPT + 1)

    assert _shown(process, config) == []
    assert _on_disk(config)["seen"][DM] == [1] + older[2:] + [SEEN_KEPT + 1]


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
    assert _on_disk(config) == {"dm": OTHER_DM, "pending": [], "seen": {DM: [1]}}
    assert _shown(process, config, base=OTHER_DM) == [1]


def test_an_outbox_left_for_another_device_management_is_not_sent_to_the_one_read(tmp_path):
    """La boîte d'envoi qu'un autre Device Management a laissée sur le disque
    ne part pas vers celui dont les communications viennent d'être lues."""
    config = _device(tmp_path, _item(1))
    local_config.write_json_atomic(os.path.join(config.dir, ACKS_FILE),
                                   {"dm": OTHER_DM, "pending": [9], "seen": {}})
    dm = _Dm()

    _read(Communications(), config, dm, 1)

    assert dm.received == [1]
    assert (_on_disk(config)["dm"], _on_disk(config)["pending"]) == (DM, [])


def test_what_was_read_stays_read_when_the_device_comes_back_to_a_device_management(tmp_path):
    """Un aller-retour entre deux Device Management ne remontre rien de ce que
    l'utilisateur a lu chez l'un ou chez l'autre."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    first, second = _Dm(), _Dm()
    _read(process, config, first, 1)
    _next_config(process, config, second, _item(1), _item(2), base=OTHER_DM)
    _read(process, config, second, 1, base=OTHER_DM)

    _next_config(process, config, first, _item(1), _item(2))
    back_to_the_first = _shown(process, config)
    _next_config(process, config, second, _item(1), _item(2), base=OTHER_DM)

    assert back_to_the_first == [2]
    assert _shown(process, config, base=OTHER_DM) == [2]


def test_the_acknowledgement_is_owed_to_the_device_management_whose_communications_were_read(
        tmp_path):
    """Un autre Device Management a répondu pendant que le dialogue était
    ouvert : il ne reçoit rien, et sa communication de même numéro reste à
    montrer."""
    config = _device(tmp_path)
    process = Communications()
    first, second = _Dm(), _Dm()
    _next_config(process, config, first, _item(1))
    assert _shown(process, config) == [1]

    _next_config(process, config, second, _item(1), base=OTHER_DM)
    process.acknowledge(config, OTHER_DM, [1], second.sender)
    _settle()

    assert (first.received, second.received, second.asked_at) == ([], [], [])
    assert _shown(process, config, base=OTHER_DM) == [1]
    assert (_on_disk(config)["pending"], _on_disk(config)["seen"]) == ([], {DM: [1]})


def test_an_answer_arriving_after_a_switch_leaves_the_outbox_of_the_new_device_management(
        tmp_path):
    """L'envoi vers l'ancien Device Management se termine alors que la boîte
    d'envoi appartient déjà au nouveau : ce qu'elle doit au nouveau y reste,
    même sous un numéro que l'ancien vient d'accepter, et ne part pas chez
    l'ancien."""
    config = _device(tmp_path, _item(1))
    process = Communications()
    first, second = _SlowDm(), _Dm(status=500)
    _close_dialog(process, config, first, 1)
    assert first.asked.wait(5)
    process.answered(config, OTHER_DM, [_item(1), _item(7)], second.send)
    _close_dialog(process, config, second, 1, 7, base=OTHER_DM)

    first.answer()

    assert first.received == [1]
    assert _on_disk(config) == {
        "dm": OTHER_DM, "pending": [1, 7], "seen": {DM: [1], OTHER_DM: [1, 7]}}


def test_a_device_management_is_the_same_however_its_address_is_written(tmp_path):
    config = _device(tmp_path, _item(1))
    process = Communications()
    dm = _Dm(status=500)
    _read(process, config, dm, 1)

    _next_config(process, config, dm, _item(1), base="https://DM.example/")

    assert _shown(process, config, base="https://DM.example/") == []
    assert dm.received == [1, 1]


def test_a_device_management_that_has_not_answered_yet_is_owed_nothing(tmp_path):
    """Le poste s'est tourné vers un autre Device Management, qui n'a pas
    encore répondu : ce qui est montré vient du précédent, et le nouveau ne
    reçoit pas d'acquittement pour une communication qu'il n'a pas servie."""
    config = _device(tmp_path)
    process = Communications()
    first, second = _Dm(), _Dm()
    _next_config(process, config, first, _item(1))

    _read(process, config, second, 1, base=OTHER_DM)

    assert (first.received, second.received) == ([], [])
    assert _on_disk(config)["seen"] == {DM: [1]}


def test_entries_of_the_outbox_that_are_no_identifiers_are_not_sent(tmp_path):
    """Un fichier retouché à la main : seuls des entiers et des textes désignent
    une communication."""
    config = _device(tmp_path, _item(1))
    local_config.write_json_atomic(
        os.path.join(config.dir, ACKS_FILE),
        {"dm": DM, "pending": [float("nan"), True, None, [3], "", 5], "seen": {}})
    dm = _Dm()

    _next_config(Communications(), config, dm, _item(1))

    assert dm.received == [5]
    assert _on_disk(config)["pending"] == []

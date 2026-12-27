"""Synchro Astro dans Calc : interrupteur, entrée de menu, adresse par défaut,
extension autonome installée en même temps."""

import json
import os
from types import SimpleNamespace

import pytest

from src.mirai.core import astro_synchro as astro
from src.mirai.core import entry
from src.mirai.i18n import t as _t
from src.mirai.vendor import astro_synchro as vendor
from tests.stubs.fake_astro import (
    AstroShell,
    FakeMenuRegistry,
    FakeSpreadsheet,
    FakeWorkbook,
)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
ON = {"astro_synchro": True}
OFF = {"astro_synchro": False}


@pytest.fixture
def launches(monkeypatch):
    """Les documents remis à la macro, à la place de la macro."""
    seen = []
    monkeypatch.setattr(vendor, "synchroniser", lambda *args: seen.append(args))
    return seen


@pytest.fixture
def workbook(monkeypatch):
    """Un classeur en mémoire, synchronisé par la vraie macro jusqu'au réseau."""
    book = FakeWorkbook()
    monkeypatch.setattr(vendor, "ClasseurUno", lambda _document: book)
    monkeypatch.setattr(vendor, "synchroniser", lambda *_args: vendor.lancer(book))
    return book


@pytest.fixture(autouse=True)
def property_value(monkeypatch):
    monkeypatch.setattr(astro, "PropertyValue", SimpleNamespace)


# -- l'interrupteur --

def test_the_package_declares_the_switch_off():
    with open(os.path.join(_REPO_ROOT, "dm-config.json"), encoding="utf-8") as fh:
        default = json.load(fh)["default"]
    assert default["featureToggles"]["astro_synchro"] is False
    assert default["astro_url"] == ""


@pytest.mark.parametrize("features", [OFF, {}, None])
def test_switch_off_means_the_command_does_nothing(features, launches):
    shell = AstroShell(features=features)
    assert astro.run(shell, FakeSpreadsheet()) is None
    assert launches == []


def test_command_from_the_shell_with_switch_off_does_nothing(launches):
    job = SimpleNamespace(get_config=lambda key, default=None: default, _log=lambda _m: None)
    assert entry.synchronize_astro(job, FakeSpreadsheet()) is None
    assert launches == []


def test_switch_on_hands_the_spreadsheet_to_the_macro(launches):
    document = FakeSpreadsheet()
    assert astro.run(AstroShell(features=ON), document) is None
    assert launches == [(document,)]


def test_outside_a_spreadsheet_the_agent_is_told_and_nothing_runs(launches):
    writer = SimpleNamespace(supportsService=lambda _name: False)
    assert astro.run(AstroShell(features=ON), writer) == _t("astro.need_spreadsheet")
    assert astro.run(AstroShell(features=ON), None) == _t("astro.need_spreadsheet")
    assert launches == []


# -- l'extension autonome --

def test_the_standalone_extension_installed_too_is_said_and_nothing_runs(launches):
    shell = AstroShell(features=ON, extensions=[("fr.gouv.interieur.mirai", "0.4"),
                                                 ("fr.astree.synchro-suivi", "0.1")])
    assert astro.run(shell, FakeSpreadsheet()) == _t("astro.standalone_installed")
    assert launches == []


def test_an_unreadable_extension_registry_does_not_block_the_synchro(launches):
    shell = AstroShell(features=ON)
    shell.uno_ctx = SimpleNamespace(getValueByName=lambda _name: 1 / 0)
    astro.run(shell, FakeSpreadsheet())
    assert len(launches) == 1


# -- l'adresse par défaut --

def test_the_default_address_fills_b4_of_the_tab_the_macro_creates(workbook):
    shell = AstroShell({"astro_url": "https://astro.invalid/"}, features=ON)
    astro.run(shell, FakeSpreadsheet())
    assert workbook.sheets["Astro"].cells[(4, 1)] == "https://astro.invalid"


def test_the_default_address_fills_an_empty_b4_before_the_macro_reads_it(workbook):
    workbook.creer_feuille("Astro").ecrire(3, 1, "jeton-fictif")
    seen = []
    vendor_launch = vendor.synchroniser

    def launch(*args):
        seen.append(workbook.sheets["Astro"].cells.get((4, 1)))
        return vendor_launch(*args)

    vendor.synchroniser = launch
    astro.run(AstroShell({"astro_url": "https://astro.invalid"}, features=ON), FakeSpreadsheet())
    assert seen == ["https://astro.invalid"]


def test_an_address_typed_by_the_agent_is_never_replaced(workbook):
    workbook.creer_feuille("Astro").ecrire(4, 1, "https://saisie.invalid")
    astro.run(AstroShell({"astro_url": "https://astro.invalid"}, features=ON), FakeSpreadsheet())
    assert workbook.sheets["Astro"].cells[(4, 1)] == "https://saisie.invalid"


@pytest.mark.parametrize("value", ["", None, "file:///etc/passwd", "astro.invalid", 12])
def test_without_a_usable_default_address_b4_stays_empty(workbook, value):
    astro.run(AstroShell({"astro_url": value}, features=ON), FakeSpreadsheet())
    assert workbook.sheets["Astro"].cells.get((4, 1)) is None


# -- ce qui se journalise --

def test_a_failure_is_logged_by_its_name_only(monkeypatch):
    def fail(*_args):
        raise RuntimeError("cellule : DUPONT Camille")

    monkeypatch.setattr(vendor, "synchroniser", fail)
    shell = AstroShell(features=ON)
    assert astro.run(shell, FakeSpreadsheet()) == _t("astro.failed", error="RuntimeError")
    assert "DUPONT" not in "\n".join(shell.logs)
    assert "RuntimeError" in "\n".join(shell.logs)


def test_telemetry_carries_a_duration_and_a_status_only(launches):
    shell = AstroShell({"astro_url": "https://astro.invalid"}, features=ON)
    astro.run(shell, FakeSpreadsheet())
    (name, attributes), = shell.telemetry_events
    assert name == "AstroSynchro"
    assert sorted(attributes) == ["astro.duration_ms", "astro.status"]
    assert attributes["astro.status"] == "done"


# -- l'entrée de menu --

def test_switch_on_adds_the_entry_to_the_mirai_menu_of_calc():
    shell = AstroShell(features=ON)
    assert astro.sync_menu(shell) is True
    node = shell.menu.entries[astro.MENU_NODE]
    assert node.values["URL"] == "service:fr.gouv.interieur.mirai.do?AstroSynchro&src=menu"
    assert node.values["Title"] == _t("addon.astro_synchro")
    assert node.values["Context"] == "com.sun.star.sheet.SpreadsheetDocument"
    assert node.values["Target"] == "_self"
    assert shell.menu.opened == [astro.MENU_PATH]
    assert shell.menu.commits == 1
    assert shell.config["astro_synchro_menu"] is True


def test_switch_off_removes_the_entry_it_once_added():
    menu = FakeMenuRegistry({astro.MENU_NODE: object()})
    shell = AstroShell({"astro_synchro_menu": True}, features=OFF, menu=menu)
    assert astro.sync_menu(shell) is True
    assert menu.entries == {} and menu.commits == 1
    assert shell.config["astro_synchro_menu"] is False


def test_switch_never_turned_on_leaves_the_registry_untouched():
    shell = AstroShell(features=OFF)
    assert astro.sync_menu(shell) is False
    assert shell.menu.opened == [] and shell.menu.entries == {}


def test_the_menu_waits_for_the_device_management_answer():
    menu = FakeMenuRegistry({astro.MENU_NODE: object()})
    shell = AstroShell({"astro_synchro_menu": True}, features=None, menu=menu)
    assert astro.sync_menu(shell) is False
    assert menu.opened == [] and astro.MENU_NODE in menu.entries


def test_a_menu_already_in_step_is_not_written_again():
    shell = AstroShell({"astro_synchro_menu": True}, features=ON)
    assert astro.sync_menu(shell) is False
    assert shell.menu.opened == []


def test_a_document_event_brings_the_menu_in_step_with_the_switch():
    features = {"astro_synchro": True}
    menu = FakeMenuRegistry()
    config = {}
    job = SimpleNamespace(
        get_config=lambda key, default=None: config.get(key, default),
        set_config=config.__setitem__, _log=lambda _m: None, _features_cache=features,
        ctx=AstroShell(menu=menu).uno_ctx)
    entry.on_document_event(job, ())
    assert astro.MENU_NODE in menu.entries

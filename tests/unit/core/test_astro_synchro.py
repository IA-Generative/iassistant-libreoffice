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
def panels(monkeypatch):
    """Les volets ouverts, à la place du volet."""
    from src.mirai.ui import astro as panel
    opened = []
    monkeypatch.setattr(panel, "open_panel", lambda shell, doc: opened.append((shell, doc)))
    return opened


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
def test_switch_off_means_the_command_says_nothing_and_opens_nothing(features):
    assert astro.refusal(AstroShell(features=features), FakeSpreadsheet()) == ""


def test_command_from_the_shell_with_switch_off_opens_no_panel(panels):
    job = SimpleNamespace(get_config=lambda key, default=None: default, _log=lambda _m: None)
    assert entry.synchronize_astro(job, FakeSpreadsheet()) is None
    assert panels == []


def test_switch_on_opens_the_panel_on_the_spreadsheet(panels):
    document = FakeSpreadsheet()
    job = SimpleNamespace(
        get_config=lambda key, default=None: default, _log=lambda _m: None,
        _features_cache=ON, ctx=AstroShell().uno_ctx)
    entry.synchronize_astro(job, document)
    assert [doc for _shell, doc in panels] == [document]


def test_outside_a_spreadsheet_the_agent_is_told():
    writer = SimpleNamespace(supportsService=lambda _name: False)
    assert astro.refusal(AstroShell(features=ON), writer) == _t("astro.need_spreadsheet")
    assert astro.refusal(AstroShell(features=ON), None) == _t("astro.need_spreadsheet")


def test_a_refusal_is_shown_to_the_agent_and_opens_no_panel(panels):
    shown = []
    job = SimpleNamespace(
        get_config=lambda key, default=None: default, _log=lambda _m: None,
        _features_cache=ON, ctx=AstroShell().uno_ctx,
        _show_message=lambda title, message: shown.append((title, message)))
    entry.synchronize_astro(job, None)
    assert shown == [(_t("astro.title"), _t("astro.need_spreadsheet"))]
    assert panels == []


# -- l'extension autonome --

def test_the_standalone_extension_installed_too_is_said_and_nothing_opens():
    shell = AstroShell(features=ON, extensions=[("fr.gouv.interieur.mirai", "0.4"),
                                                 ("fr.astree.synchro-suivi", "0.1")])
    assert astro.refusal(shell, FakeSpreadsheet()) == _t("astro.standalone_installed")


def test_an_unreadable_extension_registry_does_not_block_the_panel():
    shell = AstroShell(features=ON)
    shell.uno_ctx = SimpleNamespace(getValueByName=lambda _name: 1 / 0)
    assert astro.refusal(shell, FakeSpreadsheet()) is None


# -- l'adresse par défaut --

def test_the_default_address_fills_an_empty_cell():
    workbook = FakeWorkbook()
    vendor.lancer(workbook)
    shell = AstroShell({"astro_url": "https://astro.invalid/"}, features=ON)
    assert astro.prefill_address(workbook, astro.default_address(shell)) is True
    assert vendor.Reglages(workbook).texte(vendor.ADRESSE) == "https://astro.invalid"


def test_an_address_typed_by_the_agent_is_never_replaced():
    workbook = FakeWorkbook()
    vendor.lancer(workbook)
    vendor.Reglages(workbook).ecrire(vendor.ADRESSE, "https://saisie.invalid")
    assert astro.prefill_address(workbook, "https://astro.invalid") is False
    assert vendor.Reglages(workbook).texte(vendor.ADRESSE) == "https://saisie.invalid"


def test_without_the_astro_tab_no_address_is_written():
    workbook = FakeWorkbook()
    assert astro.prefill_address(workbook, "https://astro.invalid") is False
    assert workbook.sheets == {}


@pytest.mark.parametrize("value", ["", None, "file:///etc/passwd", "astro.invalid", 12])
def test_an_unusable_default_address_is_ignored(value):
    assert astro.default_address(AstroShell({"astro_url": value})) == ""


# -- l'entrée de menu --

@pytest.fixture(autouse=True)
def _fresh_launch():
    """Chaque test part d'un LibreOffice qui vient d'être lancé."""
    astro._posed[0] = False
    yield
    astro._posed[0] = False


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


def test_a_menu_already_in_step_is_read_once_and_not_written():
    menu = FakeMenuRegistry({astro.MENU_NODE: object()})
    shell = AstroShell({"astro_synchro_menu": True}, features=ON, menu=menu)
    assert astro.sync_menu(shell) is False
    assert astro.sync_menu(shell) is False
    assert menu.opened == [astro.MENU_PATH] and menu.commits == 0


def test_an_entry_lost_when_the_extension_was_replaced_is_put_back():
    """Le poste se souvient d'avoir posé l'entrée, mais le registre ne l'a plus."""
    shell = AstroShell({"astro_synchro_menu": True}, features=ON)
    assert astro.sync_menu(shell) is True
    assert astro.MENU_NODE in shell.menu.entries and shell.menu.commits == 1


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

"""
Headless unit tests for Update & Feature Toggling (schema_version=2).
Feature flags seen through an action, then the update tests of the test cahier
(TC-LO-05, TC-LO-06 and TC-LO-08 to TC-LO-13).

Run with:
    pytest tests/unit/test_update_features.py -v --tb=short
"""
import hashlib
import json
import os
import sys
import threading
import urllib.error
from unittest.mock import MagicMock

import pytest

# ── Stubs must be installed before importing entrypoint ──────────────
from tests.stubs.dm_responses import dm_response
from tests.stubs.fake_palette_dialog import FakeDialog
from tests.stubs.helpers import enriched_v2, http_response, make_update_directive, spans_sent
from tests.stubs.uno_stubs import age_dm_snapshot, install, make_job, seed_user_config

install()

from src.mirai import entrypoint, feature_flags, local_config
from src.mirai.core import entry
from src.mirai.shell import runtime as shell_runtime

DM = "https://dm.example"
CONFIG = "/config/config.json"
COLLECTOR = "https://collecteur.example/v1/traces"
ENROLLED = {"enrolled": True, "relay_client_id": "poste-1", "relay_client_key": "cle-1",
            "relay_dm_base": DM, "relay_key_expires_at": 4102444800}
SWITCHED_OFF = "Cette fonction est désactivée par votre administration."
CALC_OFF = enriched_v2(features={"calc_assistant": False})

# ── helpers ──────────────────────────────────────────────────────────

def _dm_job(payload):
    """Job dont le fetch de config reçoit *payload* du DM."""
    job = make_job()
    job._get_config_from_file = MagicMock(side_effect=lambda k, d=None, **kw: {
        "bootstrap_url": "http://localhost:9999",
        "config_path": "/config/lo/config.json",
        "enabled": True,
        "proxy_enabled": False,
    }.get(k, d))
    job._relay_headers = MagicMock(return_value={})
    job._get_extension_version = MagicMock(return_value="1.0.0")
    job._get_lo_version = MagicMock(return_value="24.8.0")
    job._ensure_plugin_uuid = MagicMock(return_value="test-uuid")
    job._persist_bootstrap_config = MagicMock()
    job._schedule_update = MagicMock()
    job._urlopen = MagicMock(return_value=http_response(payload))
    return job


class _Selection:
    def getByIndex(self, _index):
        return self

    def getString(self):
        return ""


class _Document:
    class CurrentController:
        @staticmethod
        def getSelection():
            return _Selection()


class _WriterDocument(_Document):
    Text = object()


class _CalcDocument(_Document):
    Sheets = object()


def _device(tmp_path, network, *responses, **settings):
    """Un poste enrôlé auquel le Device Management répond `responses`, une par
    action puis la dernière indéfiniment ; une exception tient lieu de panne."""
    for response in responses:
        if isinstance(response, Exception):
            network.on("GET", CONFIG, error=response)
        else:
            network.on("GET", CONFIG, response)
    network.on("GET", "/models", {"data": [{"id": "modele"}]})
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False, **ENROLLED, **settings})
    return lambda: make_job(config_dir=str(tmp_path), background_refresh=True)


def _open_assistant(new_job, network, document):
    """L'action « Ouvrir l'assistant » sur `document`, une fois arrivée la
    réponse /config que l'action précédente attendait ; rend les textes des
    boîtes de message que l'action a affichées."""
    network.settle()
    job = new_job()
    services = job.ctx.ServiceManager.createInstanceWithContext.return_value
    services.getCurrentComponent.return_value = document
    job.trigger("OpenAssistant")
    network.settle()
    return [box.args[-1] for box in services.createMessageBox.call_args_list]


def test_an_assistant_switched_off_by_the_device_management_does_not_open(
        tmp_path, network, palette_module):
    """Une fois la coupure de l'assistant de Calc connue, l'action n'ouvre pas la
    palette de Calc et le dit dans une boîte ; celle de Writer reste ouverte."""
    new_job = _device(tmp_path, network, CALC_OFF)
    _open_assistant(new_job, network, _WriterDocument())
    palette_module._open_palette[0] = None

    assert _open_assistant(new_job, network, _WriterDocument()) == []
    assert palette_module._open_palette[0] is not None
    palette_module._open_palette[0] = None

    assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]
    assert palette_module._open_palette[0] is None


def test_an_assistant_switched_off_by_the_device_management_leaves_the_other_open(
        tmp_path, network, palette_module):
    """Une fois la coupure de l'assistant de Writer connue, l'action n'ouvre pas
    la palette de Writer et le dit dans une boîte ; celle de Calc s'ouvre."""
    new_job = _device(tmp_path, network,
                      enriched_v2(features={"writer_assistant": False}))
    _open_assistant(new_job, network, _CalcDocument())
    palette_module._open_palette[0] = None

    assert _open_assistant(new_job, network, _WriterDocument()) == [SWITCHED_OFF]
    assert palette_module._open_palette[0] is None

    assert _open_assistant(new_job, network, _CalcDocument()) == []
    assert palette_module._open_palette[0] is not None


def _announcing(*identifiers):
    return {**enriched_v2(), "communications": [
        {"id": identifier, "type": "announcement", "title": f"Annonce {identifier}",
         "body": "Maintenance samedi.", "priority": "normal"} for identifier in identifiers]}


def _reader(monkeypatch):
    """Le dialogue des communications, tenu par un lecteur qui lit tout ; rend
    les identifiants que chaque ouverture du dialogue lui a présentés."""
    from src.mirai.ui import communications as dialog_module
    presented = []

    def show(_shell, communications):
        presented.append([item["id"] for item in communications])
        return presented[-1]

    monkeypatch.setattr(dialog_module, "show", show)
    return presented


def test_communications_read_at_the_opening_are_acknowledged_and_not_shown_again(
        tmp_path, network, palette_module, monkeypatch):
    """L'acquittement part en arrière-plan, la palette s'ouvre ; à l'ouverture
    suivante le Device Management les liste encore et le dialogue ne revient pas."""
    new_job = _device(tmp_path, network, _announcing(4, 7))
    network.on("POST", "/ack", {"ok": True})
    presented = _reader(monkeypatch)
    _open_assistant(new_job, network, _WriterDocument())

    for _ in range(2):
        palette_module._open_palette[0] = None
        _open_assistant(new_job, network, _WriterDocument())
        assert palette_module._open_palette[0] is not None

    assert presented == [[4, 7]]
    acks = network.requests("POST", "/ack")
    assert sorted(ack.url for ack in acks) == [DM + "/communications/4/ack",
                                                DM + "/communications/7/ack"]
    assert not any(ack.on_main_thread for ack in acks)


def test_an_unenrolled_device_sees_neither_communication_nor_palette(
        tmp_path, network, palette_module, monkeypatch):
    """Le poste sait déjà ce que le Device Management a à dire ; l'enrôlement
    abandonné, l'action s'arrête là : ni dialogue ni palette."""
    new_job = _device(tmp_path, network, _announcing(4), enrolled=False,
                      relay_client_id="", relay_client_key="")
    presented = _reader(monkeypatch)
    new_job().trigger("Documentation")

    _open_assistant(new_job, network, _WriterDocument())

    assert presented == []
    assert palette_module._open_palette[0] is None


# ── TC-LO-05 : fetch v2 schedule_update appelé si action présente ────

def test_lo05_fetch_v2_calls_schedule_update():
    directive = make_update_directive()
    job = _dm_job(enriched_v2(features={}, update=directive))

    job._fetch_config(force=True)

    job._schedule_update.assert_called_once_with(directive)


# ── TC-LO-06 : fetch v2 update=null → schedule_update non appelé ────

def test_lo06_fetch_v2_no_update_directive():
    job = _dm_job(enriched_v2(features={}, update=None))

    job._fetch_config(force=True)

    job._schedule_update.assert_not_called()


def test_a_legacy_response_without_schema_version_schedules_no_update():
    job = _dm_job({"config": {"telemetryEnabled": False}, "update_url": "http://old",
                   "update": make_update_directive()})

    job._fetch_config(force=True)

    job._schedule_update.assert_not_called()


def _restart_libreoffice():
    shell_runtime.reset_for_tests()


def _update_the_extension(tmp_path):
    """Au redémarrage suivant, la version installée n'est plus celle que
    l'empreinte d'installation a enregistrée."""
    path = os.path.join(local_config.data_dir(str(tmp_path)), local_config.INSTALL_STATE_FILE)
    local_config.write_json_atomic(path, {**local_config.read_json(path), "version": "0.0.0"})


@pytest.mark.parametrize("response", [
    dm_response("access_denied"),
    dm_response("flat"),
    {**enriched_v2(), "features": None},
    {**enriched_v2(), "features": ["calc_assistant"]},
    {"meta": {"schema_version": 3}, "config": {}, "features": {}},
], ids=["acces-refuse", "ancien-schema", "bloc-vide", "bloc-qui-n-est-pas-un-objet",
        "autre-schema"])
def test_a_response_without_flags_leaves_the_last_ones_in_place(
        tmp_path, network, palette_module, response):
    """Une réponse sans bloc `features`, ou d'un autre schéma que celui qui le
    définit, ne rallume rien : ce que le Device Management avait coupé le reste,
    d'un redémarrage à l'autre."""
    new_job = _device(tmp_path, network, CALC_OFF, response)
    _open_assistant(new_job, network, _WriterDocument())
    _open_assistant(new_job, network, _WriterDocument())

    assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]
    for _ in range(2):
        _restart_libreoffice()
        assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]


def test_a_flag_absent_from_the_next_response_is_on_again(tmp_path, network, palette_module):
    """Le bloc servi remplace le précédent en entier."""
    new_job = _device(tmp_path, network, CALC_OFF,
                      enriched_v2(features={"document_analysis": False}))
    _open_assistant(new_job, network, _WriterDocument())
    _open_assistant(new_job, network, _WriterDocument())
    palette_module._open_palette[0] = None

    assert _open_assistant(new_job, network, _CalcDocument()) == []
    assert palette_module._open_palette[0] is not None


def test_the_block_served_last_replaces_the_remembered_one_after_a_restart(
        tmp_path, network, palette_module):
    """Le bloc servi remplace le précédent en entier, y compris pour le
    redémarrage hors ligne qui le relit dans l'instantané."""
    new_job = _device(tmp_path, network, CALC_OFF,
                      enriched_v2(features={"document_analysis": False}),
                      urllib.error.URLError("hors ligne"))
    _open_assistant(new_job, network, _WriterDocument())
    _open_assistant(new_job, network, _WriterDocument())
    palette_module._open_palette[0] = None
    network.settle()
    _restart_libreoffice()

    assert _open_assistant(new_job, network, _CalcDocument()) == []
    assert palette_module._open_palette[0] is not None


def test_a_flag_received_in_this_process_wins_over_a_snapshot_that_disagrees(
        tmp_path, network, palette_module):
    """Le flag reçu depuis le démarrage fait foi, même quand l'instantané sur
    disque dit l'inverse et qu'aucune réponse ne peut le remettre à jour."""
    new_job = _device(tmp_path, network, CALC_OFF, urllib.error.URLError("hors ligne"))
    _open_assistant(new_job, network, _WriterDocument())
    palette_module._open_palette[0] = None
    network.settle()
    path = os.path.join(local_config.data_dir(str(tmp_path)), local_config.SNAPSHOT_FILE)
    local_config.write_json_atomic(
        path, {**local_config.read_json(path), "features": {"calc_assistant": True}})

    assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]
    assert palette_module._open_palette[0] is None


def test_what_was_switched_off_stays_off_after_a_restart_without_network(
        tmp_path, network, palette_module):
    """LibreOffice relancé hors ligne lit les flags de l'instantané, quel que
    soit son âge."""
    new_job = _device(tmp_path, network, CALC_OFF, urllib.error.URLError("hors ligne"))
    _open_assistant(new_job, network, _WriterDocument())
    network.settle()
    age_dm_snapshot(str(tmp_path), 3600)
    _restart_libreoffice()

    assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]


def test_what_was_switched_off_stays_off_after_an_update_of_the_extension(
        tmp_path, network, palette_module):
    """Une mise à jour efface l'instantané, pas les flags : relancé hors ligne
    dans sa nouvelle version, LibreOffice garde la fonction coupée."""
    new_job = _device(tmp_path, network, CALC_OFF, urllib.error.URLError("hors ligne"))
    _open_assistant(new_job, network, _WriterDocument())
    network.settle()
    _update_the_extension(tmp_path)
    _restart_libreoffice()

    assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]
    assert local_config.LocalConfig(str(tmp_path), []).dm_settings() == {}


def test_the_fleet_learns_that_a_switched_off_assistant_was_asked_for(
        tmp_path, network, palette_module):
    """Le refus part en télémétrie avec le nom de l'action et celui du flag,
    sans rien du document."""
    network.on("POST", COLLECTOR)
    new_job = _device(tmp_path, network, CALC_OFF,
                      telemetryEnabled=True, telemetryEndpoint=COLLECTOR)
    _open_assistant(new_job, network, _WriterDocument())
    _open_assistant(new_job, network, _CalcDocument())

    spans = spans_sent(network, COLLECTOR)
    refusals = [{key: value for key, value in attributes.items()
                 if not key.startswith("extension.")}
                for name, attributes in spans if name == "FeatureDisabled"]
    assert refusals == [{"action": "OpenAssistant", "feature": "calc_assistant",
                         "plugin.action": "FeatureDisabled", "trigger.source": "user"}]
    assert [name for name, _ in spans if name in ("AssistantOpen", "FeatureDisabled")] \
        == ["AssistantOpen", "FeatureDisabled"]


def test_the_config_section_feature_toggles_do_not_switch_a_function_back_on(
        tmp_path, network, palette_module):
    """Seul le bloc `features` compte : des `featureToggles` dans la section
    `config` de la même réponse ne rallument pas l'assistant coupé."""
    response = enriched_v2(features={"calc_assistant": False})
    response["config"] = {"featureToggles": {"calc_assistant": True}}
    new_job = _device(tmp_path, network, response)
    _open_assistant(new_job, network, _WriterDocument())
    palette_module._open_palette[0] = None

    assert _open_assistant(new_job, network, _CalcDocument()) == [SWITCHED_OFF]
    assert palette_module._open_palette[0] is None


def test_the_menu_actions_outside_the_assistant_ignore_the_flags(
        tmp_path, network, monkeypatch, palette_module):
    """Réglages, À propos, Documentation et Tester le modèle ne se coupent pas."""
    everything_off = enriched_v2(features={name: False for name in feature_flags.FLAGS})
    everything_off["config"] = {"doc_url": "https://doc.example"}
    new_job = _device(tmp_path, network, everything_off)
    assert _open_assistant(new_job, network, _WriterDocument()) == []
    assert _open_assistant(new_job, network, _WriterDocument()) == [SWITCHED_OFF]
    job = new_job()
    ran = []
    monkeypatch.setattr(entrypoint, "open_settings", lambda _job: ran.append("settings"))
    job._show_about_dialog = lambda: ran.append("AboutDialog")
    monkeypatch.setattr(entrypoint, "open_url",
                        lambda _ctx, url: ran.append(("Documentation", url)) or True)
    monkeypatch.setattr(entry, "test_model_capabilities", lambda _job: ran.append("TestModel"))

    for action in ("settings", "AboutDialog", "Documentation", "TestModel"):
        job.trigger(action)
    network.settle()

    assert ran == ["settings", "AboutDialog", ("Documentation", "https://doc.example"),
                   "TestModel"]


# ── TC-LO-08 : update non retriggeré si déjà en cours ───────────────

def test_lo08_update_not_retriggered_if_in_progress():
    job = make_job()
    shell_runtime.get().update_in_progress = True

    called = []

    def fake_perform(directive):
        called.append(directive)

    job._perform_update = fake_perform
    before = set(threading.enumerate())
    job._schedule_update(make_update_directive())
    for thread in set(threading.enumerate()) - before:
        thread.join(5)

    assert called == [], "perform_update should not be called when already in progress"


# ── TC-LO-09 : _perform_update checksum OK → install ────────────────

def test_lo09_perform_update_checksum_ok_stages(fast_clock):
    """checksum OK → l'artefact est stagé (statut 'deferred' rapporté — le
    rapport « installed » n'arrive qu'à la réconciliation post-redémarrage,
    quand la nouvelle version est réellement active). L'install
    réelle est différée au restart-accept — PAS exécutée au staging (sinon on
    double-installerait et clobbererait l'instance en cours)."""
    job = make_job()
    fake_binary = b"fake oxt content"
    expected_checksum = "sha256:" + hashlib.sha256(fake_binary).hexdigest()

    job._get_config_from_file = MagicMock(side_effect=lambda k, d=None, **kw: {
        "bootstrap_url": "http://localhost:9999",
    }.get(k, d))
    job._report_update_status = MagicMock()
    job._install_and_restart_in_process = MagicMock()  # ne doit PAS être appelé au staging

    directive = make_update_directive(
        action="update",
        target="2.0.0",
        checksum=expected_checksum,
        artifact_url="/binaries/lo/2.0.0/mirai.oxt",
    )
    job._urlopen = MagicMock(return_value=http_response(fake_binary))

    job._perform_update(directive)

    statuses = [c.args[1] for c in job._report_update_status.call_args_list if len(c.args) > 1]
    assert "deferred" in statuses                  # stagé, install à suivre
    assert "installed" not in statuses             # véridique : pas encore actif
    job._install_and_restart_in_process.assert_not_called()  # pas d'install au staging
    assert shell_runtime.get().update_in_progress is False


# ── TC-LO-09b : download failover multi-bootstrap ───────────────────

def test_lo09b_download_fails_over_to_next_bootstrap(fast_clock):
    """Si la 1re base bootstrap est injoignable (DGX hors réseau : Errno 8), le
    download bascule sur la suivante au lieu d'abandonner (bug observé : figé sur
    l'hôte GPU interne)."""
    job = make_job()
    fake_binary = b"oxt bytes for failover test"
    checksum = "sha256:" + hashlib.sha256(fake_binary).hexdigest()

    job._get_config_from_file = MagicMock(side_effect=lambda k, d=None, **kw: {
        "bootstrap_urls": ["https://onyxia.unreachable/bootstrap", "https://scaleway.ok"],
    }.get(k, d))

    tried = []

    def _fake_urlopen(req, **kw):
        url = req.full_url
        tried.append(url)
        if "onyxia" in url:
            raise OSError("nodename nor servname provided, or not known")
        return http_response(fake_binary)

    job._urlopen = _fake_urlopen

    directive = make_update_directive(
        action="update", target="0.0.1.0.23", checksum=checksum,
        artifact_url="/catalog/mirai-libreoffice/download",
    )
    job._perform_update(directive)

    assert any("onyxia" in u for u in tried), "doit d'abord tenter la 1re base"
    assert "https://scaleway.ok/catalog/mirai-libreoffice/download" in tried, \
        "doit basculer (failover) sur la base suivante"
    assert shell_runtime.get().update_in_progress is False


def test_active_bootstrap_url_prefers_persisted_last_good():
    """_active_bootstrap_url() doit préférer last_bootstrap_url persisté à urls[0]
    (sinon une instance fraîche retombe sur le DGX injoignable)."""
    job = make_job()
    job._resolved_bootstrap_url = ""
    job._get_config_from_file = MagicMock(side_effect=lambda k, d=None, **kw: {
        "bootstrap_urls": ["https://onyxia.unreachable/bootstrap", "https://scaleway.ok"],
        "last_bootstrap_url": "https://scaleway.ok",
    }.get(k, d))
    assert job._active_bootstrap_url() == "https://scaleway.ok"


# ── TC-LO-10 : _perform_update checksum KO → pas d'install ──────────

def test_lo10_perform_update_checksum_mismatch_no_install():
    job = make_job()
    fake_binary = b"corrupted data"
    wrong_checksum = "sha256:" + "0" * 64

    job._get_config_from_file = MagicMock(side_effect=lambda k, d=None, **kw: {
        "bootstrap_url": "http://localhost:9999",
    }.get(k, d))

    job._install_and_restart_in_process = MagicMock()

    directive = make_update_directive(checksum=wrong_checksum)
    job._urlopen = MagicMock(return_value=http_response(fake_binary))

    job._perform_update(directive)

    # checksum KO → retour avant tout staging/install
    job._install_and_restart_in_process.assert_not_called()


# ── TC-LO-11 : _perform_update libère flag sur exception ─────────────

def test_lo11_perform_update_releases_flag_on_exception(fast_clock):
    job = make_job()
    job._get_config_from_file = MagicMock(return_value="http://localhost:9999")

    import urllib.error
    job._urlopen = MagicMock(side_effect=urllib.error.URLError("connection refused"))

    directive = make_update_directive()
    # _perform_update must not raise and must not leave update_in_progress True
    job._perform_update(directive)
    # _schedule_update sets/clears the flag; here we test perform directly
    assert shell_runtime.get().update_in_progress is False  # perform_update doesn't touch the flag itself


# ── TC-LO-12 : _get_extension_version retourne une version ───────────

def test_lo12_get_extension_version_returns_version():
    job = make_job()
    mock_pip = MagicMock()
    mock_pip.getExtensionList.return_value = (("fr.gouv.interieur.mirai", "1.9.0"),)
    job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value = mock_pip

    version = job._get_extension_version()

    assert version == "1.9.0"


# ── TC-LO-13 : _get_extension_version retourne "" sur erreur ─────────

def test_lo13_get_extension_version_returns_empty_on_error():
    job = make_job()
    job.ctx.getServiceManager.return_value.createInstanceWithContext.side_effect = Exception("UNO error")

    version = job._get_extension_version()

    assert version == ""


# ── À propos : version affichée et bouton « Mises à jour » ───────────

def _about(tmp_path, monkeypatch, language="fr", **embedded):
    """Ce que montre À propos d'un OXT qui embarque la configuration `embedded` :
    le texte de la version et les noms des contrôles."""
    package = tmp_path / "config.default.json"
    package.write_text(json.dumps({"enabled": True, "bootstrap_urls": [DM], **embedded}),
                       encoding="utf-8")
    monkeypatch.setattr(
        local_config, "package_config_candidates", lambda module_dir: [str(package)])
    dialog = FakeDialog()
    made = {"com.sun.star.awt.UnoControlDialog": dialog,
            "com.sun.star.awt.UnoControlDialogModel": dialog.model}
    ctx = MagicMock()
    ctx.getServiceManager.return_value.createInstanceWithContext.side_effect = (
        lambda name, _ctx: made.get(name) or MagicMock())
    monkeypatch.setattr(entrypoint, "uno", MagicMock(getComponentContext=lambda: ctx))
    monkeypatch.setitem(sys.modules, "com.sun.star.awt.PosSize", MagicMock())
    make_job(config_dir=str(tmp_path), ui_locale=language,
             extension_version="0.4.0").trigger("AboutDialog")
    assert dialog.visible
    return dialog.getControl("about_version").model.Label, dialog.model.names


def test_about_shows_the_version_and_the_updates_button(tmp_path, monkeypatch):
    version, controls = _about(tmp_path, monkeypatch)
    assert version == "Version 0.4.0"
    assert "about_btn_update" in controls


@pytest.mark.parametrize("language, version", [
    ("fr", "Version 0.4.0 (développeur)"), ("en-US", "Version 0.4.0 (developer)"),
    ("es", "Versión 0.4.0 (desarrollador)"), ("pt-BR", "Versão 0.4.0 (desenvolvedor)"),
    ("zh-CN", "版本 0.4.0（开发者）")])
def test_about_names_a_developer_version(tmp_path, monkeypatch, language, version):
    shown, controls = _about(tmp_path, monkeypatch, language, developer=True)
    assert shown == version
    assert "about_btn_update" not in controls


def test_about_offers_no_update_without_a_device_management(tmp_path, monkeypatch):
    """La version ne change pas : seul le bouton manque."""
    version, controls = _about(tmp_path, monkeypatch, enabled=False, bootstrap_urls=[])
    assert version == "Version 0.4.0"
    assert "about_btn_update" not in controls
    assert {"about_btn_close", "about_btn_open_folder"} <= set(controls)

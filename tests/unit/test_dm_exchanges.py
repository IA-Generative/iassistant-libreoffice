"""Échanges de la coquille avec le Device Management, tels qu'ils partent sur le
fil : récupération de la configuration, enrôlement du poste et compte rendu de
mise à jour."""

import pytest

from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.dm_responses import dm_response
from tests.stubs.uno_stubs import make_job, seed_user_config

DM_A = "https://dm-a.example"
DM_B = "https://dm-b.example"
CONFIG = "/config/config.json"


def _job(tmp_path, bases=(DM_A,), lo_version="26.2.0", extension_version="", **settings):
    """Un poste rattaché aux Device Management `bases`, sans télémétrie."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": list(bases),
                                     "telemetryEnabled": False, **settings})
    return make_job(config_dir=str(tmp_path), lo_version=lo_version,
                    extension_version=extension_version)


def _recover(job):
    return MainJobShell(job).recover_llm_auth()


def _fetch(network, tmp_path, **options):
    """La requête /config d'une reprise, telle que le Device Management la reçoit."""
    network.on("GET", CONFIG, dm_response("v2"))
    _recover(_job(tmp_path, **options))
    [sent] = network.requests("GET", CONFIG)
    return sent


def test_the_configuration_is_asked_at_the_path_of_the_profile(tmp_path, network):
    network.on("GET", "?profile=int", dm_response("v2"))
    _recover(_job(tmp_path, config_path="/config/libreoffice/config.json?profile=int"))
    assert [sent.url for sent in network.sent] == [
        DM_A + "/config/libreoffice/config.json?profile=int"]


def test_the_request_names_the_extension_and_the_workstation(tmp_path, network):
    sent = _fetch(network, tmp_path, extension_version="1.4.0", plugin_uuid="poste-1")
    assert sent.header("Accept") == "application/json"
    assert sent.header("X-Plugin-Version") == "1.4.0"
    assert sent.header("X-Platform-Type") == "libreoffice"
    assert sent.header("X-Platform-Version") == "26.2.0"
    assert sent.header("X-Client-UUID") == "poste-1"
    assert sent.header("User-Agent") == "MIrAI-LibreOffice/1.4.0 LibreOffice/26.2.0"


def test_an_unknown_version_is_said_so(tmp_path, network):
    sent = _fetch(network, tmp_path, lo_version="")
    assert sent.header("X-Plugin-Version") == "unknown"
    assert sent.header("X-Platform-Version") is None
    assert sent.header("User-Agent") == "MIrAI-LibreOffice"


@pytest.mark.parametrize("configured, timeout", [
    (None, 4), (9, 9), (2.7, 2), ("abc", 4), (0, 4), (-3, 4)])
def test_the_configuration_waits_the_configured_time(tmp_path, network, configured, timeout):
    """Quatre secondes par défaut, et quand le réglage est illisible, nul ou négatif."""
    settings = {} if configured is None else {"config_fetch_timeout_seconds": configured}
    assert _fetch(network, tmp_path, **settings).timeout == timeout

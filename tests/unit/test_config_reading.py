"""Lecture d'un réglage par la coquille : la source qui l'emporte, ce que la
lecture déclenche et les caches qu'elle tient."""

import os
import webbrowser

import pytest

from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.uno_stubs import make_job, seed_user_config

DM = "https://dm.example"
CONFIG = "/config/config.json"
TOKEN = "jeton-du-dm"


@pytest.fixture(autouse=True)
def browser(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    return opened


def _job(tmp_path, **settings):
    """Un poste rattaché au Device Management, sans télémétrie."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False,
                                     "doc_url": "https://doc.example", **settings})
    return make_job(config_dir=str(tmp_path))


def _warm(tmp_path, network, served=None, **settings):
    """Un poste qui vient de recevoir `served` du Device Management."""
    network.on("GET", CONFIG, {"config": {"llmToken": TOKEN, **(served or {})}})
    job = _job(tmp_path, **settings)
    MainJobShell(job).recover_llm_auth()
    return job


def _next_action(tmp_path):
    """L'instance que LibreOffice crée pour l'action suivante, une fois
    déclenchée."""
    job = make_job(config_dir=str(tmp_path))
    job.trigger("Documentation")
    return job


def _all_text(root):
    chunks = []
    for folder, _dirs, files in os.walk(root):
        for name in files:
            with open(os.path.join(folder, name), encoding="utf-8", errors="ignore") as handle:
                chunks.append(handle.read())
    return "\n".join(chunks)


def test_no_secret_of_the_device_management_reaches_the_disk(tmp_path, network):
    _warm(tmp_path, network, {"llmToken": "SECRET-1", "embdToken": "SECRET-2",
                              "telemetryKey": "SECRET-3"})
    assert "SECRET" not in _all_text(tmp_path)


def test_the_next_action_still_presents_the_token_of_the_device_management(tmp_path, network):
    _warm(tmp_path, network)
    assert _next_action(tmp_path).get_config("llm_api_tokens", "") == TOKEN


def test_the_next_action_still_has_the_telemetry_key(tmp_path, network):
    """Vidée sur disque, la clé reste dans la mémoire du processus."""
    _warm(tmp_path, network, {"telemetryKey": "cle-de-telemetrie"})
    assert _next_action(tmp_path).get_config("telemetryKey", None) == "cle-de-telemetrie"


def test_a_secret_blanked_on_disk_counts_as_absent_for_the_next_action(tmp_path, network):
    """L'instantané rechargé porte la clé vidée : la lecture passe aux couches
    locales comme si le Device Management ne l'avait pas envoyée."""
    job = _warm(tmp_path, network, {"embdToken": "cle-du-dm"})
    assert job.get_config("embdToken", "defaut") == "cle-du-dm"
    assert _next_action(tmp_path).get_config("embdToken", "defaut") == "defaut"

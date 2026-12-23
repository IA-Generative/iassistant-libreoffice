"""En mode DM, le champ « Token OWUI » reste vide ; les requêtes utilisent le
llmToken minté par le DM. Hors DM, le champ affiche la clé de l'utilisateur."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.mirai import entrypoint
from src.mirai.core.shell_facade import MainJobShell
from tests.stubs.uno_stubs import install, make_job, seed_user_config

install()


def _job(tmp_path, dm_enabled, token):
    job = make_job(config_dir=str(tmp_path))
    job._device_management_enabled = lambda: dm_enabled
    job.get_config = MagicMock(
        side_effect=lambda key, default=None: token if key == "llm_api_tokens" else default)
    return job


def test_dm_mode_keeps_field_empty_but_requests_use_token(tmp_path):
    job = _job(tmp_path, True, "dm-token-123456")
    assert job._settings_token_values() == ("", "dm-token-123456")


def test_offline_mode_shows_the_user_key(tmp_path):
    job = _job(tmp_path, False, "user-key-123456")
    assert job._settings_token_values() == ("user-key-123456", "user-key-123456")


class _Control:
    def __init__(self, model):
        self.model, self.listeners = model, []

    def getModel(self):
        return self.model

    def addActionListener(self, listener):
        self.listeners.append(listener)

    def __getattr__(self, name):
        return lambda *args: 0


class _Dialog:
    """Une boîte de dialogue UNO : `script` y joue l'utilisateur quand elle s'ouvre."""

    def __init__(self, script):
        self.controls, self.script = {}, script

    def setModel(self, model):
        model.dialog = self

    def getControl(self, name):
        return self.controls.get(name)

    def getPosSize(self):
        return SimpleNamespace(Width=1, Height=1)

    def convertSizeToPixel(self, *args):
        return SimpleNamespace(Width=1, Height=1)

    def execute(self):
        self.script(self)
        return 0

    def __getattr__(self, name):
        return lambda *args: None


class _DialogModel:
    def createInstance(self, _name):
        return SimpleNamespace(Text="")

    def insertByName(self, name, model):
        self.dialog.controls[name] = _Control(model)


def _click_test(monkeypatch, job, address):
    """Ouvre Paramètres, saisit `address`, laisse le champ du jeton vide et clique
    sur « Tester le jeton »."""
    def script(dialog):
        dialog.getControl("edit_endpoint").getModel().Text = address
        button = dialog.getControl("btn_test_token")
        for listener in button.listeners:
            listener.actionPerformed(SimpleNamespace(Source=button, ActionCommand="test_token"))

    made = {"com.sun.star.awt.UnoControlDialog": lambda: _Dialog(script),
            "com.sun.star.awt.UnoControlDialogModel": _DialogModel}
    ctx = MagicMock()
    ctx.getServiceManager.return_value.createInstanceWithContext.side_effect = (
        lambda name, _ctx: made.get(name, MagicMock)())
    monkeypatch.setattr(entrypoint.uno, "getComponentContext", lambda: ctx)
    for name in ("awt.PosSize", "awt.PushButtonType", "util.MeasureUnit"):
        monkeypatch.setitem(sys.modules, "com.sun.star." + name, MagicMock())
    monkeypatch.setattr(entrypoint, "pump_events", lambda *args: None)
    monkeypatch.setattr(entrypoint.time, "sleep", lambda seconds: None)
    job.settings_box()


@pytest.mark.parametrize("served", [
    {"keycloakIssuerUrl": "https://sso.example", "keycloakRealm": "mirai"},
    {"llmToken": "", "llm_api_tokens": ""}], ids=["keycloak", "proxy"])
def test_testing_ones_own_service_under_a_dm_uses_the_saved_key(
        tmp_path, network, monkeypatch, served):
    """Le champ du jeton reste vide sous un Device Management : la clé enregistrée
    accompagne l'adresse du service de l'utilisateur, jamais celle du DM."""
    network.on("GET", "/config/config.json", {
        "config": {"llm_base_urls": "https://ia-du-dm.example/v1", **served}})
    network.on("GET", "/health", {})
    network.on("GET", "/models", {"data": [{"id": "modele"}]})
    seed_user_config(str(tmp_path), {
        "enabled": True, "bootstrap_urls": ["https://dm.example"], "telemetryEnabled": False,
        "relay_client_id": "poste-1", "relay_client_key": "cle-1",
        "relay_dm_base": "https://dm.example", "relay_key_expires_at": 4102444800,
        "llm_api_tokens": "cle-utilisateur"})
    job = make_job(config_dir=str(tmp_path))
    MainJobShell(job).recover_llm_auth()
    _click_test(monkeypatch, job, "https://ia.utilisateur/v1")
    network.settle()
    presented = {(sent.url.split("/")[2], sent.header("Authorization"))
                 for sent in network.requests("GET", "/models")}
    assert ("ia.utilisateur", "Bearer cle-utilisateur") in presented
    assert ("ia-du-dm.example", "Bearer cle-utilisateur") not in presented

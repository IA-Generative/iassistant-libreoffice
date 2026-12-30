"""L'adresse du service d'IA que Paramètres affiche et le jeton présenté à celle
que l'utilisateur y saisit."""

import pytest

from src.mirai import config_store
from src.mirai.shell.settings_endpoint import SettingsEndpoint

DM_LLM = "https://ia-du-dm.example/v1"
NEW_DM_LLM = "https://nouvelle-ia-du-dm.example/v1"
OWN_LLM = "https://ia-du-poste.example/v1"


class _Workstation:
    """Un poste dont le DM sert `answer` ; `saved` est la clé que l'utilisateur a
    enregistrée et `snapshot` l'adresse de l'instantané. Un jeton vide laisse place
    à la session."""

    def __init__(self, answer, saved="cle-utilisateur"):
        self.answer, self.saved, self.snapshot = answer, saved, None

    def endpoint(self):
        local = {"llm_base_urls": OWN_LLM, "llm_api_tokens": self.saved}
        sources = config_store.Sources(
            dm_answer=lambda: {"config": self.answer}, snapshot_address=lambda: self.snapshot,
            local=lambda key, default: local.get(key) or default,
            user_sets_service=lambda: False, user_settings=dict,
            known_models=lambda address: [], expired=lambda expires_at: False)
        return SettingsEndpoint(sources, lambda token: token or "session")


@pytest.mark.parametrize("answer, shown", [
    ({"llm_base_urls": DM_LLM}, DM_LLM), ({}, OWN_LLM)], ids=["dm", "user"])
def test_the_address_shown_is_the_one_in_use(answer, shown):
    assert _Workstation(answer).endpoint().shown("") == shown


@pytest.mark.parametrize("typed, token", [
    (DM_LLM, "cle-du-dm"),
    ("http://IA-DU-DM.example:80/autre/chemin/", "cle-du-dm"),
    ("https://ia-du-dm.example:8443/v1", "cle-utilisateur"),
    (OWN_LLM, "cle-utilisateur"),
    ("https://[", "cle-utilisateur"),
], ids=["same-address", "same-host-written-otherwise", "other-port", "other-host", "unreadable"])
def test_a_typed_address_gets_the_token_of_the_service_it_names(typed, token):
    endpoint = _Workstation({"llm_base_urls": DM_LLM, "llm_api_tokens": "cle-du-dm"}).endpoint()
    assert endpoint.token_for(typed) == token


@pytest.mark.parametrize("dm_token", ["", "cle-du-dm"], ids=["no-token", "dm-key"])
def test_without_a_saved_key_another_service_gets_neither_the_dm_token_nor_the_session(dm_token):
    endpoint = _Workstation({"llm_base_urls": DM_LLM, "llm_api_tokens": dm_token},
                            saved="").endpoint()
    assert endpoint.token_for(OWN_LLM) == ""


def test_the_service_of_the_dm_gets_the_session_when_it_has_no_token():
    assert _Workstation({"llm_base_urls": DM_LLM}).endpoint().token_for(DM_LLM) == "session"


@pytest.mark.parametrize("saved, token", [("cle-utilisateur", "cle-utilisateur"), ("", "session")],
                         ids=["saved-key", "no-key"])
def test_when_the_dm_announces_no_service_any_address_gets_the_current_token(saved, token):
    assert _Workstation({}, saved=saved).endpoint().token_for("https://autre.example/v1") == token


@pytest.mark.parametrize("next_answer", [{"llm_base_urls": NEW_DM_LLM}, {}],
                         ids=["moved", "withdrawn"])
def test_an_address_shown_for_the_dm_stays_its_own_once_it_has_changed(next_answer):
    """L'adresse affichée reste à l'écran quand une nouvelle configuration arrive."""
    workstation = _Workstation({"llm_base_urls": DM_LLM})
    endpoint = workstation.endpoint()
    shown = endpoint.shown("")
    workstation.answer = next_answer
    assert endpoint.token_for(shown) == "session"


def test_a_service_the_dm_announces_while_settings_is_open_gets_no_saved_key():
    workstation = _Workstation({"llm_base_urls": DM_LLM})
    endpoint = workstation.endpoint()
    endpoint.shown("")
    workstation.answer = {"llm_base_urls": NEW_DM_LLM}
    assert endpoint.token_for(NEW_DM_LLM) == "session"


def test_a_service_the_dm_announces_to_another_action_gets_no_saved_key():
    """L'action qui reçoit la réponse la range dans l'instantané ; Paramètres
    garde en mémoire la réponse d'avant."""
    workstation = _Workstation({"llm_base_urls": DM_LLM})
    endpoint = workstation.endpoint()
    assert endpoint.shown("") == DM_LLM
    workstation.snapshot = NEW_DM_LLM
    assert [endpoint.token_for(typed) for typed in (DM_LLM, NEW_DM_LLM, OWN_LLM)] == [
        "session", "session", "cle-utilisateur"]

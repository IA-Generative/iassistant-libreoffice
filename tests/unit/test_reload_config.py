"""« Recharger la configuration » renvoie les réglages du DM sans les écrire : ni jetons,
ni `proxy_allow_insecure_ssl` (dont la valeur True du gabarit DM couperait la vérification TLS).
"""

from unittest.mock import MagicMock

from tests.stubs.uno_stubs import install, make_job, seed_user_config

install()


def test_reload_returns_settings_without_writing_them(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    dm_settings = {"proxy_allow_insecure_ssl": True, "embdToken": "SECRET-embd",
                   "api_type": "chat", "llmToken": "SECRET-llm"}
    job._fetch_config = MagicMock(return_value={"config": dm_settings})

    settings = job._refresh_config_to_local()

    assert settings == dm_settings
    assert settings is not dm_settings
    assert job._get_config_from_file("proxy_allow_insecure_ssl", False) is False
    assert job._get_config_from_file("embdToken", "") == ""
    assert job._get_config_from_file("api_type", "") == ""


def test_reload_cancelled_before_fetch_returns_empty(tmp_path):
    job = make_job(config_dir=str(tmp_path))
    job._fetch_config = MagicMock()
    assert job._refresh_config_to_local(cancel_flag={"cancel": True}) == {}
    job._fetch_config.assert_not_called()


def test_reload_says_so_when_the_device_management_does_not_answer(tmp_path, network):
    """L'instantané d'un échange précédent ne passe pas pour une réponse du DM."""
    network.on("GET", "/config/config.json", {"config": {"api_type": "chat"}})
    network.on("GET", "/config/config.json", status=503)
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": ["https://dm.example"],
                                     "telemetryEnabled": False})
    assert make_job(config_dir=str(tmp_path))._refresh_config_to_local() == {"api_type": "chat"}

    assert make_job(config_dir=str(tmp_path))._refresh_config_to_local() == {}

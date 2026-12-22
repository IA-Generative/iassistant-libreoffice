"""Ce que le Device Management coupe, lu par le module commun que la coquille
et =PROMPT() partagent : le dernier bloc `features` servi, celui du processus
sinon celui de l'instantané, et rien d'autre.
"""

import json
import os

import pytest

from src.mirai import feature_flags, local_config
from src.mirai.shell.runtime import ShellRuntime

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _served(features):
    return {"meta": {"schema_version": 2}, "config": {}, "features": features}


def _device(tmp_path, response=None, settings=None, package=None):
    """Configuration locale d'un poste : réglages de l'utilisateur, profil
    embarqué et, s'il a déjà joint le Device Management, son instantané."""
    package_file = tmp_path / "config.default.json"
    package_file.write_text(json.dumps(package or {}), encoding="utf-8")
    config = local_config.LocalConfig(str(tmp_path), [str(package_file)])
    if settings:
        config.update(settings)
    if response is not None:
        config.save_dm_snapshot(response, features=feature_flags.served(response))
    return config


@pytest.mark.parametrize("value", [True, "false", 0, None, "off", {}])
def test_any_value_but_false_leaves_a_function_on_in_this_process(tmp_path, value):
    """Le bloc gardé par le processus est celui que le Device Management a servi,
    sans filtre : seule la valeur `false` coupe."""
    process = ShellRuntime()
    process.remember_features(_served({"calc_assistant": value}))
    assert process.feature_enabled("calc_assistant", _device(tmp_path))


@pytest.mark.parametrize("value", [True, "false", 0, None, "off", {}])
def test_any_value_but_false_leaves_a_function_on_after_a_restart(tmp_path, value):
    """Relu dans l'instantané, qui ne garde que les booléens : seule la valeur
    `false` coupe, les autres laissent la fonction allumée."""
    config = _device(tmp_path, _served({"calc_assistant": value}))
    assert feature_flags.enabled("calc_assistant", None, config)


def test_false_switches_a_function_off_and_leaves_the_others_on(tmp_path):
    config = _device(tmp_path, _served({"calc_assistant": False}))
    assert not feature_flags.enabled("calc_assistant", None, config)
    assert feature_flags.enabled("writer_assistant", None, config)


def test_the_snapshot_keeps_nothing_of_the_served_block_but_its_on_off_values(tmp_path):
    """Un flag est un booléen : aucune autre valeur du bloc n'atteint le disque."""
    config = _device(tmp_path, _served({"calc_assistant": False, "writer_assistant": True,
                                        "llmToken": "jeton-factice",
                                        "nested": {"client_secret": "secret-factice"}}))
    assert config.snapshot()["features"] == {"calc_assistant": False, "writer_assistant": True}


def test_a_device_that_never_reached_the_device_management_has_everything_on(tmp_path):
    config = _device(tmp_path)
    assert all(feature_flags.enabled(name, None, config) for name in feature_flags.FLAGS)


def test_nothing_local_switches_back_on_what_the_device_management_switched_off(tmp_path):
    """Ni les réglages de l'utilisateur ni le profil embarqué ne portent de flag."""
    local = {"calc_assistant": True, "features": {"calc_assistant": True},
             "featureToggles": {"calc_assistant": True}}
    config = _device(tmp_path, _served({"calc_assistant": False}), settings=local, package=local)
    assert not feature_flags.enabled("calc_assistant", None, config)


def test_the_block_served_in_this_process_wins_over_the_snapshot(tmp_path):
    """L'instantané peut dater : la réponse reçue depuis le démarrage fait foi."""
    config = _device(tmp_path, _served({"calc_assistant": True}))
    assert not feature_flags.enabled("calc_assistant", {"calc_assistant": False}, config)
    assert feature_flags.enabled("calc_assistant", {}, _device(tmp_path, _served(
        {"calc_assistant": False})))


def test_the_process_keeps_its_last_flags_when_a_response_carries_none(tmp_path):
    """Sans instantané pour s'en souvenir (dossier refusé en écriture), une
    réponse d'accès refusé ne rallume rien non plus."""
    process = ShellRuntime()
    process.remember_features(_served({"calc_assistant": False}))
    process.remember_features({"meta": {"schema_version": 2, "access_denied": True}})
    assert not process.feature_enabled("calc_assistant", _device(tmp_path))


def test_the_template_given_to_the_device_management_declares_the_flags_the_plugin_reads():
    """Le catalogue du Device Management ne connaît que les flags du gabarit
    importé : un flag lu ici et absent du gabarit ne pourrait pas être coupé."""
    with open(os.path.join(_REPO_ROOT, "dm-config.json"), encoding="utf-8") as handle:
        template = json.load(handle)
    assert template["default"]["featureToggles"] == {
        "writer_assistant": True, "calc_assistant": True,
        "document_analysis": True, "calc_prompt_function": True}
    assert set(template["default"]["featureToggles"]) == set(feature_flags.FLAGS)

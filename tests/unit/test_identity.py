"""Identité de l'extension : lue dans description.xml, jamais en dur dans le code.

Le Device Management peut servir le paquet sous un autre objet de son catalogue :
il réécrit alors description.xml et les .xcu. Ces tests tiennent les deux bouts
du contrat : ce que l'extension lit, et ce que le DM peut réécrire.
"""

import glob
import json
import os
import re

from src.mirai import identity, local_config

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
VARIANT = "fr.gouv.interieur.mirai.eloignement"


def _package(tmp_path, identifier):
    (tmp_path / "description.xml").write_text(
        f'<description><identifier value="{identifier}"/></description>', encoding="utf-8")
    return str(tmp_path)


def test_identifier_comes_from_the_installed_description(tmp_path):
    assert identity.read_identifier(_package(tmp_path, VARIANT)) == VARIANT


def test_unreadable_description_falls_back_to_the_general_extension(tmp_path):
    assert identity.read_identifier(str(tmp_path)) == identity.DEFAULT_IDENTIFIER
    assert identity.read_identifier(_package(tmp_path, "pas un identifiant")) == identity.DEFAULT_IDENTIFIER


def test_general_extension_keeps_its_historical_storage_names():
    assert identity.storage_suffix(identity.DEFAULT_IDENTIFIER) == ""


def test_a_variant_gets_its_own_storage_names():
    assert identity.storage_suffix(VARIANT) == "-eloignement"
    assert identity.storage_suffix("org.exemple.autre") == "-org-exemple-autre"


def test_uno_service_names_follow_the_identifier():
    assert identity.implementation_name("do") == f"{identity.IDENTIFIER}.do"


def test_the_code_never_names_the_identifier_itself():
    """Le DM ne réécrit pas le code : un identifiant en dur y resterait celui de la générale."""
    offenders = []
    for path in glob.glob(os.path.join(_REPO_ROOT, "src", "mirai", "**", "*.py"), recursive=True):
        if os.path.basename(path) == "identity.py":
            continue
        with open(path, encoding="utf-8") as fh:
            if identity.DEFAULT_IDENTIFIER in fh.read():
                offenders.append(os.path.relpath(path, _REPO_ROOT))
    assert offenders == []


def test_every_name_the_xcu_files_derive_from_the_identifier_starts_with_it():
    """Le DM remplace l'identifiant suivi d'un point : tout nom propre à l'extension doit en partir."""
    with open(os.path.join(_REPO_ROOT, "oxt", "description.xml"), encoding="utf-8") as fh:
        assert f'<identifier value="{identity.DEFAULT_IDENTIFIER}"/>' in fh.read()
    names = []
    for path in glob.glob(os.path.join(_REPO_ROOT, "oxt", "*.xcu")):
        with open(path, encoding="utf-8") as fh:
            names += re.findall(r"fr\.gouv\.interieur\.[A-Za-z0-9_.]+", fh.read())
    assert names, "les .xcu déclarent au moins le service de l'extension"
    assert all(name.startswith(identity.DEFAULT_IDENTIFIER + ".") for name in names), names


def test_the_package_tells_the_dm_its_identity_can_be_rewritten():
    with open(os.path.join(_REPO_ROOT, "dm-manifest.json"), encoding="utf-8") as fh:
        assert json.load(fh)["identity_rewritable"] is True


def test_a_variant_neither_migrates_nor_wipes_the_general_extension_files(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    legacy = {"plugin_uuid": "u-generale", "extensionUUID": "u-generale"}
    (user / "config.json").write_text(json.dumps(legacy), encoding="utf-8")
    (user / "prompt.txt").write_text("de la générale", encoding="utf-8")
    (user / "mirai").mkdir()
    monkeypatch.setattr(local_config, "DATA_DIR_NAME", "mirai-eloignement")
    monkeypatch.setattr(local_config, "OWNS_LEGACY_LAYOUT", False)
    monkeypatch.setattr(local_config, "_frozen", False)

    assert local_config.LocalConfig(str(user), []).migrate_legacy(str(tmp_path)) == []
    local_config.wipe(str(user))

    assert json.loads((user / "config.json").read_text(encoding="utf-8")) == legacy
    assert (user / "prompt.txt").exists()
    assert (user / "mirai").is_dir(), "le dossier de la générale n'est pas touché"

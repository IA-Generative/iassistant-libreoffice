"""Versions que construit `scripts/02-build-oxt.sh` : normale, développeur (`--dev`),
sans Device Management (profil `local-llm`), et les profils qu'il refuse."""

import json
import os
import re
import shutil
import subprocess
import zipfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEV_PROFILE = "config/profiles/config.default.dev.json"
LOCAL_LLM = "config/profiles/config.default.local-llm.json"
PACKAGE = "iassistant-libreoffice-9.8.7.oxt"
DEVELOPER_PACKAGE = "iassistant-libreoffice-9.8.7-dev.oxt"

pytestmark = pytest.mark.skipif(shutil.which("zip") is None, reason="binaire « zip » indisponible")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    """Copie des fichiers suivis, en version 9.8.7 : le build écrit dans le `dist/`
    de son dépôt."""
    copy = tmp_path_factory.mktemp("depot")
    tracked = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"],
                             capture_output=True, text=True, check=True).stdout
    for rel in filter(None, tracked.split("\0")):
        if os.path.isfile(os.path.join(ROOT, rel)):
            (copy / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(os.path.join(ROOT, rel), copy / rel)
    _set_version(copy, '<version value="9.8.7"/>')
    return copy


def _set_version(tree, element):
    description = tree / "oxt" / "description.xml"
    text, count = re.subn(r"<version value=[^>]*>", element, description.read_text(encoding="utf-8"))
    assert count == 1
    description.write_text(text, encoding="utf-8")


def _build(tree, *options):
    shutil.rmtree(tree / "dist", ignore_errors=True)
    done = subprocess.run(["bash", str(tree / "scripts" / "02-build-oxt.sh"), *options],
                          cwd=tree, capture_output=True, text=True, timeout=60)
    built = sorted(os.listdir(tree / "dist")) if (tree / "dist").is_dir() else []
    return done, built


def _embedded(package):
    with zipfile.ZipFile(package) as archive:
        return json.loads(archive.read("config.default.json"))


def _profile(tree, rel):
    return json.loads((tree / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize("profile", [DEV_PROFILE, LOCAL_LLM])
def test_a_build_embeds_the_profile_as_it_is(tree, profile):
    done, built = _build(tree, "--config", profile)
    assert done.returncode == 0, done.stderr
    assert built == [PACKAGE]
    assert _embedded(tree / "dist" / PACKAGE) == _profile(tree, profile)


@pytest.mark.parametrize("profile", [DEV_PROFILE, LOCAL_LLM])
def test_a_developer_build_marks_the_package_and_names_it_apart(tree, profile):
    """Avec ou sans Device Management ; le reste du profil est intact."""
    done, built = _build(tree, "--dev", "--config", profile)
    assert done.returncode == 0, done.stderr
    assert built == [DEVELOPER_PACKAGE]
    assert _embedded(tree / "dist" / DEVELOPER_PACKAGE) == {
        **_profile(tree, profile), "developer": True}


def test_a_profile_that_enables_the_device_management_as_text_is_built(tree, tmp_path):
    """`enabled` se lit comme dans l'extension : « true » en texte vaut vrai."""
    profile = {**_profile(tree, DEV_PROFILE), "enabled": "true"}
    textual = tmp_path / "profil.json"
    textual.write_text(json.dumps(profile), encoding="utf-8")
    done, built = _build(tree, "--config", str(textual))
    assert done.returncode == 0, done.stderr
    assert built == [PACKAGE]
    assert _embedded(tree / "dist" / PACKAGE) == profile


def test_a_build_without_a_readable_version_stops_before_writing(tree):
    _set_version(tree, "<version value=''/>")
    try:
        done, built = _build(tree, "--config", DEV_PROFILE)
    finally:
        _set_version(tree, '<version value="9.8.7"/>')
    assert done.returncode != 0
    assert built == []
    assert "version" in done.stderr


def test_a_developer_build_goes_where_it_is_told(tree, tmp_path):
    package = tmp_path / "essai.oxt"
    done, built = _build(tree, "--output", str(package), "--dev", "--config", DEV_PROFILE)
    assert done.returncode == 0, done.stderr
    assert built == []
    assert _embedded(package)["developer"] is True


@pytest.mark.parametrize("options", [(), ("--dev",)], ids=["normal", "dev"])
@pytest.mark.parametrize("profile, changes, said", [
    (DEV_PROFILE, {"developer": True}, "developer"),
    (DEV_PROFILE, {"developer": False}, "developer"),
    (LOCAL_LLM, {"developer": True}, "developer"),
    (LOCAL_LLM, {"bootstrap_urls": ["https://dm.example"]}, "bootstrap_urls"),
    (LOCAL_LLM, {"bootstrap_url": "https://dm.example"}, "bootstrap_url"),
    (LOCAL_LLM, {"dm_bootstrap_urls": ["https://dm.example"]}, "dm_bootstrap_urls"),
    (LOCAL_LLM, {"last_bootstrap_url": "https://dm.example"}, "last_bootstrap_url"),
    (DEV_PROFILE, {"enabled": "false"}, "bootstrap_urls"),
    (DEV_PROFILE, {"enabled": None}, "bootstrap_urls")])
def test_the_build_refuses_a_profile_that_lies_about_the_version(
        tree, tmp_path, options, profile, changes, said):
    """La marque développeur vient de `--dev` seul, et un profil qui coupe le Device
    Management n'en nomme aucun."""
    faulty = tmp_path / "profil.json"
    faulty.write_text(json.dumps({**_profile(tree, profile), **changes}), encoding="utf-8")
    done, built = _build(tree, "--config", str(faulty), *options)
    assert done.returncode != 0
    assert built == []
    assert said in done.stderr


def test_the_release_attaches_the_package_named_after_its_version(tree, tmp_path):
    """Rejoue les deux dernières étapes de `release.yml`, avec un faux `gh`."""
    workflow = (tree / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    build, attach = re.findall(r"^ +run: (\./scripts/.+)$", workflow, re.MULTILINE)
    shutil.copy2(tree / DEV_PROFILE, tmp_path / "config.production.json")
    gh = tmp_path / "gh"
    gh.write_text('#!/usr/bin/env bash\n[ -f "${@: -1}" ] && echo "gh $*"\n', encoding="utf-8")
    gh.chmod(0o755)
    shutil.rmtree(tree / "dist", ignore_errors=True)
    done = subprocess.run(["bash", "-ec", f"{build}\n{attach}"], cwd=tree,
                          env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                               "RUNNER_TEMP": str(tmp_path), "TAG": "v9.8.7", "VERSION": "9.8.7"},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert f"gh release upload v9.8.7 dist/{PACKAGE}" in done.stdout.splitlines()

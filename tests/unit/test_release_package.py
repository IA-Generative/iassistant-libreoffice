"""Ce qui peut être publié : `scripts/check_release_package.py`, et les deux
chemins de publication qui l'appellent (`deploy-release.sh`,
`attach-release-package.sh`)."""

import json
import os
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPTS = os.path.join(ROOT, "scripts")
CHECK = os.path.join(SCRIPTS, "check_release_package.py")

NORMAL = {"enabled": True, "bootstrap_urls": ["https://dm.example"]}
WITHOUT_DM = {"enabled": False, "bootstrap_urls": []}
DEVELOPER = {**NORMAL, "developer": True}
DEVELOPER_WITHOUT_DM = {**WITHOUT_DM, "developer": True}


def _package(path, embedded):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("config.default.json", json.dumps(embedded))
    return path


def _check(path, *options):
    return subprocess.run([sys.executable, CHECK, *options, str(path)],
                          capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("embedded, released, deployed", [
    (NORMAL, True, True), (WITHOUT_DM, True, False),
    (DEVELOPER, False, False), (DEVELOPER_WITHOUT_DM, False, False),
    ({"enabled": True, "bootstrap_url": "https://dm.example"}, True, True),
    ({"enabled": True}, True, False), ({"enabled": True, "bootstrap_urls": []}, True, False),
    ({"enabled": True, "bootstrap_urls": [""], "bootstrap_url": " "}, True, False),
    ({"bootstrap_urls": ["https://dm.example"]}, True, False),
    ({"enabled": "false", "bootstrap_urls": ["https://dm.example"]}, True, False),
    ({"enabled": "true", "bootstrap_urls": ["https://dm.example"]}, True, True)],
    ids=["normal", "without-dm", "developer", "developer-without-dm", "single-address",
         "no-address", "empty-list", "blank-addresses", "enabled-missing",
         "enabled-text-false", "enabled-text-true"])
def test_each_version_is_accepted_or_refused(tmp_path, embedded, released, deployed):
    """Une version développeur n'est jamais publiée. Une version sans Device Management
    peut l'être, mais aucun Device Management ne doit la servir à ses postes."""
    package = _package(tmp_path / "mirai.oxt", embedded)
    for options, accepted in (((), released), (("--deploy",), deployed)):
        done = _check(package, *options)
        assert (done.returncode == 0) is accepted, done.stderr
        assert bool(done.stderr) is not accepted


@pytest.mark.parametrize("options", [(), ("--deploy",)], ids=["release", "deploy"])
def test_a_package_that_cannot_be_read_is_refused(tmp_path, options):
    broken = tmp_path / "casse.oxt"
    broken.write_bytes(b"pas une archive")
    bare = tmp_path / "nu.oxt"
    with zipfile.ZipFile(bare, "w") as archive:
        archive.writestr("description.xml", "<description/>")
    for package in (broken, bare, _package(tmp_path / "liste.oxt", ["developer"]),
                    tmp_path / "absent.oxt"):
        done = _check(package, *options)
        assert done.returncode != 0
        assert "paquet refusé" in done.stderr


def _fake_command(tmp_path, name, output=""):
    """Une commande `name` qui note ses arguments : le PATH qui la trouve en premier,
    et la lecture des appels reçus."""
    log = tmp_path / f"{name}.log"
    folder = tmp_path / "bin"
    folder.mkdir()
    command = folder / name
    command.write_text(f"#!/bin/sh\necho \"$@\" >> '{log}'\necho '{output}'\n", encoding="utf-8")
    command.chmod(0o755)
    return (f"{folder}{os.pathsep}{os.environ['PATH']}",
            lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else [])


def _deploy(tmp_path, embedded, *options):
    """Lance deploy-release.sh sur un paquet déjà construit, en version 9.8.7, à côté
    de paquets plus anciens ; rend le résultat et les appels à `curl`."""
    tree = tmp_path / "depot"
    shutil.copytree(SCRIPTS, tree / "scripts")
    (tree / "oxt").mkdir()
    (tree / "oxt" / "description.xml").write_text(
        '<description>\n  <version value="9.8.7"/>\n</description>\n', encoding="utf-8")
    for older in ("mirai.oxt", "iassistant-libreoffice-9.8.6.oxt",
                  "iassistant-libreoffice-9.8.7-dev.oxt"):
        _package(tree / "dist" / older, NORMAL)
    built = _package(tmp_path / "construit.oxt", embedded)
    (tree / "scripts" / "02-build-oxt.sh").write_text(
        f'cp "{built}" "{tree}/dist/iassistant-libreoffice-9.8.7.oxt"\n', encoding="utf-8")
    path, calls = _fake_command(tmp_path, "curl", '{"ok": true}')
    done = subprocess.run(
        ["bash", str(tree / "scripts" / "deploy-release.sh"),
         "--bootstrap-url", "https://dm.example", "--version", "0.4.0", *options],
        env={**os.environ, "PATH": path, "DM_ADMIN_TOKEN": "jeton-factice"},
        capture_output=True, text=True, timeout=30)
    return done, calls()


def test_the_normal_version_is_sent_to_the_device_management(tmp_path):
    done, calls = _deploy(tmp_path, NORMAL)
    assert done.returncode == 0, done.stderr
    [call] = calls
    assert "https://dm.example/api/plugins/mirai-libreoffice/deploy" in call
    assert "/dist/iassistant-libreoffice-9.8.7.oxt " in call


@pytest.mark.parametrize("options", [(), ("--dry-run",)], ids=["send", "dry-run"])
@pytest.mark.parametrize("embedded", [WITHOUT_DM, DEVELOPER, DEVELOPER_WITHOUT_DM],
                         ids=["without-dm", "developer", "developer-without-dm"])
def test_no_other_version_is_sent_to_the_device_management(tmp_path, embedded, options):
    """Sans envoi non plus, le plan de déploiement n'est pas présenté comme bon."""
    done, calls = _deploy(tmp_path, embedded, *options)
    assert done.returncode != 0
    assert calls == []
    assert "Deployment Plan" not in done.stdout


def _attach(tmp_path, embedded):
    """Lance attach-release-package.sh ; rend le résultat et les appels à `gh`."""
    package = _package(tmp_path / "mirai.oxt", embedded)
    path, calls = _fake_command(tmp_path, "gh")
    done = subprocess.run(["bash", os.path.join(SCRIPTS, "attach-release-package.sh"),
                           "v0.4.0", str(package)],
                          env={**os.environ, "PATH": path},
                          capture_output=True, text=True, timeout=30)
    return done, calls(), package


@pytest.mark.parametrize("embedded", [NORMAL, WITHOUT_DM], ids=["normal", "without-dm"])
def test_a_package_is_attached_to_its_github_release(tmp_path, embedded):
    done, calls, package = _attach(tmp_path, embedded)
    assert done.returncode == 0, done.stderr
    assert calls == [f"release upload v0.4.0 {package}"]


def test_a_developer_version_is_never_attached_to_a_github_release(tmp_path):
    done, calls, _ = _attach(tmp_path, DEVELOPER)
    assert done.returncode != 0
    assert calls == []

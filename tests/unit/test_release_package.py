"""Ce qui peut être publié : `scripts/check_release_package.py`, et les deux
chemins de publication qui l'appellent (`deploy-release.sh`, `release.yml`)."""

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
    ({"enabled": True, "bootstrap_urls": [""], "bootstrap_url": " "}, True, False)],
    ids=["normal", "without-dm", "developer", "developer-without-dm", "single-address",
         "no-address", "empty-list", "blank-addresses"])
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


def _deploy(tmp_path, embedded, *options):
    """Lance deploy-release.sh sur un paquet déjà construit ; rend le résultat et les
    appels à `curl`."""
    tree = tmp_path / "depot"
    shutil.copytree(SCRIPTS, tree / "scripts")
    built = _package(tmp_path / "construit.oxt", embedded)
    (tree / "scripts" / "02-build-oxt.sh").write_text(
        f'mkdir -p "{tree}/dist" && cp "{built}" "{tree}/dist/mirai.oxt"\n', encoding="utf-8")
    calls = tmp_path / "curl.log"
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "curl").write_text(
        f'#!/bin/sh\necho "$@" >> "{calls}"\necho \'{{"ok": true}}\'\n', encoding="utf-8")
    (commands / "curl").chmod(0o755)
    done = subprocess.run(
        ["bash", str(tree / "scripts" / "deploy-release.sh"),
         "--bootstrap-url", "https://dm.example", "--version", "0.4.0", *options],
        env={**os.environ, "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
             "DM_ADMIN_TOKEN": "jeton-factice"},
        capture_output=True, text=True, timeout=30)
    return done, calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []


def test_the_normal_version_is_sent_to_the_device_management(tmp_path):
    done, calls = _deploy(tmp_path, NORMAL)
    assert done.returncode == 0, done.stderr
    [call] = calls
    assert "https://dm.example/api/plugins/mirai-libreoffice/deploy" in call


@pytest.mark.parametrize("options", [(), ("--dry-run",)], ids=["send", "dry-run"])
@pytest.mark.parametrize("embedded", [WITHOUT_DM, DEVELOPER, DEVELOPER_WITHOUT_DM],
                         ids=["without-dm", "developer", "developer-without-dm"])
def test_no_other_version_is_sent_to_the_device_management(tmp_path, embedded, options):
    """Sans envoi non plus, le plan de déploiement n'est pas présenté comme bon."""
    done, calls = _deploy(tmp_path, embedded, *options)
    assert done.returncode != 0
    assert calls == []
    assert "Deployment Plan" not in done.stdout


def test_a_github_release_checks_the_package_before_attaching_it():
    with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as fh:
        lines = [line.strip() for line in fh]
    package = '"dist/mirai-$VERSION.oxt"'
    checked = [i for i, line in enumerate(lines)
               if line == f"run: python3 scripts/check_release_package.py {package}"]
    attached = [i for i, line in enumerate(lines) if "gh release upload" in line]
    assert len(checked) == len(attached) == 1
    assert package in lines[attached[0]]
    assert checked < attached

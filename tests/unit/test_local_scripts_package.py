"""Paquet que prennent les scripts d'un poste de développement
(`03-test-local.sh`, `smoke-deploy.sh`, `dev-launch.sh`) : celui de la version
courante, quand `dist/` en garde de plus anciens."""

import os
import shutil
import subprocess
import zipfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
LIBREOFFICE_MAC = "/Applications/LibreOffice.app/Contents/MacOS"
PACKAGE = "iassistant-libreoffice-9.8.7.oxt"
OLDER = ("mirai.oxt", "iassistant-libreoffice-9.8.6.oxt", "iassistant-libreoffice-9.8.7-dev.oxt")

pytestmark = pytest.mark.skipif(shutil.which("unzip") is None, reason="binaire « unzip » indisponible")


def _archive(path, member):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, "")


class Workstation:
    """Dépôt en version 9.8.7 et poste dont chaque commande est factice : aucun
    LibreOffice réel n'est interrogé, fermé ni modifié."""

    def __init__(self, folder):
        self.tree = folder / "depot"
        self.bin = folder / "bin"
        self.home = folder / "home"
        self._installed = folder / "unopkg.log"
        for path in (self.bin, self.home, self.tree / "oxt", self.tree / "src", self.tree / "dist"):
            path.mkdir(parents=True)
        (self.tree / "main.py").touch()
        (self.tree / "oxt" / "description.xml").write_text(
            '<description>\n  <version value="9.8.7"/>\n</description>\n', encoding="utf-8")
        shutil.copytree(os.path.join(ROOT, "scripts"), self.tree / "scripts")
        for older in OLDER:
            _archive(self.tree / "dist" / older, "ancien.txt")
        built = folder / "construit.oxt"
        _archive(built, "config.default.json")
        self._script("02-build-oxt.sh", f'cp "{built}" "{self.tree}/dist/{PACKAGE}"')
        launch = self.tree / "scripts" / "dev-launch.sh"
        launch.write_text(launch.read_text(encoding="utf-8").replace(LIBREOFFICE_MAC, str(self.bin)),
                          encoding="utf-8")
        for name in ("soffice", "osascript", "open", "sleep", "pytest", "python"):
            self._command(name, "exit 0")
        self._command("pgrep", "exit 1")
        self._command("rg", 'exec grep -E "${@: -1}"')
        self._command("unopkg", f'echo "$@" >> "{self._installed}"')

    def _script(self, name, body):
        path = self.tree / "scripts" / name
        path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def _command(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def run(self, script, *options):
        return subprocess.run(
            ["bash", str(self.tree / "scripts" / script), *options],
            env={"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                 "HOME": str(self.home), "PYTHON": str(self.bin / "python")},
            capture_output=True, text=True, timeout=30)

    def installed(self):
        """Paquets passés à `unopkg add`."""
        if not self._installed.exists():
            return []
        calls = self._installed.read_text(encoding="utf-8").splitlines()
        return [os.path.basename(call.split()[-1]) for call in calls if call.startswith("add ")]


@pytest.fixture
def workstation(tmp_path):
    return Workstation(tmp_path)


def test_the_local_checks_read_the_package_they_built(workstation):
    done = workstation.run("03-test-local.sh")
    assert done.returncode == 0, done.stderr
    assert "OK: local checks passed" in done.stdout


@pytest.mark.parametrize("script", ["smoke-deploy.sh", "dev-launch.sh"])
def test_the_package_just_built_is_installed(workstation, script):
    done = workstation.run(script)
    assert done.returncode == 0, done.stderr
    assert workstation.installed() == [PACKAGE]


def test_without_a_build_the_package_of_the_current_version_is_installed(workstation):
    _archive(workstation.tree / "dist" / PACKAGE, "config.default.json")
    done = workstation.run("dev-launch.sh", "--no-build")
    assert done.returncode == 0, done.stderr
    assert workstation.installed() == [PACKAGE]


def test_without_a_build_an_older_package_is_not_installed_instead(workstation):
    done = workstation.run("dev-launch.sh", "--no-build")
    assert done.returncode != 0
    assert PACKAGE in done.stderr
    assert workstation.installed() == []

"""Fixtures partagées pour les tests unitaires.

L'état du processus (`shell/runtime.py`) est partagé par toutes les instances
de `MainJob`. Sans réinitialisation, il fuit d'un test à l'autre et provoque
des échecs dépendants de l'ordre.

Ce conftest le réinitialise avant ET après chaque test, et nettoie en filet de
sécurité d'éventuels dossiers-fantômes laissés par des chemins de config
mockés.
"""
import glob
import json
import os
import shutil
import time

import pytest

from tests.stubs.uno_stubs import install

# Avant toute collecte : un test lancé seul importe la coquille ou la palette
# sans qu'un autre module ait posé les stubs UNO.
install()

# Racine du repo (deux niveaux au-dessus de tests/unit/).
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _reset_process_state():
    from src.mirai.shell import runtime
    runtime.reset_for_tests()


def _cleanup_phantom_dirs():
    # Dossiers nommés d'après un repr de MagicMock (chemin de config mocké).
    for path in glob.glob(os.path.join(_REPO_ROOT, "*MagicMock*")):
        shutil.rmtree(path, ignore_errors=True)


def _cleanup_shared_config_dir():
    # make_job() sans config_dir partage /tmp/test_libreoffice_config : ses
    # fichiers (réglages, instantané DM, ancien cache) fuiraient d'un test à
    # l'autre. On les retire avant ET après chaque test.
    base = "/tmp/test_libreoffice_config"
    shutil.rmtree(os.path.join(base, "mirai"), ignore_errors=True)
    for name in ("config_cache.json", "config.json"):
        try:
            os.remove(os.path.join(base, name))
        except OSError:
            pass


def _reset_credentials():
    try:
        from src.mirai import credentials
    except Exception:
        return
    credentials.use_store(credentials.MemoryStore())
    credentials.forget_all()


def _pin_locale():
    # Chaque test part du français, la langue du LibreOffice que simule
    # `make_job` par défaut. Un test qui en veut une autre la pose lui-même.
    try:
        from src.mirai import i18n
    except Exception:
        return
    i18n.set_locale(i18n.DEFAULT_LOCALE)


class _FastClock:
    """Module `time` vu par la coquille : `sleep` rend la main tout de suite et
    avance d'autant `time()`, pour que les boucles à échéance se terminent."""

    def __init__(self):
        self._elapsed = 0.0

    def sleep(self, seconds):
        self._elapsed += seconds
        time.sleep(0)

    def time(self):
        return time.time() + self._elapsed

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def fast_clock(monkeypatch):
    """Les attentes de la coquille et des fichiers locaux ne coûtent plus de
    temps réel."""
    from src.mirai import entrypoint, local_config
    from src.mirai.shell import model_list
    clock = _FastClock()
    monkeypatch.setattr(entrypoint, "time", clock)
    monkeypatch.setattr(local_config, "time", clock)
    monkeypatch.setattr(model_list, "time", clock)
    return clock


@pytest.fixture
def package(tmp_path, monkeypatch):
    """Écrit les réglages embarqués dans l'OXT, à poser avant la première instance."""
    from src.mirai import local_config
    path = tmp_path / "oxt" / local_config.PACKAGE_CONFIG_FILE

    def write(**values):
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")

    monkeypatch.setattr(local_config, "package_config_candidates", lambda module_dir: [str(path)])
    return write


@pytest.fixture
def developer_version(package):
    """Une version développeur : l'utilisateur y règle lui-même son service d'IA."""
    package(developer=True)


class _ShiftedClock:
    """Module `time` vu par la coquille, en avance de `ahead` secondes ; ses
    attentes durent leur temps réel."""

    def __init__(self):
        self.ahead = 0.0

    def time(self):
        return time.time() + self.ahead

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def later(monkeypatch):
    """`later(301)` : la coquille se croit 301 s plus tard, sans que ses attentes
    raccourcissent (une requête retenue en vol l'est en temps réel)."""
    from src.mirai import credentials, entrypoint, local_config
    from src.mirai.shell import model_list
    clock = _ShiftedClock()
    monkeypatch.setattr(entrypoint, "time", clock)
    monkeypatch.setattr(local_config, "time", clock)
    monkeypatch.setattr(model_list, "time", clock)
    monkeypatch.setattr(credentials, "time", clock)

    def advance(seconds):
        clock.ahead += seconds
    return advance


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Aucun test unitaire n'atteint le vrai réseau : une requête qu'il n'a pas
    prévue échoue comme sur un poste hors ligne."""
    from tests.stubs.fake_network import FakeNetwork
    fake = FakeNetwork()
    fake.install(monkeypatch)
    yield fake
    # Un thread lancé par le test (télémétrie) peut émettre après lui : attendu
    # ici, sa requête ne part ni vers le vrai réseau ni dans le test suivant.
    fake.settle()


@pytest.fixture
def network(_offline):
    """Faux réseau sous la coquille ; le test échoue si une requête est partie
    sans qu'il lui ait prévu de réponse."""
    yield _offline
    _offline.settle()
    assert _offline.unexpected == [], f"requêtes sans réponse prévue : {_offline.unexpected}"


@pytest.fixture
def thread_guard():
    """Enveloppe des faux objets UNO dans un ThreadGuard partagé ; le test
    échoue si l'un d'eux a été touché hors du thread propriétaire."""
    from tests.stubs.thread_guard import ThreadGuard
    violations = []

    def guard(target, owner, path="doc"):
        return ThreadGuard(target, owner, violations, path)

    yield guard
    assert violations == [], f"UNO touché hors du thread principal : {violations}"


@pytest.fixture(autouse=True)
def _isolate_mainjob_state():
    _reset_process_state()
    _reset_credentials()
    _pin_locale()
    _cleanup_shared_config_dir()
    yield
    _pin_locale()
    _reset_process_state()
    _reset_credentials()
    _cleanup_phantom_dirs()
    _cleanup_shared_config_dir()

"""Routes de dispatch : chaque commande déclarée dans oxt/*.xcu, ou posée dans
le menu à l'exécution, atteint son handler, et chaque route de la coquille a un
émetteur.

Une commande sans route finit en « Action indisponible » ; une route sans
émetteur est du code mort qu'aucun test d'usage ne voit.
"""

import os
import re
from unittest.mock import MagicMock, patch

import pytest

from tests.stubs.uno_stubs import install, make_job

install()

from src.mirai.core import astro_synchro  # noqa: E402
from src.mirai.entrypoint import MainJob  # noqa: E402

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_COMMAND = re.compile(r"service:fr\.gouv\.interieur\.mirai\.do\?([A-Za-z]+)(?:&amp;|&)src=([a-z]+)")

# Le handler que chaque commande doit atteindre : (cible, nom).
HANDLERS = {
    "OpenAssistant": ("module", "open_palette"),
    "TestModel": ("module", "test_model_capabilities"),
    "Eloignement": ("module", "open_eloignement"),
    "AstroSynchro": ("module", "synchronize_astro"),
    "settings": ("job", "settings_box"),
    "AboutDialog": ("job", "_show_about_dialog"),
    "Documentation": ("job", "_open_url_config"),
}


def _declared_commands():
    commands = set()
    oxt = os.path.join(_REPO_ROOT, "oxt")
    for name in sorted(os.listdir(oxt)):
        if name.endswith(".xcu"):
            with open(os.path.join(oxt, name), encoding="utf-8") as fh:
                commands |= set(_COMMAND.findall(fh.read()))
    # Posée dans le menu à l'exécution, interrupteur allumé : absente des .xcu.
    commands |= set(_COMMAND.findall(astro_synchro.MENU_COMMAND))
    return sorted(commands)


def test_the_xcu_files_declare_commands():
    assert _declared_commands()


@pytest.mark.parametrize("action,source", _declared_commands())
def test_every_declared_command_reaches_its_handler(action, source):
    assert action in HANDLERS, f"commande {action!r} sans handler attendu dans ce test"
    job = make_job()
    job._needs_first_enrollment = lambda: False
    job._wait_for_config = lambda _action: None
    job._hydrate_config_cache = lambda: None
    job._send_telemetry = MagicMock()
    job._show_message = MagicMock()
    job._report_unhandled_action = MagicMock()
    job.settings_box = MagicMock(return_value={})
    job._show_about_dialog = MagicMock()
    job._open_url_config = MagicMock()

    with patch("src.mirai.core.entry.open_palette") as open_palette, \
            patch("src.mirai.core.entry.test_model_capabilities") as test_model, \
            patch("src.mirai.core.entry.open_eloignement") as open_eloignement, \
            patch("src.mirai.core.entry.synchronize_astro") as synchronize_astro:
        job.trigger(f"{action}&src={source}")

    kind, name = HANDLERS[action]
    if kind == "module":
        handler = {"open_palette": open_palette, "test_model_capabilities": test_model,
                   "open_eloignement": open_eloignement,
                   "synchronize_astro": synchronize_astro}[name]
    else:
        handler = getattr(job, name)
    handler.assert_called_once()
    job._report_unhandled_action.assert_not_called()
    job._show_message.assert_not_called()


def test_every_shell_route_has_an_emitter():
    emitted = {action for action, _ in _declared_commands()}
    orphans = sorted(set(MainJob._SHELL_ACTIONS) - emitted)
    assert orphans == [], f"routes sans émetteur : {orphans}"

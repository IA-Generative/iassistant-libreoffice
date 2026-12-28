"""Compatibility shim for LibreOffice Python loader.

The real implementation lives in src/mirai/entrypoint.py.
"""

import os
import sys

# Ensure the extension root is importable when loaded by UNO/pythonloader.
_THIS_DIR = os.path.dirname(__file__)
if _THIS_DIR and _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from src.mirai.entrypoint import *  # noqa: F401,F403

# L'onglet « Éloignement » du volet latéral est un second service du même
# composant : ses modules sont ainsi ceux de la coquille, état compris. Une
# panne à son import ne doit pas emporter l'assistant.
try:
    from src.mirai.ui.eloignement_volet import FACTORY as _FACTORY
    from src.mirai.ui.eloignement_volet import PanelFactory as _PanelFactory

    g_ImplementationHelper.addImplementation(_PanelFactory, _FACTORY, (_FACTORY,))  # noqa: F405
except Exception:
    pass

# L'onglet « Astro » du volet latéral de Calc : un troisième service, au même titre.
try:
    from src.mirai.ui.astro_volet import FACTORY as _ASTRO_FACTORY
    from src.mirai.ui.astro_volet import PanelFactory as _AstroPanelFactory

    g_ImplementationHelper.addImplementation(  # noqa: F405
        _AstroPanelFactory, _ASTRO_FACTORY, (_ASTRO_FACTORY,))
except Exception:
    pass

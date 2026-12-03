"""Réponses /config du Device Management, telles que le serveur les envoie,
lues dans tests/fixtures/dm/."""

import json
import os

_FOLDER = os.path.join(os.path.dirname(__file__), "..", "fixtures", "dm")


def dm_response(name):
    """La réponse `name` (`v2`, `settings_section`, `flat`, `access_denied`, `keycloak`) :
    un dict neuf à chaque appel, qu'un test peut modifier."""
    with open(os.path.join(_FOLDER, name + ".json"), encoding="utf-8") as handle:
        return json.load(handle)

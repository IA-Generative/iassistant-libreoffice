"""Fonctions que le Device Management peut couper (bloc `features` de /config).

Le DM sert un bloc déjà résolu pour le poste (gabarit, valeurs forcées,
surcharges de cohorte), que le client remplace en entier à chaque réponse :
aucune fusion ici, aucune valeur locale. Seule la valeur `false` coupe une
fonction ; un flag absent vaut activé, pour qu'un DM qui ne connaît pas encore
un flag ne coupe rien.

Module commun, bibliothèque standard seulement : la coquille et =PROMPT() le
partagent. La coquille retient le dernier bloc servi dans son état de
processus ; =PROMPT(), qui n'y a pas accès, lit celui de l'instantané.
"""

WRITER_ASSISTANT = "writer_assistant"
CALC_ASSISTANT = "calc_assistant"
DOCUMENT_ANALYSIS = "document_analysis"
CALC_PROMPT_FUNCTION = "calc_prompt_function"
# Déclarés au DM par `featureToggles` de dm-config.json : son catalogue ne
# connaît que les flags du gabarit importé.
FLAGS = (WRITER_ASSISTANT, CALC_ASSISTANT, DOCUMENT_ANALYSIS, CALC_PROMPT_FUNCTION)


def served(response):
    """Bloc `features` de cette réponse /config ; None si elle n'en porte pas
    (accès refusé, autre schéma)."""
    if not isinstance(response, dict):
        return None
    meta = response.get("meta")
    features = response.get("features")
    if not isinstance(meta, dict) or meta.get("schema_version") != 2:
        return None
    return dict(features) if isinstance(features, dict) else None


def enabled(name, last_served, config):
    """Faux si le dernier bloc servi coupe `name` : celui du processus
    (`last_served`), sinon celui que garde l'instantané de `config`."""
    features = last_served if last_served is not None else config.snapshot().get("features")
    return not (isinstance(features, dict) and features.get(name) is False)

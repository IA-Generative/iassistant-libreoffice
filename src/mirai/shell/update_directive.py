"""Directive de mise à jour que porte une réponse /config du Device Management."""

from ..log_setup import log_to_file


def to_apply(response, installed_version, developer_build):
    """La directive à exécuter, ou None : rien d'annoncé, version cible déjà
    installée, ou version développeur, que seul son auteur remplace."""
    directive = response.get("update")
    if not isinstance(directive, dict) or directive.get("action") not in ("update", "rollback"):
        log_to_file("No update directive in EnrichedConfigResponse")
        return None
    target = str(directive.get("target_version", "")).strip()
    installed = str(installed_version or "").strip()
    if target and target == installed:
        log_to_file(f"Update skipped: already at target version {target}")
        return None
    if developer_build:
        log_to_file(f"Update skipped: a developer version never updates itself (target {target})")
        return None
    return directive

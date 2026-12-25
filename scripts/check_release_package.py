#!/usr/bin/env python3
"""Refuse de publier un OXT qui n'est pas fait pour l'être, d'après la
configuration qu'il embarque : le contrôle vaut quelle que soit la façon dont le
paquet a été construit.

- Une version développeur (construite avec --dev) n'est jamais publiée.
- Avec --deploy, une version sans Device Management (coupé, ou dont l'adresse
  manque) est refusée aussi : les postes qui la recevraient n'interrogeraient
  plus leur DM, et aucune campagne ne pourrait les ramener.

Usage : check_release_package.py [--deploy] <paquet.oxt>
"""
import argparse
import json
import sys
import zipfile


def refusal(path, deploy):
    """Pourquoi ce paquet ne peut pas partir, ou None."""
    try:
        with zipfile.ZipFile(path) as archive:
            config = json.loads(archive.read("config.default.json"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        return f"config.default.json illisible dans le paquet ({exc})"
    if not isinstance(config, dict):
        return "config.default.json n'est pas un objet JSON"
    if config.get("developer"):
        return "version développeur, à ne jamais publier"
    dm_on = str(config.get("enabled")).strip().lower() in ("1", "true", "yes", "on")
    urls = config.get("bootstrap_urls")
    named = [*(urls if isinstance(urls, list) else []), config.get("bootstrap_url")]
    if deploy and not (dm_on and any(str(url or "").strip() for url in named)):
        return ("version sans Device Management : les postes qui la recevraient "
                "ne reviendraient plus vers leur DM")
    return None


def main():
    parser = argparse.ArgumentParser(description="Contrôle d'un OXT avant publication")
    parser.add_argument("package")
    parser.add_argument("--deploy", action="store_true",
                        help="le paquet va être servi par un Device Management")
    args = parser.parse_args()
    reason = refusal(args.package, args.deploy)
    if reason:
        sys.exit(f"ERROR: paquet refusé, {args.package} : {reason}")
    print(f"Paquet accepté : {args.package}")


if __name__ == "__main__":
    main()

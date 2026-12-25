#!/usr/bin/env bash
set -euo pipefail

# Attache un OXT à une release GitHub, une fois son contenu contrôlé : une
# version développeur n'est jamais publiée.
# Usage : ./scripts/attach-release-package.sh <tag> <paquet.oxt>
python3 "$(dirname "$0")/check_release_package.py" "$2"
gh release upload "$1" "$2"

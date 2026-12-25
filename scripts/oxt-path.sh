# Chemin de l'OXT de la version courante, à sourcer par les scripts qui le
# construisent ou le reprennent : dist/ garde les paquets des versions passées.
# Usage : default_oxt_path <racine du dépôt> [suffixe]
default_oxt_path() {
  local version
  version=$(sed -n 's/.*<version value="\([^"]*\)".*/\1/p' "$1/oxt/description.xml")
  [ -n "$version" ] || { echo "ERROR: version illisible dans $1/oxt/description.xml" >&2; return 1; }
  printf '%s' "$1/dist/iassistant-libreoffice-$version${2:-}.oxt"
}

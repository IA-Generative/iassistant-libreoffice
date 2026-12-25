#!/usr/bin/env bash
# Build LibreOffice OXT package for mirai

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT_DIR/scripts/oxt-path.sh"

INSTALL_AFTER_BUILD=false
RESTART_LIBREOFFICE=false
OUTPUT_PATH=""
CONFIG_PATH=""
DEV_BUILD=false

usage() {
  cat <<USAGE
Usage: $(basename "$0") [options]

Options:
  --install                 Install extension after build (unopkg)
  --restart                 Restart LibreOffice after install
  --config <path>           Config file to embed as config.default.json
  --output <path>           Output OXT file path (default:
                            ./dist/iassistant-libreoffice-<version>.oxt,
                            ./dist/iassistant-libreoffice-<version>-dev.oxt
                            with --dev)
  --dev                     Developer version: never updates itself, refused at
                            release (docs/CONFIGURATIONS.md)
  -h, --help                Show this help
USAGE
}

log() { printf '%s\n' "$*"; }
# stderr : warn() est appelé depuis resolve_config_path, dont la sortie stdout
# est capturée par $(...) — un warning sur stdout corromprait le chemin résolu.
warn() { printf 'WARNING: %s\n' "$*" >&2; }
err() { printf 'ERROR: %s\n' "$*" >&2; }

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    err "Command not found: $1"
    exit 1
  }
}

resolve_config_path() {
  if [ -n "$CONFIG_PATH" ]; then
    [ -f "$CONFIG_PATH" ] || { err "Config file not found: $CONFIG_PATH"; exit 1; }
    printf '%s' "$CONFIG_PATH"
    return
  fi

  local prod="$ROOT_DIR/config/config.default.json"
  local example="$ROOT_DIR/config/config.default.example.json"

  if [ -f "$prod" ]; then
    printf '%s' "$prod"
  elif [ -f "$example" ]; then
    warn "config/config.default.json missing, using config.default.example.json"
    printf '%s' "$example"
  else
    err "No config.default found (config/config.default.json or config/config.default.example.json)"
    exit 1
  fi
}

find_unopkg() {
  local os_name="$1"
  local unopkg_bin
  unopkg_bin="$(command -v unopkg || true)"
  if [ -n "$unopkg_bin" ]; then
    printf '%s' "$unopkg_bin"
    return
  fi

  if [ "$os_name" = "Darwin" ] && [ -x "/Applications/LibreOffice.app/Contents/MacOS/unopkg" ]; then
    printf '%s' "/Applications/LibreOffice.app/Contents/MacOS/unopkg"
    return
  fi

  if [ "$os_name" = "Linux" ]; then
    for candidate in /usr/lib/libreoffice/program/unopkg /usr/bin/unopkg /snap/bin/unopkg; do
      [ -x "$candidate" ] && { printf '%s' "$candidate"; return; }
    done
  fi

  for candidate in \
    "/c/Program Files/LibreOffice/program/unopkg.com" \
    "/c/Program Files/LibreOffice/program/unopkg.exe" \
    "/c/Program Files (x86)/LibreOffice/program/unopkg.com" \
    "/c/Program Files (x86)/LibreOffice/program/unopkg.exe"; do
    [ -x "$candidate" ] && { printf '%s' "$candidate"; return; }
  done

  printf ''
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --install)
      INSTALL_AFTER_BUILD=true
      shift
      ;;
    --restart)
      RESTART_LIBREOFFICE=true
      shift
      ;;
    --config)
      CONFIG_PATH="${2:-}"
      [ -n "$CONFIG_PATH" ] || { err "Missing value for --config"; exit 1; }
      shift 2
      ;;
    --output)
      OUTPUT_PATH="${2:-}"
      [ -n "$OUTPUT_PATH" ] || { err "Missing value for --output"; exit 1; }
      # Normalize to absolute: the zip step runs after `cd "$STAGE_DIR"`, so a
      # relative path would land in the temp dir and be lost on cleanup.
      case "$OUTPUT_PATH" in
        /*) : ;;
        *)  OUTPUT_PATH="$PWD/$OUTPUT_PATH" ;;
      esac
      shift 2
      ;;
    --dev)
      DEV_BUILD=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      err "Unknown option: $1"
      usage
      exit 1
      ;;
  esac
done

if [ -z "$OUTPUT_PATH" ]; then
  # Un nom à part : le fichier sans suffixe est celui que l'on envoie au DM.
  SUFFIX=""
  [ "$DEV_BUILD" = true ] && SUFFIX="-dev"
  OUTPUT_PATH="$(default_oxt_path "$ROOT_DIR" "$SUFFIX")"
fi

require_cmd zip

[ -d "$ROOT_DIR/oxt" ] || { err "Missing directory: oxt"; exit 1; }
[ -d "$ROOT_DIR/src" ] || { err "Missing directory: src"; exit 1; }
[ -f "$ROOT_DIR/main.py" ] || { err "Missing file: main.py"; exit 1; }

CONFIG_IN_USE="$(resolve_config_path)"

mkdir -p "$(dirname "$OUTPUT_PATH")"
if [ -f "$OUTPUT_PATH" ]; then
  log "Removing previous package: $OUTPUT_PATH"
  rm -f "$OUTPUT_PATH"
fi

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

cp -R "$ROOT_DIR/oxt/." "$STAGE_DIR/"
cp "$ROOT_DIR/main.py" "$STAGE_DIR/main.py"
# De src/, seuls partent les modules Python et les données lues à l'exécution.
(
  cd "$ROOT_DIR"
  find src -name "*.py"
  ls src/mirai/locales/*.json src/mirai/CAbundle/*.pem
) | while IFS= read -r rel; do
  mkdir -p "$STAGE_DIR/$(dirname "$rel")"
  cp "$ROOT_DIR/$rel" "$STAGE_DIR/$rel"
done
cp "$CONFIG_IN_USE" "$STAGE_DIR/config.default.json"
# Le profil ne ment pas sur la version : la marque développeur vient de --dev
# seul, et un profil sans DM n'en nomme aucun, car l'extension interroge toute
# adresse qu'elle connaît quand on lui demande de recharger la configuration.
python3 - "$STAGE_DIR/config.default.json" <<'PY' || { err "Profil refusé : $CONFIG_IN_USE"; exit 1; }
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    cfg = json.load(f)
if "developer" in cfg:
    sys.exit("« developer » ne se pose pas dans un profil : construire avec --dev")
dm_on = str(cfg.get("enabled")).strip().lower() in ("1", "true", "yes", "on")
named = [key for key in ("bootstrap_urls", "bootstrap_url", "dm_bootstrap_urls", "last_bootstrap_url")
         if cfg.get(key)]
if named and not dm_on:
    sys.exit("« enabled » coupe le Device Management, mais le profil en nomme un : "
             + ", ".join(named))
PY
# Anti-fuite : la config embarquée d'un profil ONLINE doit être transport-only
# (bootstrap_urls/config_path/enabled). Aucun SSO/keycloak/LLM baké : ils sont servis
# par le DM au runtime. Un profil offline (enabled:false) est exempté (pas de DM).
python3 - "$STAGE_DIR/config.default.json" <<'PY' || { err "Embedded config.default.json leaks non-transport keys (see above)"; exit 1; }
import json, sys
path = sys.argv[1]
with open(path) as f:
    cfg = json.load(f)
allowed = {"configVersion", "enabled", "bootstrap_urls", "bootstrap_url", "bootstrap_insecure_urls", "config_path", "_note", "_description"}
if cfg.get("enabled") is False:
    sys.exit(0)  # offline tier: baking local config is legitimate
leaked = sorted(k for k in cfg if k not in allowed)
if leaked:
    sys.stderr.write("LEAK: clés non-transport bakées dans config.default.json: %s\n" % ", ".join(leaked))
    sys.exit(1)
print("✓ embedded config.default.json: transport-only (no SSO/keycloak/LLM leak)")
PY

if [ "$DEV_BUILD" = true ]; then
  python3 - "$STAGE_DIR/config.default.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    cfg = json.load(f)
cfg["developer"] = True
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=4, ensure_ascii=False)
PY
  log "Version développeur : ne jamais la publier"
fi

# Anti-fuite (2/2) : aucun nom d'hôte interne dans les fichiers suivis par git (profils, docs, tests).
python3 - "$ROOT_DIR" <<'PY' || { err "Des noms d'hôtes internes sont présents dans des fichiers suivis par git"; exit 1; }
import re, subprocess, sys

root = sys.argv[1]
# Domaines internes qui ne doivent JAMAIS être committés. Les placeholders
# (.example, .internal.example, change-me, <HOTE...>) restent autorisés.
FORBIDDEN = re.compile(r"\b[a-z0-9.-]+\.(minint|interieur)\.(fr|gouv\.fr)\b", re.I)
ALLOWED_SUBSTRINGS = ("mirai.interieur.gouv.fr",)   # portail public, documenté

tracked = subprocess.run(["git", "-C", root, "ls-files"],
                         capture_output=True, text=True).stdout.split()
offenders = []
for rel in tracked:
    try:
        with open(f"{root}/{rel}", encoding="utf-8") as fh:
            content = fh.read()
    except (OSError, UnicodeDecodeError):
        continue
    for match in FORBIDDEN.finditer(content):
        host = match.group(0)
        if any(allowed in host for allowed in ALLOWED_SUBSTRINGS):
            continue
        line = content[:match.start()].count("\n") + 1
        offenders.append(f"{rel}:{line} → {host}")

if offenders:
    sys.stderr.write("LEAK: noms d'hôtes internes dans des fichiers versionnés :\n")
    for item in sorted(set(offenders)):
        sys.stderr.write(f"  {item}\n")
    sys.stderr.write("Remplacez-les par des placeholders (.internal.example, <HOTE_...>)\n")
    sys.exit(1)
print("✓ aucun nom d'hôte interne dans les fichiers versionnés")
PY
# Calc functions reference for formula generation
mkdir -p "$STAGE_DIR/config"
if [ -f "$ROOT_DIR/config/calc-functions.json" ]; then
  cp "$ROOT_DIR/config/calc-functions.json" "$STAGE_DIR/config/calc-functions.json"
fi
# Device Management packaging
# Version et identifiant de l'extension, seule source : description.xml
OXT_VERSION=$(sed -n 's/.*<version value="\([^"]*\)".*/\1/p' "$STAGE_DIR/description.xml" 2>/dev/null || echo "")
OXT_IDENTIFIER=$(sed -n 's/.*<identifier value="\([^"]*\)".*/\1/p' "$STAGE_DIR/description.xml" 2>/dev/null || echo "")

# La licence affiche la version de description.xml, seule source de version.
if [ -n "$OXT_VERSION" ] && [ -f "$STAGE_DIR/registration/license.txt" ]; then
  sed -i.bak "s|@VERSION@|${OXT_VERSION}|" "$STAGE_DIR/registration/license.txt"
  rm -f "$STAGE_DIR/registration/license.txt.bak"
fi

# dm-manifest.json : métadonnées lues par le DM à l'upload. La copie embarquée
# prend la version de description.xml et un changelog dérivé de CHANGELOG.md.
if [ -f "$ROOT_DIR/dm-manifest.json" ]; then
  if [ -n "$OXT_VERSION" ]; then
    python3 "$ROOT_DIR/scripts/dm_manifest.py" "$ROOT_DIR/dm-manifest.json" \
      "$STAGE_DIR/dm-manifest.json" "$OXT_VERSION" "$OXT_IDENTIFIER" "$ROOT_DIR/CHANGELOG.md" \
      || { err "dm-manifest.json embarqué impossible à produire"; exit 1; }
  else
    cp "$ROOT_DIR/dm-manifest.json" "$STAGE_DIR/dm-manifest.json"
  fi
fi

# dm-config.json — config template for DM (default + profiles)
if [ -f "$ROOT_DIR/dm-config.json" ]; then
  cp "$ROOT_DIR/dm-config.json" "$STAGE_DIR/dm-config.json"
fi

# Documentation — README, notice, licence
mkdir -p "$STAGE_DIR/docs"
[ -f "$ROOT_DIR/README.md" ] && cp "$ROOT_DIR/README.md" "$STAGE_DIR/docs/README.md"
[ -f "$ROOT_DIR/docs/notice-utilisateur.md" ] && cp "$ROOT_DIR/docs/notice-utilisateur.md" "$STAGE_DIR/docs/notice-utilisateur.md"
[ -f "$STAGE_DIR/registration/license.txt" ] && cp "$STAGE_DIR/registration/license.txt" "$STAGE_DIR/docs/license.txt"
[ -f "$ROOT_DIR/LICENSE" ] && cp "$ROOT_DIR/LICENSE" "$STAGE_DIR/LICENSE"

find "$STAGE_DIR" -name ".DS_Store" -delete

log "Creating package: $OUTPUT_PATH"
(
  cd "$STAGE_DIR"
  zip -r "$OUTPUT_PATH" . \
    -x "*.git*"
) >/dev/null

log "OK: Package created: $OUTPUT_PATH"

# Verify DM-required files are present
_dm_ok=true
_oxt_files=$(unzip -l "$OUTPUT_PATH" 2>/dev/null)
for _check in "dm-manifest.json" "dm-config.json" "description.xml" "assets/logo.png" "docs/README.md" "docs/notice-utilisateur.md" "docs/license.txt" "registration/license.txt" "LICENSE" "config/calc-functions.json"; do
  if ! echo "$_oxt_files" | grep -qF "$_check"; then
    warn "Missing in package: $_check"
    _dm_ok=false
  fi
done
if [ "$_dm_ok" = true ]; then
  log "DM packaging: all required files present"
fi
[ -n "$OXT_VERSION" ] && log "Version: $OXT_VERSION"

if [ "$INSTALL_AFTER_BUILD" != true ]; then
  exit 0
fi

OS_NAME="$(uname -s)"
if [ "$OS_NAME" = "Darwin" ]; then
  osascript -e 'tell application "LibreOffice" to quit' >/dev/null 2>&1 || true
elif [ "$OS_NAME" = "Linux" ]; then
  pkill -f soffice.bin >/dev/null 2>&1 || true
  pkill -f soffice >/dev/null 2>&1 || true
else
  taskkill //IM soffice.bin //F >/dev/null 2>&1 || true
  taskkill //IM soffice.exe //F >/dev/null 2>&1 || true
fi

UNOPKG_BIN="$(find_unopkg "$OS_NAME")"
[ -n "$UNOPKG_BIN" ] || { err "unopkg not found"; exit 1; }

# Lock résiduel : si aucun LibreOffice ne tourne mais qu'un .lock traîne
# (session précédente crashée), unopkg refuse de démarrer. On le retire.
for LOCK_FILE in \
  "$HOME/Library/Application Support/LibreOffice/4/.lock" \
  "$HOME/.config/libreoffice/4/.lock"; do
  if [ -f "$LOCK_FILE" ] && ! pgrep -f "soffice" >/dev/null 2>&1; then
    warn "stale LibreOffice lock removed: $LOCK_FILE"
    rm -f "$LOCK_FILE"
  fi
done

log "Installing extension via unopkg..."
# NB: certaines versions d'unopkg ne connaissent pas --replace ; -f (force) écrase.
if ! "$UNOPKG_BIN" add -f "$OUTPUT_PATH" >/dev/null 2>&1; then
  warn "add -f failed, fallback to remove + add"
  "$UNOPKG_BIN" remove "$OXT_IDENTIFIER" >/dev/null 2>&1 || true
  printf "yes\n" | "$UNOPKG_BIN" add "$OUTPUT_PATH"
fi

log "OK: Extension installed"
if [ "$RESTART_LIBREOFFICE" = true ] && [ "$OS_NAME" = "Darwin" ]; then
  log "Restarting LibreOffice..."
  open -a "LibreOffice"
fi

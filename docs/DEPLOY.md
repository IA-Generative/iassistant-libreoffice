# Deployer une nouvelle version MIrAI dans Device Management

## Prerequis

- Acces au repo `AssistantMiraiLibreOffice`
- Variable `DM_ADMIN_TOKEN` configuree (token admin DM)
- URL du bootstrap DM (ex: `https://bootstrap.fake-domain.name`)

## Deploiement automatise (recommande)

Un seul appel fait tout : upload de l'artefact, creation de la version,
extraction des manifests, creation de la campagne de rollout.

### 1. Publier la version

Les versions sont publiees par release-please (`.github/workflows/release.yml`) :

1. Fusionner `develop` dans `master`. release-please ouvre ou met a jour la PR
   « chore(master): release X.Y.Z », qui porte la version dans
   `oxt/description.xml` et le `CHANGELOG.md`, deduits des messages de commit
   (Conventional Commits ; seuls `feat`, `fix`, `perf` et `revert` y figurent).
2. Fusionner cette PR : le tag `vX.Y.Z` et la release GitHub sont crees, et
   l'OXT de production `iassistant-libreoffice-X.Y.Z.oxt` y est attache.
3. Fusionner `master` dans `develop`, pour y ramener la version et le
   `CHANGELOG.md`.

Le changelog affiche par le Device Management est derive de `CHANGELOG.md` au
build (`scripts/dm_manifest.py`). Les entrees d'avant release-please restent
dans `dm-manifest.json` et suivent les entrees derivees.

Prerequis du depot : le secret `MIRAI_PROD_CONFIG_JSON` (configuration de
production, transport seul) et l'option « Allow GitHub Actions to create and
approve pull requests ».

### 2. Deployer

Depuis le tag de la version (`git checkout vX.Y.Z`) :

```bash
# Immediat (100% direct) : toute release tant que device-management#49 n'est pas livre
./scripts/deploy-release.sh \
  --bootstrap-url https://bootstrap.fake-domain.name \
  --config config/profiles/config.default.production.json \
  --strategy immediate

# Canary (rollout progressif), une fois device-management#49 livre
./scripts/deploy-release.sh \
  --bootstrap-url https://bootstrap.fake-domain.name \
  --config config/profiles/config.default.integration.json \
  --strategy canary
```

L'environnement cible est defini par `--bootstrap-url` + `--config` (sans
`--config`, le build prend `config/config.default.json`, fichier local non suivi).
Les profils `config.default.integration.json` et `config.default.production.json`
sont a creer depuis les `.example` (gitignores).

Le script utilise l'endpoint unifie `POST /api/plugins/{slug}/deploy` qui
fait tout en une seule requete :

```bash
curl -X POST https://bootstrap.fake-domain.name/api/plugins/mirai-libreoffice/deploy \
  -H "X-Admin-Token: $DM_ADMIN_TOKEN" \
  -F "binary=@dist/iassistant-libreoffice-X.Y.Z.oxt" \
  -F "strategy=immediate"
```

Reponse :

```json
{
  "ok": true,
  "plugin_id": 6,
  "version": "0.0.8.0.0",
  "version_id": 12,
  "artifact_id": 9,
  "campaign_id": 10,
  "checksum": "sha256:cb16c2b9...",
  "strategy": "immediate"
}
```

`deploy-release.sh` controle le paquet avant l'envoi, avec `scripts/check_release_package.py --deploy`. Il refuse une version developpeur (construite avec `--dev`) et une version sans Device Management (coupe, ou sans adresse), dont les postes ne reviendraient plus vers leur DM. Le workflow `release.yml` lance le meme controle sans `--deploy` : il refuse la version developpeur, et accepterait une version sans DM (il n'en construit pas).

Limite : ni ce `curl` ni la console du DM n'appellent ce controle. Avant un envoi a la main, le lancer soi-meme :

```bash
python3 scripts/check_release_package.py --deploy dist/iassistant-libreoffice-X.Y.Z.oxt
```

### 3. Suivre le deploiement

```bash
# Progression de la campagne
curl -s -H "X-Admin-Token: $DM_ADMIN_TOKEN" \
  https://bootstrap.fake-domain.name/api/campaigns/{id}/progress \
  | python3 -m json.tool

# Console admin (navigateur)
open "https://bootstrap.fake-domain.name/admin/campaigns"
```

### 4. Pause / Abort

```bash
# Mettre en pause
curl -s -X PATCH -H "X-Admin-Token: $DM_ADMIN_TOKEN" \
  https://bootstrap.fake-domain.name/api/campaigns/{id}/pause

# Annuler et rollback
curl -s -X PATCH -H "X-Admin-Token: $DM_ADMIN_TOKEN" \
  https://bootstrap.fake-domain.name/api/campaigns/{id}/abort
```

## Strategies de rollout

Tant que device-management#49 (version minimale du plugin) n'est pas livre,
toute release part en `immediate` pour tout le parc : c'est le defaut du script.

### `canary`

Deploiement progressif en 3 paliers automatiques :

| Palier | Pourcentage | Duree | Description |
|--------|-------------|-------|-------------|
| 1 | 5% | 24h | **Canary** — quelques utilisateurs testent |
| 2 | 25% | 48h | **Early adopters** — validation plus large |
| 3 | 100% | - | **General availability** — tout le monde |

Le pourcentage est calcule par un hash du `client_uuid` du device.
C'est **deterministe** : le meme device est toujours dans le meme palier.
Les paliers avancent **automatiquement** en fonction du temps ecoule depuis
la creation de la campagne — aucune action manuelle requise.

Timeline typique :
- **T+0** : 5% des devices recoivent la mise a jour
- **T+24h** : 25% des devices
- **T+72h** : 100% des devices

### `immediate` (defaut)

Deploiement a 100% immediatement, sans palier. Tous les devices recoivent
la mise a jour au prochain appel config.

A utiliser pour :
- Corrections de securite urgentes
- Environnements de test/integration
- Petites populations de devices

### Options supplementaires

```bash
# Cibler un cohort specifique
./scripts/deploy-release.sh \
  --bootstrap-url https://bootstrap.fake-domain.name \
  --strategy immediate \
  --cohort-id 3

# Urgence critique (affichage different cote plugin)
./scripts/deploy-release.sh \
  --bootstrap-url https://bootstrap.fake-domain.name \
  --strategy immediate \
  --urgency critical
```

## Deploiement manuel (sans script)

### Etape 1 — Partir du tag de la version

```bash
git checkout vX.Y.Z
```

Rien a modifier a la main : release-please a porte la version dans
`oxt/description.xml`, seule source de version. Au build, la licence et le
`dm-manifest.json` embarque (changelog derive de `CHANGELOG.md`) en sont
deduits.

### Etape 2 — Builder le package

```bash
./scripts/02-build-oxt.sh --config config/profiles/config.default.integration.json
```

Resultat : `dist/iassistant-libreoffice-X.Y.Z.oxt`, `X.Y.Z` etant la version de `oxt/description.xml`.

Avec `--dev`, le resultat est `dist/iassistant-libreoffice-X.Y.Z-dev.oxt`. Une version developpeur ne se publie pas (voir CONFIGURATIONS.md, section sur les versions a construire).

### Etape 3 — Deployer via l'endpoint unifie

```bash
python3 scripts/check_release_package.py --deploy dist/iassistant-libreoffice-X.Y.Z.oxt &&
curl -X POST \
  https://bootstrap.fake-domain.name/api/plugins/mirai-libreoffice/deploy \
  -H "X-Admin-Token: $DM_ADMIN_TOKEN" \
  -F "binary=@dist/iassistant-libreoffice-X.Y.Z.oxt" \
  -F "strategy=immediate" \
  -F "urgency=normal"
```

L'endpoint gere automatiquement :
- Upload et stockage de l'artefact (upsert)
- Creation de la version (upsert + deprecation des anciennes)
- Extraction de `dm-config.json` et `dm-manifest.json` depuis le `.oxt`
- Creation de la campagne (auto-complete les anciennes)

Le catalogue du DM ne connait que les flags `featureToggles` du gabarit importe : pour
que les flags de fonctions y figurent, reimporter `dm-config.json` (extrait du `.oxt`) sur
le DM. Les coupures par cohorte ou les valeurs forcees se posent ensuite cote DM
(voir CONFIGURATIONS.md, « Fonctions coupées par le Device Management »).

## Rollback

Redeployer une version anterieure depuis son tag : le script construit l'OXT du
code extrait, dont la version vient de `description.xml`. Ne pas passer
`--version`, qui ne change que l'etiquette envoyee au DM, pas le code construit.

```bash
# Deployer l'ancienne version en urgence
git checkout vX.Y.Z
./scripts/deploy-release.sh \
  --bootstrap-url https://bootstrap.fake-domain.name \
  --config config/profiles/config.default.production.json \
  --strategy immediate
```

## Comment ca marche cote plugin

1. Le plugin appelle `/config/{slug}/config.json` au demarrage et a chaque action
2. Le DM compare la version du plugin (`X-Plugin-Version` header) avec la campagne active
3. Si une mise a jour est disponible, le DM renvoie un bloc `"update"` dans la reponse
4. Le plugin telecharge l'artefact via `/catalog/{slug}/download` avec failover
   multi-bootstrap, puis verifie le checksum SHA-256
5. Installation par `addExtension` sur le thread principal (in-process, aucun
   processus enfant), sinon boite "mise a jour bloquee" avec bouton "Ouvrir le
   dossier". Apres installation, le plugin ferme LibreOffice proprement. Un
   refus n'est pas repropose avant 24 h
6. Le plugin rapporte le statut au DM via `/update/status`

Details : [mise-a-jour.md](mise-a-jour.md)

## Simulation (test sans impact)

```bash
# Simuler 100 devices
python3 tests/simulation/deploy_simulator.py \
  --devices 100 \
  --bootstrap-url https://bootstrap.fake-domain.name \
  --profile int
```

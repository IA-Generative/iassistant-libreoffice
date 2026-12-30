# Les deux configurations de travail

> Deux tiers permettent de faire tourner le plugin de bout en bout : un **DM local en Docker
> avec Ollama** (développement hors ligne, pas de coût, pas de dépendance réseau) et le
> **DM Scaleway** (l'existant, partagé). Ce document décrit les deux, la bascule dans les
> deux sens, et ce qu'il faut vérifier à chaque fois.
>
> **Aucun secret, aucun jeton, aucune URL interne réelle dans ce fichier.** Tout ce qui
> ressemble à `<QUELQUE_CHOSE>` est un placeholder à remplacer localement.
>
> État de vérification : les deux tiers ont été exercés le **2026-07-26** ; ce qui est
> marqué ✅ a été observé, pas supposé.

## Vue d'ensemble

| | **DM local (Docker + Ollama)** | **DM Scaleway** |
|---|---|---|
| Usage | développement, démo hors ligne, tests destructifs | intégration et production |
| Base bootstrap | `http://localhost:8089` | `https://<BOOTSTRAP_HOST>` |
| Profil DM | `?profile=dev` | `?profile=prod` |
| Profil plugin | `config/profiles/config.default.dev.json` | `config.default.production.json` / `config.default.kubernetes.json` (à créer depuis les `.example`, gitignorés) |
| Backend LLM | Ollama sur l'hôte (`llama3.2:latest`) | passerelle LLM du ministère |
| SSO Keycloak | absent par défaut (voir « mode dev sans SSO ») | Keycloak réel, flux PKCE complet |
| Coût d'un appel | nul | facturé |
| Purge / remise à zéro | `docker compose down -v` | impossible — ne jamais tester de scénarios destructifs |

---

## Versions à construire

`scripts/02-build-oxt.sh` produit quatre versions, selon l'option `--dev` et le profil passé à `--config`. Le fichier est celui de la colonne, sauf avec `--output`. Dans la colonne, `X.Y.Z` est la version de `oxt/description.xml`.

| Version | Commande | Fichier | Comportement |
|---|---|---|---|
| Normale | `--config <profil avec DM>` | `dist/iassistant-libreoffice-X.Y.Z.oxt` | Interroge le Device Management (DM) et se met à jour seule. Publiable. |
| Développeur | `--dev --config <profil avec DM>` | `dist/iassistant-libreoffice-X.Y.Z-dev.oxt` | Comme la normale, mais ignore toute mise à jour ou retour arrière annoncé par le DM. « À propos » affiche « Version X (développeur) » sans bouton « Mises à jour ». Jamais publiable. |
| Sans DM | `--config config/profiles/config.default.local-llm.json` | `dist/iassistant-libreoffice-X.Y.Z.oxt` | Ne consulte aucun DM. Pas de bouton « Mises à jour », pas de télémétrie. Acceptée pour une release GitHub, refusée par `deploy-release.sh`. |
| Sans DM, développeur | `--dev --config config/profiles/config.default.local-llm.json` | `dist/iassistant-libreoffice-X.Y.Z-dev.oxt` | Les deux comportements ci-dessus. |

Règles :

- Une version développeur ignore toute mise à jour ou retour arrière annoncé par le DM, quelle que soit son urgence. Une ligne va au journal, rien n'est envoyé au DM.
- La marque développeur n'est écrite que par `--dev`, dans le `config.default.json` embarqué, et n'est lue que dans l'OXT. Ni `settings.json` ni le DM ne la posent ni ne l'effacent.
- Le script refuse un profil qui contient la clé `developer`, et un profil qui coupe le DM (`enabled` à faux) tout en nommant une URL (`bootstrap_urls`, `bootstrap_url`, `dm_bootstrap_urls` ou `last_bootstrap_url`).
- Une version développeur se remplace à la main : installer un OXT normal pour en sortir.
- Le profil `local-llm` coupe la télémétrie (`telemetryEnabled: false`). Un profil dérivé peut la rallumer avec `telemetryEnabled: true`.
- Ce que la publication refuse est décrit dans [DEPLOY.md](DEPLOY.md).

---

## Tier 1 — DM local en Docker + Ollama

### Prérequis

- Docker Desktop en marche.
- Ollama installé avec un modèle léger :
  ```bash
  ollama serve                     # doit répondre sur http://localhost:11434
  ollama pull llama3.2             # ~2 Go, suffisant pour le développement
  curl -s http://localhost:11434/v1/models   # ✅ doit lister llama3.2:latest
  ```
- Le dépôt voisin `../device-management` présent, avec `deploy/docker/.env` et
  `deploy/docker/.env.secrets` (les copier depuis les `.example` au premier usage).

### Architecture réelle de la pile

Cinq services. **Deux chemins distincts mènent au LLM** — c'est le point qui fait perdre
le plus de temps :

| Service | Port hôte | Rôle | Variable d'amont LLM |
|---|---|---|---|
| `device-management` | **8089** | `/config`, `/enroll`, `/telemetry`, `/update` | — |
| `llm-proxy` | 8090 | **sert `/llm/v1` au plugin** (mode proxy DM) | **`LLM_BASE_URL`** |
| `relay-assistant` (nginx) | 8088 | chemin relais historique | `RELAY_LLM_UPSTREAM` |
| `queue-worker` | — | traitement asynchrone | — |
| `postgres-local` | 5433 | base (profil `postgres-local`) | — |

> ⚠️ Le plugin en mode proxy DM appelle `/llm/v1` : la variable qui compte est donc
> **`LLM_BASE_URL`** (service `llm-proxy`), pas seulement `RELAY_LLM_UPSTREAM`.
> Régler les deux évite toute ambiguïté.

### Trois pièges de démarrage — vérifiés

1. **Conflit de nom de réseau.** Le compose déclare `telemetry: {external: true, name: docker_default}` ;
   lancé depuis `deploy/docker/`, le projet compose s'appelle « docker » et veut créer un
   réseau *default* du même nom → `network docker_default was found but has incorrect label`.
   **Parade : imposer un nom de projet** (`-p mirai-dm-local`), et créer une fois pour toutes
   les réseaux externes attendus.
2. **`DATABASE_ADMIN_URL` n'est pas surchargeable par l'environnement.** Il n'apparaît pas dans
   le bloc `environment:` du compose : il n'arrive que par `env_file: .env`. Une variable de
   shell est donc **ignorée**, et le conteneur meurt sur
   `could not translate host name "postgres"`. **Parade : un fichier d'override compose**
   (le bloc `environment:` est prioritaire sur `env_file`).
3. **`/enroll` exige un jeton porteur même quand la vérification est désactivée.**
   `DM_AUTH_VERIFY_ACCESS_TOKEN=false` ne dispense pas de l'en-tête : le code lit l'e-mail
   dans le jeton et refuse en 401 si le résultat est vide.

### Fichier d'override

`deploy/docker/docker-compose.ollama.yml` (à créer localement, **ne pas committer** s'il
contient des valeurs propres au poste) :

```yaml
services:
  device-management:
    environment:
      DATABASE_URL: postgresql://dev:dev@postgres-local:5432/bootstrap
      DATABASE_ADMIN_URL: postgresql://dev:dev@postgres-local:5432/bootstrap
      LLM_BASE_URL: http://host.docker.internal:11434/v1
      LLM_API_TOKEN: ollama-local-noauth
      DEFAULT_MODEL_NAME: llama3.2:latest
      # Dev local sans Keycloak. NE JAMAIS activer ailleurs.
      DM_AUTH_VERIFY_ACCESS_TOKEN: "false"
  queue-worker:
    environment:
      DATABASE_URL: postgresql://dev:dev@postgres-local:5432/bootstrap
      DATABASE_ADMIN_URL: postgresql://dev:dev@postgres-local:5432/bootstrap
  llm-proxy:
    environment:
      DATABASE_URL: postgresql://dev:dev@postgres-local:5432/bootstrap
      DATABASE_ADMIN_URL: postgresql://dev:dev@postgres-local:5432/bootstrap
      LLM_BASE_URL: http://host.docker.internal:11434/v1
      LLM_API_TOKEN: ollama-local-noauth
      DEFAULT_MODEL_NAME: llama3.2:latest
  relay-assistant:
    environment:
      RELAY_LLM_UPSTREAM: http://host.docker.internal:11434/v1
```

### Démarrage

```bash
cd ../device-management/deploy/docker

# Une seule fois : les réseaux déclarés externes par le compose
docker network create owui-net    2>/dev/null || true
docker network create docker_default 2>/dev/null || true

docker compose -p mirai-dm-local \
  -f docker-compose.yml -f docker-compose.ollama.yml \
  --profile postgres-local up -d --build
```

### Vérifications ✅

```bash
# 1. Le DM répond et sert bien le contrat d'auth /llm/v1
curl -s "http://localhost:8089/config/mirai-libreoffice/config.json?profile=dev"
#    ✅ HTTP 200, et le bloc "config" contient llmEndpoint, llmToken,
#       llmTokenExpiresAt, embdUrl  (llmToken vide tant qu'on n'est pas enrôlé)

# 2. Sans identifiants, /llm/v1 refuse — message attendu, ce n'est pas une panne
curl -s http://localhost:8089/llm/v1/models
#    ✅ HTTP 401 "Missing credentials: provide X-Relay-Client/X-Relay-Key headers
#       or Authorization: Bearer <llmToken>"
```

### Chaîne complète, sans le plugin ✅

Utile pour distinguer un problème de serveur d'un problème de plugin.

```bash
# Jeton de dev NON SIGNÉ — accepté uniquement parce que
# DM_AUTH_VERIFY_ACCESS_TOKEN=false. Jamais hors du poste de dev.
TOK=$(python3 -c "
import base64,json
b=lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
print(b({'alg':'none','typ':'JWT'})+'.'+b({'email':'dev@local.test','sub':'dev-local'})+'.sig')")

# 1) Enrôlement → paire relais (credential maître, 30 j)
curl -s -X POST http://localhost:8089/enroll \
  -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' \
  -d '{"device_type":"libreoffice","device_name":"dev-poste",
       "plugin_uuid":"<UUID>","client_uuid":"<UUID>"}'
#    ✅ {"ok":true, "relayClientId":"rc_…", "relayClientKey":"…", "relayKeyExpiresAt":…}

# 2) /config AVEC les en-têtes relais → mint du llmToken (scopé llm, TTL 1 h)
curl -s "http://localhost:8089/config/mirai-libreoffice/config.json?profile=dev" \
  -H "X-Relay-Client: <RELAY_CLIENT_ID>" -H "X-Relay-Key: <RELAY_CLIENT_KEY>"
#    ✅ config.llmToken non vide, et llm_api_tokens = la MÊME valeur

# 3) Appel LLM réel sur Ollama, avec le llmToken SEUL
curl -s http://localhost:8089/llm/v1/chat/completions \
  -H "Authorization: Bearer <LLM_TOKEN>" -H 'Content-Type: application/json' \
  -d '{"model":"llama3.2:latest","max_tokens":20,
       "messages":[{"role":"user","content":"Réponds exactement: QUALIF-OK"}]}'
#    ✅ HTTP 200, choices[0].message.content = "QUALIF-OK !",
#       et un bloc "usage" (prompt_tokens/completion_tokens/total_tokens)
```

> Le bloc `usage` est renvoyé spontanément par ce chemin : la jauge de jetons peut
> afficher une valeur exacte sans jamais ajouter `stream_options` à la requête.

**Règle d'or de l'en-tête** — sur `/llm/v1`, envoyer **le `llmToken` seul**. Dès que
`X-Relay-Client` est présent, le DM bascule sur la branche relais et échoue en 401
**sans repli** vers le Bearer. La paire relais reste réservée à `/config`, `/telemetry`
et `/update/status`.

### Basculer le plugin sur le tier local

```bash
cd <racine du dépôt>
./scripts/00-clean-install.sh --uninstall
./scripts/02-build-oxt.sh --config config/profiles/config.default.dev.json   # bootstrap http://localhost:8089, ?profile=dev
/Applications/LibreOffice.app/Contents/MacOS/unopkg add --force --suppress-license \
  "$PWD/dist/iassistant-libreoffice-X.Y.Z.oxt"
```

Puis, dans LibreOffice, dérouler un **vrai** enrôlement.

### Télémétrie locale

Le point d'entrée `/telemetry/v1/traces` exige un jeton porteur de télémétrie **ou** un
en-tête `X-Client-UUID` — les en-têtes `X-Relay-*` seuls ne suffisent pas
(`401 "Missing telemetry Bearer token or X-Client-UUID header."`, vérifié).

### Arrêt

```bash
docker compose -p mirai-dm-local -f docker-compose.yml -f docker-compose.ollama.yml \
  --profile postgres-local down          # -v en plus pour repartir d'une base vide
```

---

## Tier 2 — DM Scaleway

### Configuration en place

| | |
|---|---|
| Base bootstrap | `https://<BOOTSTRAP_HOST>` (Kapsule Scaleway) |
| Profil DM | `?profile=prod` |
| Profils plugin | `config/profiles/config.default.production.json`, `config.default.kubernetes.json` (à créer depuis les `.example`, gitignorés) |
| SSO | Keycloak réel, flux PKCE, callback `http://localhost:28443/callback` |
| Déploiement | `cd ../device-management && ./scripts/k8s/deploy.sh scaleway` |
| Dépôt de référence | **`device-management-private`** pour l'environnement `prod-sdid` |

Disponibilité vérifiée le 2026-07-26 : ✅ `/config?profile=prod` → **HTTP 200 en 0,25 s** ;
`/llm/v1/models` sans identifiants → **HTTP 401** (comportement attendu).

### Bascule vers Scaleway

```bash
cd <racine du dépôt>
cp config/profiles/config.default.production.example.json config/profiles/config.default.production.json   # renseigner bootstrap_urls
./scripts/00-clean-install.sh --uninstall
./scripts/02-build-oxt.sh --config config/profiles/config.default.production.json
/Applications/LibreOffice.app/Contents/MacOS/unopkg add --force --suppress-license \
  "$PWD/dist/iassistant-libreoffice-X.Y.Z.oxt"
```

### Précautions — chacune a déjà coûté une session de débogage

1. **Changer de tier = installer un OXT construit pour ce tier** : les identifiants de
   l'ancien environnement sont écartés automatiquement au démarrage (ré-enrôlement).
   Une paire relais émise par le DM local est refusée par Scaleway, et inversement.
   Exception : la première mise à niveau depuis l'ancienne disposition (`config.json` à la
   racine de `user/config/`) reprend la paire de ce fichier sous l'environnement du nouvel
   OXT ; si elle vient d'un autre DM, elle est refusée (401) jusqu'à un ré-enrôlement.
   **Règle de livraison** : changer dans un OXT l'ensemble des URL DM (`bootstrap_urls`,
   `bootstrap_url` — ajouter ou retirer une URL de repli compte) ou le `?profile=` de
   `config_path` revient à planifier une vague de ré-enrôlement : au démarrage suivant, les
   identifiants de l'ancien environnement sont effacés sur chaque poste mis à jour. L'ordre
   des URL, `enabled` et `bootstrap_insecure_urls` n'entrent pas en compte. Pour changer de
   DM **sans** nouvel OXT, l'ancien DM place le nouveau en tête des `bootstrapUrls` qu'il sert
   (`DM_BOOTSTRAP_URLS`, surcharge à chaud par `/admin/api/config`) : chaque poste suit cet
   ordre dès la récupération qui lui apporte la liste et se ré-enrôle auprès du nouveau DM
   (voir README, § Passation entre DM).
2. **Ne jamais poser `enrolled: true` à la main** dans
   `~/Library/Application Support/LibreOffice/4/user/config/mirai/settings.json`. Le drapeau franchit
   le gate mais aucune paire relais n'existe : 401 « Missing credentials » sur 100 % des
   appels, **et le drapeau empêche le ré-enrôlement qui corrigerait la situation**
   (`[ENROLL] Auto-check: already enrolled, skipping wizard`). Seule sortie : un vrai
   ré-enrôlement — `POST /enroll` est idempotent côté DM (il révoque puis ré-émet).
3. **Libérer le port 28443 avant tout test SSO** : `lsof -nP -iTCP:28443`. Port occupé, le
   plugin ne peut pas écouter : le navigateur ne s'ouvre pas et `mirai/mirai.log` contient
   `Failed to start local callback server`.
4. **Neutraliser la campagne de mise à jour pendant les tests d'authentification** : une
   directive d'update ouvre une boîte modale à chaque lancement et **interrompt le login SSO
   en cours**. Aligner la version du build sur la cible de campagne (`target == current`
   ⇒ directive sautée) ou désactiver la campagne côté DM.
5. **Un seul onglet SSO à la fois** : le serveur de callback ne connaît que le `state` du
   dernier flux ; fermer les anciens onglets avant de recommencer. Un ancien onglet reçoit
   une erreur 400 (`PKCE callback refused: state mismatch` dans le journal).

### Suivi d'une campagne

```bash
curl -s -H "X-Admin-Token: $DM_ADMIN_TOKEN" \
  https://<BOOTSTRAP_HOST>/api/campaigns/<ID>/progress | python3 -m json.tool
```

---

## Fonctions coupées par le Device Management

Le DM peut couper quatre fonctions. Sa réponse `/config` porte un bloc `features` : les flags déjà résolus pour le poste (gabarit, valeur forcée, surcharge de cohorte).

| Flag | Fonction coupée |
|---|---|
| `writer_assistant` | La palette dans Writer |
| `calc_assistant` | La palette dans Calc |
| `document_analysis` | L'analyse automatique du document par l'IA à l'ouverture de la palette |
| `calc_prompt_function` | La fonction Calc `=PROMPT()` |

Règles :

- Seule la valeur `false` coupe une fonction. Un flag absent, `true` ou une autre valeur la laisse active. Aucun réglage local ne la rallume.
- Le bloc servi remplace le précédent en entier. Une réponse sans bloc `features` (accès refusé) ou d'un autre schéma que le 2 garde les flags en place.
- Les flags retenus sont ceux de la dernière réponse `/config` reçue par le processus LibreOffice, sinon ceux gardés dans `dm_snapshot.json`, quel que soit leur âge : ils valent après un redémarrage et hors ligne. Une mise à jour de l'extension efface l'instantané mais y laisse ces flags ; un changement de Device Management (transport) les efface avec lui. Un poste qui n'a jamais reçu de réponse du DM a toutes les fonctions actives. `=PROMPT()` lit ceux de l'instantané.
- L'ouverture de la palette n'attend pas `/config` : elle suit les flags déjà reçus, et la coupure prend effet à l'ouverture qui suit l'arrivée de la réponse. Quand la configuration en mémoire n'est plus fraîche (au-delà de `config_ttl`), une requête et l'analyse du document attendent la réponse en cours, 15 s au plus, avant de partir vers l'IA : si elle coupe la fonction, rien ne part. Sinon elles suivent les flags déjà reçus, et une palette déjà ouverte refuse la requête suivante.

Ce que voit l'utilisateur :

| Cas | Comportement |
|---|---|
| Assistant coupé dans l'application courante | L'entrée de menu et le raccourci restent ; rien ne s'ouvre, et « Cette fonction est désactivée par votre administration. » s'affiche |
| Requête depuis une palette déjà ouverte | Refusée, même message dans la ligne d'état |
| `document_analysis` coupé, ou `writer_assistant` coupé dans une palette restée ouverte | Pas d'analyse du document Writer, pas de message ; les suggestions statiques restent |
| `calc_prompt_function` coupé | La cellule affiche `#PROMPT_ERROR: fonction désactivée par votre administration`, sans appel réseau |

Réglages, À propos, Documentation et Tester le modèle ne sont jamais coupés.

Un refus à l'ouverture ou d'une requête émet le span `FeatureDisabled`, avec les attributs `action` (`OpenAssistant` ou `AssistantRun`) et `feature` (nom du flag). Aucun contenu de document.

Côté DM : le catalogue ne connaît que les flags du gabarit importé. `dm-config.json` (embarqué dans le `.oxt`, `featureToggles` du profil `default`) doit donc être réimporté sur le DM pour que les quatre flags y figurent ; les surcharges par cohorte et les valeurs forcées se posent alors côté DM. `config.featureToggles`, dans la section `config`, n'est pas lu : seul le bloc `features` de premier niveau compte.

---

## Communications du Device Management

Sa réponse `/config` (schéma 2) peut porter un bloc `communications` : au plus dix entrées `{id, type, title, body, priority}`, triées par le DM. `type` vaut `announcement`, `alert`, `survey` ou `changelog` ; `body` est en Markdown.

Règles :

- À chaque « Ouvrir l'assistant » dans Writer ou Calc, les communications `announcement`, `alert` et `changelog` non lues sur ce poste s'affichent dans la fenêtre « Informations MIrAI », une par page, dans l'ordre servi. Elles passent avant la palette et avant le refus d'une fonction coupée : l'assistant coupé par le DM ne les masque pas. Le texte est affiché sans mise en forme Markdown : titres, gras, italique, code en ligne et puces `-` ou `*` perdent leur syntaxe ; citations, blocs de code, texte barré et liens restent tels qu'ils sont écrits. La palette s'ouvre à la fermeture de la fenêtre.
- Les boutons Précédent et Suivant parcourent les pages ; ils sont grisés à la première et à la dernière, donc tous deux quand il n'y a qu'une page. Fermer ou la croix ferme la fenêtre, qui ne se redimensionne pas.
- Une communication est acquittée à la fermeture de la fenêtre si sa page a été affichée, quelle que soit la manière de la fermer. Une page jamais atteinte revient à l'ouverture suivante.
- Un sondage (`survey`), un type inconnu ou une entrée sans `id` n'est ni affiché ni acquitté.
- Une communication lue n'est plus montrée sur ce poste, que son acquittement soit arrivé ou non et même si le DM la liste encore. Le poste retient les 200 derniers identifiants lus de chaque DM ; au-delà, il oublie les plus anciens, jamais ceux que le DM liste encore.
- Une réponse `/config` sans bloc `communications` (autre schéma) ne laisse rien à montrer.
- L'acquittement part en arrière-plan vers le DM dont la liste a été lue, avec la paire relais du poste. Si un autre DM est devenu le DM actif pendant que la fenêtre était ouverte, la communication reste notée lue et aucun acquittement ne part. Accepté (2xx) ou refusé pour de bon (4xx, sauf 401), il quitte la file d'attente. Sur un 401, un 5xx, un autre statut, une panne réseau, ou un poste sans paire relais pour ce DM, il reste en attente et repart après chaque `/config` réussi. Une passe s'arrête au premier 401 ou à la première absence de réponse.
- Chaque DM numérote ses communications : les identifiants lus sont rangés par DM, et un aller-retour entre deux DM ne remontre rien. Les acquittements en attente appartiennent à un seul DM : quand un autre répond à `/config`, ils sont abandonnés, rien n'est envoyé à cet autre DM, et ses propres communications s'affichent.
- Le fichier local `dm_acks_pending.json` ne porte que des identifiants (voir `donnees-locales.md`). Aucun span de télémétrie, aucun texte de communication dans le journal.

---

## Diagnostic — par où commencer

| Symptôme | Première chose à regarder |
|---|---|
| 401 sur tous les appels IA | `mirai/settings.json` (drapeau `enrolled`) et coffre de l'OS : y a-t-il **`relay_client_id` ET `relay_client_key`** ? Le jeton du service d'IA que donne le DM n'y figure pas : il ne vit qu'en mémoire. Si `enrolled: true` sans paire relais → état absorbant, ré-enrôlement obligatoire. |
| « Callback invalide (state inconnu) » | `lsof -nP -iTCP:28443`. Ce message **n'existe pas dans le code du plugin** : s'il s'affiche, il vient d'un autre processus. |
| Une boîte modale coupe le login SSO | Campagne de mise à jour active : aligner la version ou désactiver la campagne. |
| Le plugin semble ne rien faire | `mirai/mirai.log` : chercher le span de l'action (`SummarizeSelection`…) puis la réponse HTTP. Si les deux sont présents, l'action a bien tourné — c'est l'affichage qui est en cause. |
| Fonction absente, ou « désactivée par votre administration » | `mirai/mirai.log` : span `FeatureDisabled` (`action`, `feature`). Le flag vient du dernier `/config` reçu, sinon de `dm_snapshot.json` (clé `features`) : voir la section ci-dessus. |
| `unopkg` échoue en `NoConnectException` | Launch constraints macOS. Contrôle : `/Applications/LibreOffice.app/Contents/Resources/python --version` doit renvoyer **0**, pas 137 ; sinon re-signer ad hoc (`codesign --force -s -`). |
| Le conteneur DM redémarre en boucle | `docker logs <conteneur>` : presque toujours `DATABASE_ADMIN_URL`, non surchargeable autrement que par un override compose. |

Le journal applicatif du plugin est **`<profil LibreOffice>/user/config/mirai/mirai.log`** — c'est la source de vérité, le code y
trace abondamment.

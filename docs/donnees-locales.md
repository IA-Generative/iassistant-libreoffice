# Données locales de l'extension MIrAI

Document destiné à la DSI et au support : ce que l'extension écrit sur le poste, où, et comment tout effacer.

## Où

Tout vit dans un seul dossier du profil LibreOffice : `<profil LibreOffice>/user/config/mirai/`.

| Système | Dossier |
|---|---|
| Windows | `%APPDATA%\LibreOffice\4\user\config\mirai` |
| Linux | `~/.config/libreoffice/4/user/config/mirai` |
| macOS | `~/Library/Application Support/LibreOffice/4/user/config/mirai` |

| Fichier | Contenu |
|---|---|
| `settings.json` | Préférences, état local, identité de l'appareil (`extensionUUID`, `plugin_uuid`), drapeau `enrolled`, liste des DM annoncée par le Device Management (`dm_bootstrap_urls`), dernier DM ayant répondu (`last_bootstrap_url`) |
| `dm_snapshot.json` | Dernière réponse `/config` du Device Management, secrets vidés ; sous la clé `features`, les derniers flags de fonctions servis (voir CONFIGURATIONS.md) |
| `dm_acks_pending.json` | Identifiants des communications du Device Management : `seen`, lues sur ce poste, rangées par adresse de DM (les 200 dernières de chacun, et celles qu'il liste encore) ; `pending`, acquittements non encore acceptés par le DM que nomme `dm`. Aucun texte de communication |
| `install_state.json` | Version installée, dossier du paquet, empreinte du transport (environnement visé par l'OXT) |
| `assistant_conversation.json` | Historique de la conversation de l'assistant |
| `prompts_calc.txt`, `prompt.txt` | Consignes saisies dans les anciens dialogues d'édition et de Calc ; plus lus ni écrits, effacés à la désinstallation |
| `secure_bootstrap_state.json`, `telemetry_queue.json` | État et file d'attente de l'ancienne télémétrie « sécurisée » ; plus lus ni écrits, effacés à la désinstallation |
| `pending_update/` | Mise à jour téléchargée en attente d'installation |
| `mirai.log`, `mirai.log.1` | Journal (voir plus bas) |

Un ancien fichier `user/config/config.json` (à côté du dossier `mirai/`) subsiste : c'est une souche `{extensionUUID, plugin_uuid}` conservée pour que l'identité de l'appareil survive si l'extension est ramenée à une version plus ancienne (par exemple par une campagne de retour arrière du Device Management). Elle est aussi écrite sur une installation neuve.

## Secrets

Aucun secret n'est écrit dans ces fichiers. Les versions qui embarquaient l'ancienne télémétrie « sécurisée » ont pu laisser un jeton porteur de télémétrie dans `secure_bootstrap_state.json` et une clé d'appareil dans le trousseau (libellé `MIrAI device key`, service `mirai-libreoffice`), sur les seuls postes où le Python qu'utilise LibreOffice dispose du paquet `cryptography`, ce qui n'arrive que sous Linux : le Python embarqué sous Windows et macOS ne l'a pas.

- Les jetons de courte durée (`llmToken` du DM, `telemetryKey`, `access_token` Keycloak) ne vivent qu'en mémoire du processus.
- Les secrets de longue durée vont dans le coffre du système :
  - **Windows** : Gestionnaire d'identification, entrées génériques `MIrAI-LibreOffice/relay_client_id`, `MIrAI-LibreOffice/relay_client_key`, `MIrAI-LibreOffice/relay_key_expires_at`, `MIrAI-LibreOffice/relay_dm_base`, `MIrAI-LibreOffice/refresh_token`, `MIrAI-LibreOffice/proxy_password`, `MIrAI-LibreOffice/llm_api_tokens`. Persistance « entreprise » (suit le profil itinérant), avec repli sur « ordinateur local ».
  - **macOS** : trousseau, service `MIrAI-LibreOffice`, compte = nom de la clé (mêmes sept noms).
  - **Linux** : mémoire seulement. L'assistant d'enrôlement se rejoue à chaque session LibreOffice.
  - `llm_api_tokens` n'est écrit dans le coffre que par une version sans Device Management ou développeur ; toute autre version l'efface au démarrage (voir « Mise à jour »).
- Ce que le coffre apporte : les secrets sont chiffrés au repos par le système et restent hors du profil LibreOffice (une copie du profil n'en emporte aucun). Il ne les cache pas aux autres programmes de la même session : tout processus de l'utilisateur peut lire un identifiant générique du Gestionnaire d'identification ; sous macOS, un élément créé par l'outil `security` reste lisible sans confirmation par tout programme de l'utilisateur qui passe par ce même outil.
- Si le coffre refuse une écriture, le secret est gardé en mémoire pour la session.
- La paire relais et le `refresh_token` sont liés à l'environnement visé : l'ensemble des adresses DM de l'OXT (`bootstrap_urls` et `bootstrap_url`, sans égard à l'ordre, à la casse de l'hôte ni à la barre finale) et son `config_path` (donc le `?profile=`). `enabled` et `bootstrap_insecure_urls` n'en font pas partie ; ajouter ou retirer une adresse de repli change d'environnement. La paire est en outre liée au DM qui l'a émise (`relay_dm_base`) : elle n'est présentée qu'à lui, et une passation vers un autre DM l'efface avant le ré-enrôlement.

## Mise à jour

Tout est conservé ; seuls les caches dérivés sont recalculés. Une version gérée par le Device Management, hors version développeur, efface toutefois à chaque démarrage de LibreOffice l'adresse, la clé et le modèle du service d'IA enregistrés sur le poste (`llm_base_urls`, `llm_api_tokens`, `llm_default_models`) ; le journal nomme les clés effacées, sans valeur. Un OXT construit pour un autre environnement (autres adresses DM ou autre profil) fait écarter puis effacer, au démarrage suivant, les identifiants de l'ancien environnement : nouvel enrôlement. Exception : la première mise à niveau depuis l'ancienne disposition (`user/config/config.json`) reprend la paire relais de ce fichier sous l'environnement du nouvel OXT ; si elle avait été émise par un autre DM, celui-ci la refuse et il faut se ré-enrôler.

## Désinstallation

- **Depuis le Gestionnaire des extensions** : tout est effacé : dossier `mirai/`, souche `config.json`, entrées du coffre, mémoire, identifiant d'appareil compris. L'effacement a lieu une dizaine de secondes après la désinstallation (deux constats espacés de 3 s ; un LibreOffice laissé au repos ne les fait qu'au clic ou à la frappe suivante), ou pendant la fermeture de LibreOffice si celle-ci vient avant, y compris le redémarrage proposé par LibreOffice. Toutes les écritures sont ensuite gelées jusqu'à la fin de la session. Désactiver ou mettre à jour l'extension n'efface rien ; la réinstaller n'efface rien non plus si la réinstallation se termine avant le second constat, environ 6 s après la désinstallation, sans fermer LibreOffice entre les deux. Au-delà, les données sont déjà effacées et il faudra s'enrôler de nouveau.
- **Hors LibreOffice** (`unopkg remove`, outil de déploiement) : rien ne peut s'exécuter côté extension, la désinstallation n'est pas détectée. Un arrêt brutal de LibreOffice (plantage, processus tué) dans les secondes qui suivent une désinstallation depuis le Gestionnaire des extensions peut aussi empêcher l'effacement. Dans ces cas, lancer le nettoyage ci-dessous.

## Nettoyage DSI (Windows, PowerShell, session de l'utilisateur)

```powershell
Remove-Item -Recurse -Force "$env:APPDATA\LibreOffice\4\user\config\mirai" -ErrorAction SilentlyContinue
Remove-Item -Force "$env:APPDATA\LibreOffice\4\user\config\config.json" -ErrorAction SilentlyContinue
foreach ($n in "relay_client_id","relay_client_key","relay_key_expires_at","relay_dm_base","refresh_token","proxy_password","llm_api_tokens") {
    cmdkey /delete:"MIrAI-LibreOffice/$n" 2>$null | Out-Null
}
```

À confirmer sur un poste : que `cmdkey /delete:<cible>` supprime bien des identifiants de type générique. Contrôle : `cmdkey /list | findstr MIrAI-LibreOffice` ne doit plus rien renvoyer. Sinon, utiliser la forme `LegacyGeneric` :

```powershell
foreach ($n in "relay_client_id","relay_client_key","relay_key_expires_at","relay_dm_base","refresh_token","proxy_password","llm_api_tokens") {
    cmdkey /delete:"LegacyGeneric:target=MIrAI-LibreOffice/$n" 2>$null | Out-Null
}
```

Les anciennes versions écrivaient aussi dans `user/config/` (`config_cache.json`, `assistant_conversation.json`, `prompts_calc.txt`, `prompt.txt`, `telemetry_queue.json`, `secure_bootstrap_state.json`, `pending_update/`) et dans `log.txt` à la racine du dossier personnel ; ces fichiers peuvent être supprimés sur les postes concernés.

## Journal

`mirai/mirai.log`, avec `mirai.log.1` pour la rotation : 1 Mo maximum chacun. Le journal ne contient ni jeton, ni code d'autorisation ou `state` du SSO, ni email, ni réponse `/config` brute du DM, ni corps de requête envoyé au modèle, ni texte du document : les lignes du journal d'actions de l'assistant n'y laissent que leur taille, l'extrait lui-même n'apparaît que dans l'onglet « Actions ».

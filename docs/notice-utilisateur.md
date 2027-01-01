# MIrAI — Notice utilisateur

Extension LibreOffice intégrant un assistant IA directement dans **Writer** et **Calc**.

---

## Sommaire rapide par profil

| 🟢 Novice | 🔵 Expert |
|-----------|-----------|
| [Ce que MIrAI peut faire](#1-ce-que-mirai-peut-faire-pour-vous) | [Ce que MIrAI peut faire](#1-ce-que-mirai-peut-faire-pour-vous) |
| [Installer l'extension (GUI)](#22-installer-lextension) | [Installation CLI et profils](#22-installer-lextension) |
| [Premier lancement](#23-premier-lancement) | [Premier lancement](#23-premier-lancement) |
| [Fonctionnalités Writer](#3-fonctionnalités-writer) | [Fonctionnalités Writer](#3-fonctionnalités-writer) |
| [Fonctionnalités Calc](#4-fonctionnalités-calc) | [Fonctionnalités Calc](#4-fonctionnalités-calc) |
| [Paramètres (menu)](#51--via-le-menu-mirai--paramètres) | [Configuration avancée](#52--fichiers-de-configuration-et-profils) |
| [Bonnes pratiques](#6-bonnes-pratiques) | [Proxy et SSL](#53--proxy-et-certificats-ssl) |
| [Résolution de problèmes](#7-résolution-de-problèmes) | [Personnaliser les prompts](#54--personnaliser-les-prompts-système) |
| [Raccourcis clavier](#8-raccourcis-clavier-aide-mémoire) | [Résolution de problèmes](#7-résolution-de-problèmes) |
| | [Raccourcis clavier](#8-raccourcis-clavier-aide-mémoire) |

---

## 1. Ce que MIrAI peut faire pour vous

MIrAI est un assistant d'écriture intégré à LibreOffice. Il vous aide à rédiger, reformuler, résumer et corriger vos documents sans quitter votre traitement de texte. Vous sélectionnez du texte, vous choisissez une action dans le menu MIrAI (ou via un raccourci clavier), et l'IA vous propose un résultat en quelques secondes.

Dans **Writer**, vous pouvez par exemple : reformuler un paragraphe en langage simple, résumer un long rapport, ajuster la longueur d'un passage, corriger ses fautes ou le traduire. Dans **Calc**, vous pouvez transformer une colonne entière (traduire, classifier…), générer des formules en langage naturel ou analyser des tendances dans vos données.

Toutes les modifications sont annulables d'un simple Ctrl+Z.

> 🔵 **Expert** — MIrAI est une extension OXT qui communique avec un backend compatible OpenAI (OpenWebUI, Ollama, Scaleway…). La configuration (URLs, tokens, modèle) est gérée par un mécanisme de **Device Management** : au premier lancement, l'extension contacte un serveur bootstrap qui lui fournit sa configuration complète. Le traitement est en streaming (SSE) avec gestion des tokens, retry automatique et filtrage des balises de raisonnement (`<think>`). Aucune donnée ne transite par des serveurs tiers non configurés.

---

## 2. Installation

### 2.1 Prérequis

- **LibreOffice** 7.x ou supérieur
- **Accès réseau** au serveur backend IA (configuré par votre administrateur ou en local)
- Python 3.9+ (déjà inclus avec LibreOffice, aucune action nécessaire)

### 2.2 Installer l'extension

> 🟢 **Novice** — Installation pas-à-pas via l'interface graphique :
>
> 1. Téléchargez le fichier `iassistant-libreoffice-X.Y.Z.oxt`, où `X.Y.Z` est le numéro de version (fourni par votre administrateur ou depuis le dépôt)
> 2. Ouvrez LibreOffice (Writer ou Calc)
> 3. Allez dans **Outils → Gestionnaire d'extensions**
> 4. Cliquez sur **Ajouter…**
> 5. Sélectionnez le fichier `iassistant-libreoffice-X.Y.Z.oxt`
> 6. Acceptez la licence et redémarrez LibreOffice
> 7. Le menu **🤖 MIrAI 🤖** apparaît dans la barre de menus

> 🔵 **Expert** — Installation en ligne de commande :
>
> ```bash
> # Build + install + redémarrage en une commande
> ./scripts/dev-launch.sh
>
> # Ou étape par étape :
> ./scripts/02-build-oxt.sh              # génère dist/iassistant-libreoffice-X.Y.Z.oxt
> ./scripts/02-build-oxt.sh --install    # build + install via unopkg
>
> # Avec un profil de configuration spécifique :
> ./scripts/02-build-oxt.sh --config config/profiles/docker.json
>
> # Reset complet (désinstall + purge cache + réinstall) :
> ./scripts/00-clean-install.sh --uninstall
> ./scripts/dev-launch.sh
> ```

### 2.3 Premier lancement

Au premier lancement après l'installation, MIrAI effectue automatiquement :

1. **Enrôlement** — Un assistant de configuration s'affiche si le Device Management est activé. Il vérifie la connexion au serveur et récupère la configuration (URL du backend, modèle, token API).
2. **Vérification de la connexion** — MIrAI teste l'accès au backend IA. Un indicateur de statut confirme que tout est opérationnel.
3. **Prêt à l'emploi** — Le menu **🤖 MIrAI 🤖** est disponible. Vous pouvez commencer à utiliser les fonctionnalités.

Si l'assistant d'enrôlement ne s'affiche pas, la configuration a été fournie automatiquement par votre administrateur.

---

## 3. Fonctionnalités Writer

Toutes les fonctionnalités Writer sont accessibles depuis le menu **🤖 MIrAI 🤖** ou par raccourci clavier. Elles agissent sur le **texte sélectionné** dans votre document.

### 3.1 🖊️ Modifier la sélection 

Ouvre une boîte de dialogue pour donner une instruction libre à l'IA sur le texte sélectionné.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez le texte à modifier
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Modifier la sélection**
> 3. Une fenêtre s'ouvre avec un champ de saisie
> 4. Tapez votre instruction (ex. : "Traduis en anglais", "Rends plus formel", "Corrige les fautes")
> 5. Cliquez sur **Envoyer**
> 6. Le résultat apparaît après votre sélection, entre des marqueurs
>
> *Exemple : sélectionnez un email informel, tapez "Reformule en style professionnel" et validez.*

#### Boîte de dialogue d'édition

La fenêtre de modification contient :
- Un **champ de saisie** pour votre instruction
- Un bouton **Envoyer** pour lancer le traitement

#### Suggestions contextuelles IA

Sous le champ de saisie, une liste de **suggestions** s'affiche automatiquement. Ces suggestions sont générées par l'IA en fonction du texte sélectionné (ou du contenu du document si rien n'est sélectionné).

- Pendant le chargement, le label affiche "Mirai prépare des suggestions . . ."
- Cliquez sur une suggestion pour la copier dans le champ de saisie
- Le bouton **Nouvelles suggestions** régénère la liste

Si la génération IA échoue, des suggestions génériques sont proposées (correction, reformulation, simplification…).

> 🔵 **Expert** — Les suggestions sont générées via un appel LLM séparé (max 600 tokens). Le prompt impose une liste numérotée de 8 instructions en français. Les blocs `<think>` et les lignes non numérotées sont filtrés pour éviter que le raisonnement du modèle n'apparaisse dans les suggestions.

### 3.2 📏 Ajuster la longueur 

Ouvre un mini-dialogue flottant avec deux boutons **−** et **+** pour réduire ou développer le texte sélectionné.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez le paragraphe à ajuster
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Ajuster la longueur**
> 3. Un petit dialogue apparaît avec deux boutons : **−** (raccourcir) et **+** (allonger)
> 4. Cliquez sur le bouton souhaité
> 5. Le texte sélectionné est **remplacé** par la version ajustée
> 6. Le label de statut indique le résultat : "OK (42 mots, -18). Ctrl+Z pour annuler."
> 7. Si le résultat ne vous convient pas, faites **Ctrl+Z** pour revenir en arrière
>
> *Exemple : votre résumé fait 200 mots mais il en faut 130 ? Sélectionnez-le, Ctrl+Alt+Espace, cliquez −, et l'IA le raccourcit.*

#### Mini-dialogue − / +

Le dialogue reste ouvert et affiche :
- Un **label de statut** indiquant l'état (en attente, en cours, terminé avec le décompte de mots)
- Une **zone de prévisualisation** qui montre le flux de réponse de l'IA en temps réel (avec auto-scroll)
- Les deux boutons **−** et **+** toujours accessibles

#### Fonctionnement itératif

Vous pouvez cliquer plusieurs fois de suite pour affiner progressivement :
- **−** réduit d'environ 35% à chaque passe
- **+** développe d'environ 40% à chaque passe

Après chaque clic, re-sélectionnez le nouveau texte et cliquez à nouveau. Chaque opération est annulable individuellement par Ctrl+Z.

> 🔵 **Expert** — Le prompt inclut le nombre de mots de l'original et un objectif précis (ex. : "57 mots maximum" pour une réduction). Le résultat est appliqué via `rng.setString()` (remplacement en place, pas d'insertion après). Les blocs `<think>` sont filtrés avec trois passes regex (blocs complets, `</think>` en début, `<think>` non fermé en fin). La zone de prévisualisation affiche le flux brut y compris le raisonnement pour transparence, mais seul le texte nettoyé est écrit dans le document.

### 3.3 📝 Résumer la sélection 

Génère un résumé concis du texte sélectionné.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez un long passage (rapport, article, notes…)
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Résumer la sélection**
> 3. Le résumé apparaît après votre sélection, entre `---début-du-résumé---` et `---fin-du-résumé---`
> 4. Votre texte original est conservé intact
>
> *Exemple : sélectionnez un compte-rendu de réunion de 3 pages, Ctrl+Alt+Espace, et obtenez les points clés en quelques lignes.*

> 🔵 **Expert** — Le prompt impose un résumé "ultra-concis" dans la même langue que l'original. Le budget de tokens est configurable via `summarize_selection_max_tokens`. Des stop phrases (`[END]`, `---END---`) sont détectées en streaming pour couper le flux si le modèle tente d'ajouter du contenu superflu.

### 3.4 💬 Reformuler la sélection 

Réécrit le texte sélectionné en langage clair et accessible, en conservant le sens.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez un passage complexe ou technique
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Reformuler la sélection**
> 3. La version simplifiée apparaît après votre sélection, entre `---reformulation-du-texte---` et `---fin-de-reformulation---`
> 4. Votre texte original est conservé intact
>
> *Exemple : sélectionnez un article juridique, Ctrl+Alt+Espace, et obtenez une version compréhensible par tous.*

> 🔵 **Expert** — Le prompt système demande des phrases courtes, des mots courants, la voix active. La détection de questions conversationnelles est active (patterns : "voulez-vous", "souhaitez-vous", "would you like"…). Si le modèle pose une question, un message d'avertissement remplace le résultat. Le budget de tokens est configurable via `simplify_selection_max_tokens`.

### 3.5 ✏️ Corriger

Corrige l'orthographe, la grammaire, la conjugaison et la ponctuation, sans reformuler.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez le passage à corriger, ou ne sélectionnez rien pour corriger tout le document
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Corriger**
> 3. Les fautes sont corrigées à leur place ; les autres mots gardent leur mise en forme (gras, italique, liens)
> 4. Si le texte ne contient aucune faute, l'assistant le dit et ne modifie rien
>
> Cochez **Ajouter à la suite** pour obtenir le texte corrigé après le vôtre, entre `---début-du-texte-corrigé---` et `---fin-du-texte-corrigé---`, sans toucher à l'original.

> 🔵 **Expert** — Le texte corrigé est comparé mot à mot à l'original, et seuls les caractères qui changent sont réécrits. Le modèle rend une ligne par ligne envoyée ; s'il en rend un autre nombre, rien n'est écrit. Une note, un commentaire, un champ ou une image ancrée comme caractère ne sont jamais effacés : un passage qu'une correction abîmerait n'est pas modifié, l'assistant le dit et le résultat reste affiché dans la palette. Le modèle voit le numéro d'une note collé au mot qui la porte : s'il le retire en corrigeant ce mot, le mot est corrigé et la note reste. Sans sélection, chaque paragraphe non vide, titres compris, part sur sa propre ligne, et un paragraphe dans ce cas reste tel quel ; le bilan en donne le nombre.

### 3.6 🌐 Traduire

Traduit le passage sélectionné, ou tout le document.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez le passage à traduire, ou ne sélectionnez rien pour traduire tout le document
> 2. Ouvrez l'assistant puis cliquez sur **Traduire** : le texte est traduit dans la langue de LibreOffice
> 3. Pour une autre langue, tapez-la d'abord dans le champ de saisie (« anglais », « allemand »…), puis cliquez sur **Traduire**
> 4. Si le texte est déjà dans la langue demandée, l'assistant le dit et ne modifie rien : tapez la langue voulue et cliquez à nouveau
>
> La traduction remplace le texte d'origine ; cochez **Ajouter à la suite** pour l'obtenir après lui, entre `---début-de-la-traduction---` et `---fin-de-la-traduction---`.

> 🔵 **Expert** — Sans langue tapée, la langue cible est celle de l'interface de l'extension : celle de LibreOffice quand l'extension la propose (français, anglais, espagnol, portugais, chinois), l'anglais sinon. Sans sélection, titres et paragraphes sont traduits chacun à sa place et gardent leur style ; un paragraphe déjà dans la langue cible reste tel quel. La traduction s'écrit ligne à ligne : chaque paragraphe sélectionné garde sa place et son style, une ligne inchangée garde sa mise en forme, et une ligne traduite prend celle de son premier caractère, si bien que le gras ou l'italique d'un mot isolé est perdu. Comme pour Corriger, un passage dont la traduction effacerait une note, un commentaire, un champ ou une image n'est pas modifié.

---

## 4. Fonctionnalités Calc

Les fonctionnalités Calc sont accessibles depuis le menu **🤖 MIrAI 🤖** dans LibreOffice Calc.

### 4.1 🔄 Transformer → colonne résultat (Ctrl+Alt+Espace)

Applique une instruction IA sur une plage de cellules et écrit les résultats dans une colonne adjacente.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez une colonne de données (ex. : une liste de noms de produits)
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Transformer → colonne résultat**
> 3. Tapez votre instruction (ex. : "Traduire en anglais", "Classifier par catégorie")
> 4. Les résultats apparaissent dans la **colonne libre suivante**, avec l'en-tête "Résultat IA"
> 5. Vos données originales ne sont pas modifiées
>
> *Exemple : vous avez 50 descriptions de produits en français ? Sélectionnez la colonne, Ctrl+Alt+Espace, tapez "Traduire en anglais", et la traduction apparaît à côté.*

> 🔵 **Expert** — L'extension détecte automatiquement la première colonne libre à droite de la sélection. L'en-tête de la colonne de résultat reprend le style de la ligne d'en-tête existante. Le traitement est séquentiel (cellule par cellule) avec le contexte de chaque ligne. Transformer traite au plus 500 lignes et 50 000 cellules à la fois : au-delà, rien n'est lu ni écrit, et l'assistant demande une sélection plus petite. Sur une feuille protégée, l'assistant n'écrit que dans les cellules déverrouillées, comme Calc le permet à l'utilisateur : si une cellule qu'il devrait écrire dans la colonne de résultat est verrouillée, il le dit et n'écrit rien. Limites connues, pour toutes les écritures de l'assistant dans Calc : une protection posée ou levée seulement par un format conditionnel (un style de cellule, appliqué sous condition) n'est pas reconnue, l'assistant peut donc écrire dans une cellule verrouillée ainsi ; et dans un classeur Excel, l'assistant refuse les cellules verrouillées d'une plage que la feuille protégée déclare modifiable (« Autoriser la modification des plages »), alors que Calc y accepte la saisie.

### 4.2 🧮 Générer une formule (Ctrl+Alt+Espace)

Crée une formule LibreOffice Calc à partir d'une description en langage naturel.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez la cellule où vous voulez la formule
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Générer une formule**
> 3. Décrivez ce que vous voulez (ex. : "Somme des ventes si région = Nord")
> 4. La formule est insérée directement dans la cellule
>
> *Exemple : placez-vous en D2, Ctrl+Alt+Espace, tapez "Moyenne de la colonne B si la colonne A contient 'Paris'", et l'IA génère la formule AVERAGEIF correspondante.*

> 🔵 **Expert** — Le prompt injecte automatiquement le contexte de la feuille (en-têtes de colonnes, plage de données, valeurs de la ligne courante). Si une plage multi-lignes est sélectionnée, la formule est répliquée sur toutes les lignes avec ajustement des références. En cas d'erreur (`#VALEUR!`, `#REF!`…), la formule est renvoyée au modèle pour correction (conversation multi-tour). Sur une feuille protégée, la formule n'est écrite que dans une cellule déverrouillée ; sinon l'assistant le dit.

### 4.3 📊 Analyser la plage (Ctrl+Alt+Espace)

Analyse une plage de cellules et produit un résumé des tendances, anomalies et points notables.

> 🟢 **Novice** — Mode d'emploi :
>
> 1. Sélectionnez une plage de données (ex. : un tableau de chiffres de ventes)
> 2. Ouvrez l'assistant (**Ctrl+Alt+Espace**, macOS **Ctrl+Opt+Espace**) puis cliquez sur **Analyser la plage**
> 3. Le résumé apparaît dans une cellule fusionnée sous votre sélection
>
> *Exemple : sélectionnez un tableau trimestriel, Ctrl+Alt+Espace, et obtenez "Hausse de 12% au T3, baisse notable en juillet, valeur aberrante en cellule C7".*

> 🔵 **Expert** — Le résultat est inséré deux lignes sous la sélection. La cellule de résultat est fusionnée sur la largeur de la sélection pour une meilleure lisibilité. Un tableau plus long que `document_chunk_max_chars` (20 000 caractères par défaut) n'est envoyé qu'en partie, ses premières lignes : le modèle le sait, la cellule de résultat le dit en première ligne, et l'assistant annonce combien de lignes ont été analysées. Sur une feuille protégée, l'assistant n'écrit que dans les cellules déverrouillées, comme Calc le permet à l'utilisateur : si les cellules où l'analyse s'écrirait sont verrouillées, il le dit et n'analyse pas.

---

## 5. Paramètres et configuration

### 5.1 🟢 Via le menu MIrAI → Paramètres

Accessible depuis le menu **🤖 MIrAI 🤖 → ⚙️ Paramètres**.

Dans une version gérée par votre administration, la fenêtre **MIrAI — Paramètres** ne demande rien à saisir et n'enregistre rien. Elle montre :

- **État de la connexion** : un badge, une phrase, et un bouton quand vous pouvez agir. La fenêtre s'ouvre sur « Vérification… » le temps de vérifier.
- **Modèle** : le modèle de langage que l'assistant utilise, et sa description quand le service IA en donne une. « Non disponible » quand aucun modèle n'est connu. Vous ne le changez pas depuis cette fenêtre.
- En bas, **Recharger la configuration** et **Fermer**.

| Ce que vous voyez | Ce que cela veut dire | Que faire |
|---|---|---|
| **CONNECTÉ**, suivi de votre adresse e-mail quand elle est connue | L'assistant fonctionne. | Rien. |
| **POSTE NON CONNECTÉ** : Connectez-vous pour utiliser l'assistant. | Ce poste n'est pas encore connecté à MIrAI. | Cliquez sur **Se connecter**. |
| **CONNEXION EXPIRÉE** : Reconnectez-vous pour utiliser l'assistant. | Votre connexion n'est plus valable. | Cliquez sur **Se reconnecter**. |
| **CONNEXION EN COURS…** : Terminez-la dans votre navigateur. | Une connexion est en cours. | Terminez-la dans le navigateur, ou cliquez sur **Annuler**. |
| **SERVICE DE CONNEXION INJOIGNABLE** : Réessayez plus tard. | Le service qui gère la connexion ne répond pas. | Réessayez plus tard. |
| **SERVICE IA INJOIGNABLE** : Réessayez plus tard. | Le service IA ne répond pas. | Réessayez plus tard. |
| **ACCÈS REFUSÉ PAR LE SERVICE IA** : Contactez votre support. | Le service IA refuse l'accès, même après une tentative de renouvellement. | Contactez votre support. |
| **AUCUN SERVICE IA** : Aucun service IA n'est configuré pour ce poste. | L'assistant ne sait pas à quel service IA s'adresser. | Contactez votre support. |

**Se connecter** et **Se reconnecter** ouvrent directement votre navigateur sur la page de connexion MIrAI, sans boîte de confirmation. Une fois connecté, la fenêtre se met à jour toute seule. **Annuler**, ou la fermeture de la fenêtre, abandonne la connexion et laisse la situation d'avant en place. Si la connexion échoue, une ligne en rouge au-dessus des boutons le dit.

**Recharger la configuration** redemande la configuration à votre administration et met la fenêtre à jour. Le bouton est grisé pendant une connexion. Si le rechargement échoue, la ligne en rouge le dit : « Impossible de recharger la configuration. Réessayez plus tard. »

Dans une version développeur, ou dans une version sans Device Management, la fenêtre garde ses champs :

- **URL du backend** — L'adresse du serveur IA
- **Modèle par défaut** — Le modèle de langage à utiliser
- **Token API** — Votre clé d'authentification

Vous enregistrez avec **Enregistrer**, ou annulez avec **Annuler**. L'état de la connexion y est une ligne, par exemple « ● Connecté (adresse e-mail) » ou « Poste non connecté », avec les mêmes situations que dans le tableau ci-dessus. Cet état est vérifié à l'ouverture de la fenêtre, et à nouveau quand vous vous connectez avec **🔐 Login SSO**, rafraîchissez le token ou rechargez la configuration.

Pour vous connecter dans ces versions, cliquez sur **🔐 Login SSO**. Votre navigateur ouvre la page de connexion MIrAI ; une fois connecté, revenez à LibreOffice. Si ce poste a déjà été connecté, LibreOffice demande d'abord une confirmation : si vous annulez, votre connexion actuelle reste en place.

### 5.2 🔵 Fichiers de configuration et profils

| Fichier | Rôle |
|---------|------|
| `config/config.default.json` | Valeurs par défaut packagées dans l'OXT |
| `config/config.default.example.json` | Exemple committable (sans secrets) |
| `config/profiles/` | Profils prédéfinis (`docker`, `kubernetes`, `dgx`, `local-llm`) |

Au premier lancement, les réglages sont initialisés depuis `config.default.json` puis enrichis par le bootstrap Device Management. Les fichiers de l'utilisateur se trouvent dans le dossier `mirai/` :

```
~/Library/Application Support/LibreOffice/4/user/config/mirai/    # macOS
~/.config/libreoffice/4/user/config/mirai/                        # Linux
%APPDATA%\LibreOffice\4\user\config\mirai\                      # Windows
```

#### Vos données

L'extension ne garde sur votre poste que ses réglages, votre conversation et son journal, dans ce dossier. Aucun mot de passe ni jeton n'y est écrit : ils sont confiés au coffre de votre système (Gestionnaire d'identification sous Windows, trousseau sous macOS). Sous Linux, ils ne sont gardés qu'en mémoire : l'assistant de connexion s'affiche à chaque session LibreOffice. Si vous désinstallez l'extension depuis le Gestionnaire des extensions de LibreOffice, tout est effacé ; redémarrez ensuite LibreOffice. Détails pour votre support : [donnees-locales.md](donnees-locales.md).

Pour construire un OXT avec un profil spécifique :

```bash
./scripts/02-build-oxt.sh --config config/profiles/docker.json
```

### 5.3 🔵 Proxy et certificats SSL

Le proxy se règle dans `mirai/settings.json`, LibreOffice fermé ; le Device Management ne le pilote pas. Pour tout un parc, l'administrateur peut placer ces clés, sauf le mot de passe, dans le profil de build de l'OXT (voir 5.2) ; une valeur de `settings.json` l'emporte.

```json
{
  "proxy_enabled": true,
  "proxy_url": "proxy.example.local:8080",
  "proxy_username": "jdupont",
  "proxy_password": "votre-mot-de-passe"
}
```

- **Mot de passe** : il n'est pris en compte qu'au démarrage suivant de LibreOffice, où il quitte le fichier pour le coffre du système (Windows, macOS). Sous Linux, il n'est gardé qu'en mémoire : réécrivez-le dans le fichier avant chaque session (voir [Vos données](#vos-données)).
- **Retirer un mot de passe rangé** : un `proxy_password` vide ne l'efface pas du coffre. Supprimez l'entrée `proxy_password` du service `MIrAI-LibreOffice` (noms exacts et commandes : [donnees-locales.md](donnees-locales.md)).
- **JSON valide** : un fichier invalide est ignoré, puis remplacé à la prochaine écriture de l'extension ; les réglages qu'il portait sont perdus.
- **`proxy_allow_insecure_ssl`** : à `true`, il coupe la vérification des certificats pour toutes les connexions de l'extension, pas seulement celles qui passent par le proxy. Réservé au diagnostic.

Un bundle de certificats CA peut être spécifié via `ca_bundle_path`. Par défaut, le bundle Scaleway est inclus dans l'extension.

### 5.4 🔵 Personnaliser les prompts système

Chaque fonctionnalité dispose d'un prompt système configurable via `config.json` :

| Clé de configuration | Fonctionnalité |
|---------------------|----------------|
| `summarize_selection_system_prompt` | Résumer la sélection |
| `simplify_selection_system_prompt` | Reformuler la sélection |
| `systemPrompt` | Prompt système global (ajouté à toutes les requêtes) |

Les budgets de tokens sont également configurables :

| Clé | Défaut |
|-----|--------|
| `summarize_selection_max_tokens` | 15 000 |
| `simplify_selection_max_tokens` | 15 000 |

Sans sélection, la demande libre et les actions rapides de Writer portent sur tout le document. `document_chunk_max_chars` (20 000 caractères par défaut) borne chaque envoi au modèle : en deçà, la demande libre et Résumer partent d'un seul appel ; au-delà, le document est envoyé section par section, et le résumé se fait par étapes. Simplifier, Raccourcir et Allonger vont toujours section par section ; Corriger et Traduire envoient chaque paragraphe sur sa propre ligne, titres compris. Le texte des tableaux n'est ni envoyé au modèle ni réécrit : le bilan dit combien de tableaux l'action a laissés de côté, et sur un document fait de tableaux seuls, les actions rapides le disent sans appeler le modèle ; Simplifier, Raccourcir et Allonger le disent aussi d'un document fait de titres et de tableaux. Les tableaux restent en place : le texte de part et d'autre d'un tableau est réécrit séparément, et en mode remplacement, la demande libre, sur un document dont un tableau coupe le texte, est appliquée morceau par morceau, ce que la palette signale.

---

## 6. Bonnes pratiques

> 🟢 **Novice** — Conseils essentiels :
>
> - **Sélectionnez avant d'agir** — Toutes les fonctionnalités agissent sur le texte sélectionné. Pas de sélection = pas de résultat (ou traitement du document entier pour certaines fonctions).
> - **Ctrl+Z est votre filet de sécurité** — Chaque action IA est annulable. N'hésitez pas à essayer puis annuler.
> - **Relisez toujours le résultat** — L'IA est un assistant, pas un rédacteur infaillible. Le résultat peut nécessiter des ajustements.
> - **Plus le texte sélectionné est long, plus le contexte est riche** — Pour de meilleurs résultats, sélectionnez un passage suffisamment long (au moins une phrase complète).
> - **Les marqueurs `---début---` / `---fin---`** — Ils délimitent le texte généré. Supprimez-les une fois le résultat validé.

> 🔵 **Expert** — Conseils avancés :
>
> - **Choix du modèle** — Les modèles plus grands (70B+) produisent des résultats de meilleure qualité mais sont plus lents. Les modèles de raisonnement (deepseek-r1) ajoutent une latence due à la phase de réflexion, mais leurs balises `<think>` sont filtrées automatiquement.
> - **Température** — Configurable via le backend. Une température basse (0.3-0.5) convient pour la correction et la reformulation, une température plus haute (0.7-1.0) pour la génération créative.
> - **Limites de tokens** — Si le résultat est tronqué, augmentez le budget de tokens dans la configuration. Attention : certains modèles ont des limites de contexte strictes.

---

## 7. Résolution de problèmes

**"Rien ne se passe quand je clique"**
- Vérifiez que du texte est sélectionné
- Vérifiez l'état de la connexion via MIrAI → Paramètres (voir [5.1](#51--via-le-menu-mirai--paramètres))
- Redémarrez LibreOffice

**"Le texte généré est en anglais"**
- Le modèle peut basculer en anglais si le texte source est en anglais. Les prompts système imposent le français, mais certains modèles sont moins obéissants. Essayez de reformuler votre instruction en précisant "en français".

**"Le modèle pose une question au lieu de répondre"**
- Cela arrive avec certains modèles conversationnels. L'extension détecte ce cas et propose de réessayer. Si le problème persiste, sélectionnez davantage de contexte.

**"Erreur de connexion"**
- Vérifiez votre accès réseau
- Vérifiez l'état de la connexion dans MIrAI → Paramètres (voir [5.1](#51--via-le-menu-mirai--paramètres)). Dans une version développeur, ou sans Device Management, vérifiez aussi l'URL du backend dans cette fenêtre.
- Si vous êtes derrière un proxy, réglez-le dans `mirai/settings.json` (voir [Proxy et certificats SSL](#53--proxy-et-certificats-ssl))

**"Votre poste n'est pas authentifié auprès du service IA"**
- La fenêtre de l'assistant affiche ce message quand le service IA refuse votre jeton, après une tentative de renouvellement. Ouvrez MIrAI → Paramètres pour vous reconnecter (voir [5.1](#51--via-le-menu-mirai--paramètres)).

> 🔵 **Expert** — Diagnostic avancé :
>
> - **Logs** — Toutes les requêtes et erreurs sont tracées dans `mirai/mirai.log`, dans le dossier de configuration de LibreOffice (voir [donnees-locales.md](donnees-locales.md)). Consultez ce fichier pour diagnostiquer les problèmes de connexion, les erreurs HTTP, ou les réponses inattendues du modèle.
> - **Deepseek-r1 think blocks** — Si du texte de raisonnement apparaît dans le document (phrases commençant par "Okay, I'm looking at…"), c'est que le modèle produit sa réflexion sans balises `<think>`. L'extension filtre ces balises mais le texte de raisonnement non balisé peut passer. Utilisez un modèle qui respecte la convention `<think>` ou un modèle non-raisonnement.
> - **Limitations connues** — Certains modèles modifient les sauts de ligne ou la ponctuation. Les modèles très verbeux peuvent épuiser le budget de tokens en préambule. Performances optimales en français et en anglais.
> - **Reset complet** — `./scripts/00-clean-install.sh --uninstall` puis `./scripts/dev-launch.sh`

---

## 8. Raccourcis clavier (aide-mémoire)

### Writer

| Raccourci | Action |
|-----------|--------|
| Ctrl+Alt+Espace | ✨ Générer la suite |
| Ctrl+Alt+Espace | 🖊️ Modifier la sélection |
| Ctrl+Alt+Espace | 📏 Ajuster la longueur |
| Ctrl+Alt+Espace | 📝 Résumer la sélection |
| Ctrl+Alt+Espace | 💬 Reformuler la sélection |

### Calc

| Raccourci | Action |
|-----------|--------|
| Ctrl+Alt+Espace | 🔄 Transformer → colonne résultat |
| Ctrl+Alt+Espace | 🧮 Générer une formule |
| Ctrl+Alt+Espace | 📊 Analyser la plage |

### Communs

| Raccourci | Action |
|-----------|--------|
| Ctrl+Z | Annuler la dernière action IA |

---

*Notice générée pour MIrAI — Extension LibreOffice du programme MIrAI du ministère de l'Intérieur.*

# Architecture — moteur MCP interne + palette universelle

> Ce document est la carte pour qu'un humain **et** un assistant de codage
> puissent reprendre le code sans archéologie. La refacto de la coquille suit
> [l'ADR 0001](adr/0001-refacto-strangler.md).

## Vue en couches

```
┌────────────────────────────────────────────────────────────┐
│ COQUILLE — src/mirai/entrypoint.py (MainJob) + shell/      │
│ enrollment · Keycloak/SSO · device management · auto-update│
│ télémétrie · proxy/_urlopen · SSL · config bootstrap       │
└────────────┬───────────────────────────────────────────────┘
             │ trigger("OpenAssistant") → import paresseux
┌────────────▼───────────────┐   ┌───────────────────────────┐
│ core/entry.py (le pont)    │──▶│ ui/palette.py (DSFR)      │
│ MainJobShell(job)          │   │ chips · prompt · sélection│
└────────────┬───────────────┘   │ zone basse à onglets :    │
             │ ShellServices     │ Conv./Sugg./Raison./Actions│
┌────────────▼───────────────────┴───────────────────────────┐
│ MOTEUR (core/) — jamais d'import de la coquille (testé)    │
│ registry (tools MCP-like) · orchestrator (boucle agentique)│
│ llm_client (natif/JSON) · sse_pump · sinks · presets       │
│ conversation (persistance MVP) · tools/writer · tools/calc │
└────────────────────────────────────────────────────────────┘
```

## Règles non négociables

Chaque règle d'architecture est un test, dans `tests/unit/rules/` (ADR 0001).

1. **Threading — modèle worker + dispatcher**.
   Le run **entier** vit dans un thread worker ; le thread principal retourne
   immédiatement à la boucle d'événements de LibreOffice, qui reste utilisable
   pendant toute la génération. Tout ce qui touche UNO — document, contrôles,
   undo, exécution des tools — repasse par `MainThreadDispatcher`
   (`core/ui_thread.py`) :
   - `post(fn)` pour l'affichage (sans attendre) ;
   - `call(fn, timeout)` pour lire ou modifier le document (rend le résultat).

   **Plus aucun `processEventsToIdle` hors d'`entrypoint.pump_events`**, qui ne
   pompe que sur le thread principal : ni `core/`, ni `ui/`, ni les modules
   communs, ni `shell/`, ni l'add-in — vérifié par analyse AST, pas du texte
   (`tests/unit/rules/`). La classe de gel (et l'abort `std::terminate` dans
   `DispatchUserEvents`) devient impossible par construction, au lieu d'être
   évitée par vigilance.

   Un import UNO paresseux échoue hors du thread principal : les modules de
   `shell/` importent UNO en tête, et entrypoint les importe à son chargement
   (testé).

   Corollaires :
   - **La reprise d'authentification après 401 fait du réseau bloquant** : elle
     vit dans le thread du pump (via la fabrique de requête de `run_stream`),
     jamais sur le thread principal. Même famille de piège que le drain.
   - **La sélection se lit en PUSH** (`XSelectionChangeListener`, livré par
     LibreOffice sur le thread principal), jamais par un thread qui interroge
     en boucle. Le listener est retiré **avant** `dispose()`.
   - **Anti-flood** : les deltas sont coalescés (~120 ms ou ~80 caractères)
     avant d'être postés, sinon la file du thread principal sature et
     l'application redevient molle.
   - **Coût du rendu** : la coalescence ne sert à rien si chaque flush
     recompose tout l'affichage. Le coût par flush doit être proportionnel au
     fragment, pas à l'historique — et un rendu ne relit JAMAIS une source
     persistée (l'historique du fil est en cache, invalidé quand il change).
   - **Pompe** : `AsyncCallback` posté depuis un worker ne réveille PAS la
     boucle d'événements ; la tâche attend le prochain geste de l'utilisateur.
     Les tâches passent donc par une file, drainée par une pompe qui tourne sur
     le thread principal et **se réarme elle-même** — armée au démarrage du run
     (depuis le thread principal), éteinte à sa fin. Entre deux vagues de
     travail elle s'éteint ; `post()` et `call()` la réarment depuis le worker,
     armement délivré au prochain réveil de la boucle. 0,1 % de CPU au repos.
     Il n'existe pas de timer UNO : `com.sun.star.awt.Timer` renvoie `null`.
   - **La pompe s'éteint dès que la file est vide** — se réarmer sans
     condition monopolise la boucle et gèle l'interface immédiatement.
   - **Un `call()` abandonné ne s'exécute plus** : au-delà du délai, l'appelant
     annonce l'échec et la tâche restée en file est sautée ; une tâche déjà
     démarrée rend son résultat. Une pompe qu'`AsyncCallback` refuse d'armer
     fait renoncer tout de suite, sans attendre le délai. Ce qui doit
     s'exécuter malgré tout repasse par `post()` : `ToolContext.undo_end` le
     fait pour que le contexte undo se referme au retour du thread principal.
   - **Écrire du texte** : `model.Text` porte l'état, `control.setText()`
     l'affiche. Un contrôle déjà doté d'un peer ne repeint pas sur la seule
     écriture du modèle — passer par `_set_text()`, jamais par `model.Text`
     directement.
   - **Filet d'état** : les mises à jour de fin de run sont postées, donc
     perdables. `heal_if_stuck()` (sur `windowActivated`) restaure l'interface
     si elle est « occupée » sans worker vivant. Toute machine à états pilotée
     par messages asynchrones a besoin d'un tel filet.
2. **Zéro import de la coquille** dans `core/` et `ui/` — la façade
   `shell_facade.MainJobShell` duck-type l'objet MainJob. Règle exécutable :
   `tests/unit/rules/test_no_entrypoint_import.py`. Ce que le moteur demande à
   la coquille est écrit dans le contrat `ShellServices` (même module) ; la
   façade et le faux des tests `FakeShell` le suivent, membres et paramètres :
   `tests/unit/rules/test_shell_contract.py`.
3. **Pas de pip** : stdlib uniquement (validateur JSON-schema = sous-ensemble
   maison documenté dans `core/tool_calls.py`).
4. **Jamais de contenu documentaire en télémétrie** — uniquement compteurs,
   statuts, durées, noms de tools.
5. **Marianne jamais embarquée** (licence État) — sonde runtime dans
   `ui/dsfr.py` (Marianne → Arial → Liberation Sans).
6. **Aucune formule écrite par l'assistant n'atteint le réseau ni un fichier.**
   Avant tout `setFormula`, `calc_functions.formula_refusal` n'accepte que les
   fonctions connues de Calc (`calc_function_names.py`) moins `WEBSERVICE`,
   `FILTERXML`, `INDIRECT`, `HYPERLINK` et `DDE`, et refuse références
   externes, chemins UNC et URL. Tout texte écrit dans une cellule passe par
   `calc_tools.safe_set_string`, qui applique la même garde à ce qui commence
   par `=`, `+`, `-` ou `@`. La recopie vers le bas vérifie la formule source,
   puis laisse le `FormulaParser` de Calc en décaler les références avant
   chaque `setFormula`.
   Tests : `tests/unit/core/test_formula_guard.py`.

## Les tools (miroir MCP interne)

| Tool | App | Mutant | Rôle |
|---|---|---|---|
| writer_get_selection | W | | texte sélectionné |
| writer_get_document_map | W | | doc en paragraphes numérotés [Pn] |
| writer_replace_paragraphs | W | ✔ | réécrit [Pstart]…[Pend] ; `\n` = nouveaux paragraphes |
| writer_replace_selection | W | ✔ | remplace la sélection (court) |
| writer_insert_text | W | ✔ | insère après sélection / fin de doc |
| writer_find_replace | W | ✔ | paires find/replace exactes |
| calc_get_selection | C | | plage, dimensions, en-têtes, aperçu |
| calc_read_range | C | | plage → tableau texte, cellule à formule « valeur (formule =…) » |
| calc_get_sheet_overview | C | | structure de la feuille |
| calc_write_cells | C | ✔ | écrit des cellules |
| calc_write_result_column | C | ✔ | colonne « Résultat IA » non destructive |
| calc_set_formula | C | ✔ | formule + relecture d'erreur (Err:…) |
| calc_fill_formula_down | C | ✔ | recopie, Calc décale les références relatives |

Un run d'orchestrateur = **un seul contexte undo** (ouvert par le premier tool
mutant, fermé en finally) → l'action complète s'annule d'un Ctrl+Z. La palette
fermée pendant un run le referme elle-même avant de rendre le dispatcher
inerte : sans cela, Ctrl+Z resterait refusé jusqu'à la réouverture du document.

Principe clé (petits modèles) : **la prose longue ne transite jamais en
argument JSON** — elle est streamée en réponse finale vers un *sink*
(`sinks.py` : PaletteSink, WriterTargetSink, CalcCellSink).

**Les capacités du modèle sont MESURÉES, pas supposées** (`core/capabilities.py`).
Trois capacités distinctes : le relais accepte `tools` (A), le modèle appelle un
outil (B), il enchaîne lecture → écriture (C). Seul A était sondé ; c'est C qui
décide du chemin. Mesuré sur Ollama : llama3.2 = A✓B✓C✓, gemma4:12b = A✓B✓C✗,
mistral = A✓B✗C✗. La sonde (2 allers-retours) est déclenchée depuis le menu
« Tester le modèle », son verdict mis en cache par couple (endpoint, modèle) et
annoncé à l'utilisateur. Une sonde interrompue (jeton refusé, délai dépassé,
relais indisponible, réponse vide) n'est ni annoncée comme verdict ni mémorisée :
le verdict précédent reste en place. En mode `native` imposé, un 400/404/422 sur
le corps portant `tools` reste la mesure de A ; en `auto`, c'est le client qui la
fait en basculant en JSON. Sans mesure, on suppose C faux — le chemin déterministe
aboutit toujours, le mode agentique peut échouer en silence.

**Le tool calling est une commodité, jamais une garantie.** Sur un modèle de
taille moyenne, une demande de réécriture du document donnait `iterations=2` :
lecture appelée, écriture jamais. Trois renforts de prompt n'y ont rien changé.
Dès qu'une action DOIT aboutir, elle est pilotée depuis Python — le LLM n'est
alors qu'une fonction texte et le résultat est appliqué par le code
(`core/doc_rewrite.py` et `core/whole_document.py`, même patron que les presets
pipeline). Le mode agentique
reste pour l'exploration et les demandes ouvertes.

**Bascule vers le chemin déterministe : on énumère les QUESTIONS, pas les
ordres.** Sans sélection, tout ce qui n'est pas une demande d'information est
un ordre portant sur le document. Énumérer les verbes de modification est sans
fin ; les questions forment un ensemble fermé. Attention à l'ordre poli
(« peux-tu restructurer… ? ») : seule l'ouverture compte, pas le « ? ».

**Règle de portée : l'IHM annonce, le modèle n'infère pas.** L'orchestrateur
préfixe chaque demande d'une ligne de PORTÉE calculée sur le document. Writer :
sélection courante, ou « aucune sélection ⇒ document entier, de [P1] au
dernier ». Calc : la plage ou les plages sélectionnées ; une cellule seule est
un point de départ, Calc en sélectionnant toujours une. Ce qui va de soi pour
l'utilisateur n'est visible nulle part pour le modèle. Le rappel d'action vit en outre DANS le résultat de l'outil de lecture,
là où il arrive juste avant la décision, plutôt que dilué dans le préambule.
Diagnostic : `assistant.iterations` = 1 ⇒ aucun outil appelé ; = 2 ⇒ lecture
sans écriture.

**Jauge d'activité — `core/progress.py`.** Pendant un run : champ de saisie et
chips grisés, rotor braille rafraîchi ~200 ms, phase courante (Réflexion /
Rédaction / Action sur le document), compteur de jetons et chronomètre. Le
compteur est une estimation locale (caractères ÷ 4) **marquée `~`**, remplacée
appel par appel par la valeur exacte si le relais envoie spontanément un bloc
`usage` — jamais réclamé, car `stream_options` fait rejeter la requête par
certains relais. Un run de plusieurs appels additionne leurs décomptes.
Le thread `mirai-pulse` ne touche aucun contrôle : il poste chaque image, et
une image arrivée après l'arrêt de sa jauge est écartée ; la jauge s'arrête
avant que l'état final ne s'affiche. « Arrêter » passe par elle aussi : elle
tient la phase « Arrêt en cours… » jusqu'à la fin du run. Chaque chemin de run reçoit la jauge et
la passe à `llm.step`, les presets par leur paramètre `progress`.

**Bilan d'un run — ligne d'état.** À la fin d'un run, la ligne d'état montre son
bilan en gras, coloré selon l'issue : vert quand le document a été modifié,
orange quand le résultat n'a pas été écrit (question du modèle, texte visé
modifié, réponse vide ou refusée), rouge pour une panne du réseau ou du service
IA (`orchestrator.is_outage`). Elle n'en affiche qu'un libellé court ; le texte
complet est dans l'infobulle et dans le fil. Un bouton d'action le dit par le
type de son message (`presets.Written`, `presets.Failed`), un run agentique par
`RunResult.changed`, vrai dès qu'un outil mutant a abouti. Le bilan reste jusqu'au
run suivant ou à « Nouvelle conversation » ; une analyse du document qui finit
après lui le remet à sa place au lieu d'afficher « Prêt ».

**Le corps ne prend jamais le style d'un titre.** Préserver le style de chaque
paragraphe ne suffit pas : écrite position par position, une plage qui contient
un titre y déverse du corps de texte, qui s'affiche en style Titre. La demande
libre sans sélection envoie donc tout le corps d'un seul appel, pour qu'une
demande globale (« en deux paragraphes ») garde son sens, avec les titres
intérieurs marqués « # » : le modèle rend ceux qu'il garde et
`doc_rewrite.styled_lines()` redonne à chaque paragraphe un style de titre ou
de corps. Les actions rapides, elles, réécrivent section par section
(`doc_rewrite.sections()` : un titre et son corps, jusqu'au titre suivant),
titres en place ; la demande libre aussi au-delà de `document_chunk_max_chars`
caractères (20 000 par défaut), et la palette le dit. `core/whole_document.py`
lit le document avant le run et n'écrit qu'une fois la dernière réponse reçue,
dans une seule action d'annulation, si le document n'a pas changé entre-temps.
Un document sans texte de corps, vide ou fait de titres seuls, n'a rien à
réécrire : la demande libre y rédige le texte demandé et l'écrit à la fin du
document, dans le style du corps.
Les tableaux du corps sont comptés à la même lecture, mais leur texte n'est ni
lu ni écrit : l'énumération du corps rend un tableau comme un seul élément.
Le bilan dit combien de tableaux l'action a laissés de côté, et les presets
annoncent un document fait de tableaux seuls, ou de titres et de tableaux, au
lieu de le dire vide ou fait de titres seuls.
Cette lecture note aussi quel paragraphe suit chaque tableau : un morceau
réécrit s'arrête à un tableau, car effacer d'un seul tenant les paragraphes en
trop de part et d'autre le supprime. En remplacement, la demande libre sur un
corps coupé par un tableau passe donc morceau par morceau, et la palette le
dit ; en ajout, rien n'est effacé et elle part d'un seul appel ; le texte
rédigé pour un document sans corps va après le dernier tableau, ou avant lui
quand seul un index (table des matières) le suit ; et
`writer_replace_paragraphs` refuse une plage qui enjambe un tableau, sauf avec
une ligne par paragraphe, qui garde chaque texte de son côté.

**Écriture de configuration atomique.** `set_config` écrit dans un fichier
temporaire puis `os.replace`. En place, un lecteur concurrent peut voir un JSON
tronqué, repartir sur les valeurs par défaut et perdre les credentials — soit
une entrée non désirée dans l'état absorbant.

**Règle d'écriture : jamais de `setString` sur une plage multi-paragraphes.**
LibreOffice applique alors le style du PREMIER paragraphe à tout le bloc — un
document titre + corps repart intégralement en style titre. On écrit donc
paragraphe par paragraphe (`para.setString`), on efface le surplus d'un seul
tenant par une plage de curseur (`removeTextContent` ne supprime rien quand
Writer enregistre les modifications), et les paragraphes ajoutés héritent du
style du **dernier** remplacé. `writer_get_document_map` annote les styles
(`[P1] <Heading 1>`) et termine par `[FIN DU DOCUMENT — N paragraphes]` : sans
ces deux repères, le modèle fusionne un titre avec le corps, ou s'arrête avant
la fin.

**Règle de complétude du catalogue.** Tout outil de LECTURE doit avoir son
pendant d'ÉCRITURE à la même granularité, sinon le modèle sait décrire ce
qu'il faudrait faire sans pouvoir le faire — et l'utilisateur voit « il ne se
passe rien » alors que le run se termine en succès. C'est ce qui manquait à
`writer_get_document_map` : il numérotait les paragraphes que rien ne savait
réécrire, si bien qu'une demande de restructuration sans sélection recevait une
réponse en texte et laissait le document intact.
Symptôme à reconnaître : télémétrie `iterations=1`, `ok=true`, document
inchangé ⇒ **aucun outil appelé** — regarder le catalogue avant le moteur.

Le prompt système porte la contrepartie : *« AGIS, NE DÉCRIS PAS »* — appliquer
la modification avec les outils d'écriture, et traiter l'absence de sélection
comme « la demande porte sur le document entier ».

## Presets (les chips de la palette) — `core/presets.py`

- **pipeline** (Python pilote, iso-fonctionnalité stricte avec l'historique,
  marqueurs `---début-du-…---` conservés) : Résumer, Simplifier,
  Raccourcir/Allonger, Corriger, Traduire, Transformer (Calc), Analyser (Calc).
  Les presets Writer lisent leur cible (texte et plage) en un seul `on_main`
  avant l'appel au modèle, affichent le texte dans la palette au fil du flux,
  puis l'écrivent en un seul passage sur le thread principal, dans une seule
  action d'annulation (`WriterTargetSink`). Un arrêt, une erreur ou une
  question du modèle n'écrivent rien ; une cible modifiée pendant le run non
  plus, et la palette le dit.
  Sans sélection, ces presets portent sur tout le document, par le même
  chemin que la demande libre (`core/whole_document.py`) : réécriture section
  par section, ou ajout d'un seul bloc après le dernier paragraphe. Le résumé
  suit toujours le dernier paragraphe ; au-delà de `document_chunk_max_chars`,
  il se fait par étapes (chaque morceau de section, puis l'ensemble).
  Corriger et Traduire gardent le découpage du texte : chaque paragraphe,
  titres compris, part sur sa propre ligne et revient à sa place
  (`whole_document.rewrite_paragraphs`), et une réponse identique au texte
  n'est pas écrite. Les deux écrivent par morceaux (`core/word_edits.py`) :
  Corriger ne remplace que les mots corrigés, Traduire que les lignes
  traduites ; le reste garde sa mise en forme, et chaque paragraphe d'une
  sélection sa place, là où Writer fondrait la plage récrite d'un coup en
  un seul paragraphe. Une plage où une note, un champ, un commentaire ou
  une image décale les positions, ou qu'un remplacement couvrirait, n'est
  pas écrite (`word_edits.apply`) : Writer les effacerait. Le modèle lit
  une note comme son numéro collé au mot (« delai1 ») : ce qu'il change à
  ce seul numéro n'est pas écrit.
  Les presets Calc lisent la partie utile de la sélection en un seul `on_main`
  avant l'appel au modèle (une colonne ou une ligne entière est bornée à la
  zone utilisée), affichent chaque réponse dans la palette au fil du flux, puis
  l'écrivent en un seul passage sur le thread principal (`CalcCellSink`).
  Cette lecture est bornée : Transformer refuse, avant de lire une cellule,
  une partie utile de plus de 500 lignes ou 50 000 cellules ; Analyser
  s'arrête aux lignes qui tiennent dans `document_chunk_max_chars`, et le dit
  au modèle, en tête de la cellule d'analyse et dans le bilan. Transformer
  écrit chaque ligne dès que sa réponse est complète, dans une seule action
  d'annulation qui comprend l'en-tête ; un arrêt garde les lignes finies ;
  une ligne dont la source a changé pendant le run n'est pas écrite,
  et une réponse refusée par la garde des formules est comptée et signalée.
  Sur une feuille protégée, Transformer et Analyser refusent avant le premier
  appel au modèle si une cellule qu'ils écriraient est verrouillée ; ils
  revérifient à chaque écriture, car la feuille peut être protégée pendant le
  run.
- **agentique** (le LLM pilote les tools) : Formule (Calc — contexte de feuille
  + retrieval `config/calc-functions.json`) et le **prompt libre**, qui couvre
  désormais les demandes documentaires (« restructure en deux paragraphes »)
  grâce à `writer_replace_paragraphs`.
- Les chips « Continuer » et « Modifier » ont été retirées : le prompt libre
  les couvre, et une rangée courte tient sur une seule ligne
  ([ADR 0002](adr/0002-moteur-et-palette.md), point 4).
- Télémétrie : spans historiques conservés (`SummarizeSelection`, …) avec
  `{"via": "palette"}` + nouveaux spans `assistant.open/run/tool`.

## Client LLM double-mode — `core/llm_client.py`

- `llm_tool_mode` : `auto` (défaut) | `native` | `json` — distribuable par DM.
- `auto` : tools OpenAI natifs d'abord ; HTTP 400/404/422 sur une requête
  portant des tools → bascule définitive en JSON (cachée dans
  `llm_tool_mode_detected`).
- Mode JSON : catalogue + protocole dans le prompt système ; parseur tolérant
  (fences, `<think>`, virgules traînantes, quotes typographiques) ; deltas
  retenus tant que la réponse ressemble à un tool call, **flush intégral si le
  parse échoue** — la sortie du modèle n'est jamais perdue.
- Modes texte et natif : un bloc `<think>` en tête de réponse est retenu, les
  deltas ne livrent que ce qui suit `</think>` ; `StepResult.text` retire tous
  les blocs, y compris un bloc que le plafond de tokens a laissé ouvert.
- Clamps max_tokens par modèle réappliqués par la façade
  (`shell_facade.MODEL_TOKEN_LIMITS`) car `make_chat_request` ne les a pas.

## Persistance de conversation (MVP) — `core/conversation.py`

`<UserConfig>/mirai/assistant_conversation.json` — 20 échanges / 100 Ko max,
écriture atomique, tolérant à la corruption, local uniquement, bouton
« Nouvelle conversation » (efface le fil de l'application affichée). Les tours user + réponses finales seulement
(jamais les tool calls). Injection des derniers échanges de la même
application (Writer ou Calc) dans le contexte (cap ~4 000 caractères).
L'onglet « Conversation » de la palette affiche le fil d'une seule application
et suit le document actif (activation de la fenêtre ou début de run).

## Bases DM — `shell/dm_bases.py`

Fonctions pures, sans UNO ni `self`, appelées par les enveloppes `_failover_ordered_urls`,
`_active_bootstrap_url`, `_is_insecure_bootstrap_url` de `MainJob` : ordre des candidats (liste
annoncée par le DM, puis celle de l'OXT, puis le dernier gagnant en repli ; les bases que le
processus a vues échouer en queue, `ShellRuntime.unreachable_dm_bases`), bases à essayer dans la
même récupération quand le DM qui répond en nomme d'autres avant lui (`ahead_of`, un seul saut),
DM actif, détection d'une passation (`is_switch`), hôtes sans vérification TLS. La tentative HTTP
par base et le parcours des candidats vivent dans `shell/config_fetch.py`, qui reçoit les en-têtes
(relais compris) et de quoi ouvrir la requête, sans le `MainJob`. L'enrôlement est unique par processus
(`ShellRuntime.enrollment_lock`, `enrollment_generation`) parce que le DM fait tourner la paire à
chaque `POST /enroll`.

## Directive de mise à jour : `shell/update_directive.py`

Une fonction, sans UNO : `to_apply(response, installed_version, developer_build)` rend la
directive `update` ou `rollback` d'une réponse `/config` de schéma 2, ou `None`. `_fetch_config`
l'appelle sur la réponse retenue, et `_schedule_update` ne reçoit que ce qu'elle rend. Chaque refus
laisse une ligne dans le journal : pas de directive, version cible déjà installée, ou version
développeur.

La marque développeur est lue par `LocalConfig.developer_build()` (`local_config.py`) : elle vit
dans le `config.default.json` embarqué dans l'OXT, écrit par `02-build-oxt.sh --dev` seul. Ni
`settings.json` ni le DM ne la posent ni ne l'effacent. `entrypoint._show_about_dialog` s'en sert
pour le libellé « Version X (développeur) » et pour masquer le bouton « Mises à jour ».
`entrypoint._reconcile_update_state` la lit aussi : une version développeur laisse telle quelle une
mise à jour en attente, sans rien rapporter au DM ; c'est la version normale qui la clôt.

## Fonctions coupées par le DM : `feature_flags.py`

Module commun, bibliothèque standard seulement. Le bloc `features` de la réponse `/config`
remplace le précédent en entier ; seule la valeur `false` coupe une fonction, un flag absent
vaut activé (`feature_flags.enabled`).

- `ShellRuntime.features` garde le dernier bloc servi dans le processus, rempli par
  `remember_features`, appelé par `config_answered` dans le succès de `_fetch_config` (réponse de schéma 2 seulement).
  `local_config.save_dm_snapshot(..., features=)` en recopie les valeurs booléennes sous la
  clé `features` de `dm_snapshot.json` ; `delete_snapshot(keep_features=True)` les y laisse
  quand une mise à jour de l'extension efface le reste de l'instantané.
- La coquille expose `feature_enabled(name)` sur le contrat `ShellServices` et sur
  `MainJobShell`. `=PROMPT()` n'a pas accès à la coquille : il lit l'instantané.
- Points de contrôle : `core/entry.py` (`open_palette`, avant l'ouverture),
  `ui/palette.py` (`_start_run` pour une requête, `start_document_analysis`, puis les deux
  workers après `wait_for_config` : la réponse attendue peut porter la coupure),
  `calc_prompt_function.py` (`prompt()`).
- Pour qu'une fonction soit coupable, elle appelle `shell.feature_enabled(nom)` avant d'agir, et
  `nom` figure dans `FLAGS` et dans `featureToggles` de `dm-config.json` :
  `tests/unit/test_feature_flags.py` vérifie que les deux concordent.

## Communications du DM : `shell/communications.py`

Module de la coquille, sans UNO. `ShellRuntime.communications` garde une instance de `Communications` par processus : le bloc `communications` de la dernière réponse `/config` et le DM qui l'a servie (`_served`), le fichier `dm_acks_pending.json` (constante `ACKS_FILE`) et la boîte d'envoi des acquittements.

- `to_show` rend les communications de `SHOWN_TYPES` non lues sur ce poste, `[{id, title, body}]`, dans l'ordre servi. Tant qu'aucune réponse `/config` n'est arrivée dans le processus, il lit le bloc de `dm_snapshot.json`. Il retient le DM dont vient la liste (`_shown_from`) : c'est à lui que l'acquittement est dû.
- `answered` (appelé à chaque réponse `/config`, avec son bloc ou `None`) remplace ce qui est en mémoire et vide `pending` s'il était dû à un autre DM. `acknowledge` (à la fermeture du dialogue) range les identifiants lus dans `seen`, sous le DM de la liste montrée, et les ajoute à `pending` si ce DM est encore le DM actif. `seen` n'est jamais élagué au fil des réponses, seulement borné à `SEEN_KEPT` identifiants par DM : au-delà, les plus anciens sont oubliés, sauf ceux de la liste dont vient le dialogue (`_listed`).
- Les deux lancent `_flush` dans le thread `mirai-acks`, jamais attendu par l'appelant : une série d'envois à la fois par DM, qui prend à la suite ce que le dialogue ajoute pendant un envoi et ne réécrit `pending` que si le fichier appartient encore à ce DM.
- `ack_sender(job, base)` rend la fonction `send(identifiant)` qui poste `{base}/communications/{id}/ack` avec la paire relais et le transport du job ; `Communications` ne connaît que `send`, ce qui le laisse testable sans `MainJob`. `send` rend le statut HTTP, ou `None` sans réponse ou sans paire relais pour ce DM ; c'est ce statut qui décide de garder ou de retirer l'acquittement.
- `ShellRuntime.config_answered(job, base, response)` est appelé par `entrypoint._fetch_config` pour la réponse retenue. Il retient les flags (schéma 2 seulement) et passe le bloc à `Communications.answered`, dont une exception est journalisée sans empêcher la réponse d'être appliquée.
- `ShellRuntime.communications_to_show(job)` et `acknowledge_communications(job, identifiers)` donnent `_active_bootstrap_url()` comme DM actif ; le second fournit `ack_sender` pour le DM que `Communications` lui nomme.
- Façade : `ShellServices.communications()` et `acknowledge_communications(identifiers)` sont implémentés par `MainJobShell`, sans garde propre : `core/entry._show_communications` journalise ce qu'ils lèvent. `FakeShell` les offre aussi ; le contrat est vérifié par `tests/unit/rules/test_shell_contract.py`.
- `core/entry.open_palette` appelle `_show_communications(shell)` après le contrôle du composant (Writer ou Calc) et avant `feature_enabled`. Une exception y est journalisée et n'empêche pas l'ouverture de la palette. Le gate d'enrôlement est dans `MainJob.trigger`, en amont.
- `ui/communications.py` : `show(shell, communications)` ouvre le dialogue modal (`dsfr.make_dialog`) sur le thread principal et rend les identifiants des pages affichées. Le texte passe par `core/text_filters.strip_markdown`.
- Tests : `tests/unit/test_communications.py` (état, boîte d'envoi), `tests/unit/core/test_communications_dialog.py` (dialogue), `tests/unit/core/test_entry_open.py` (ordre avant la palette), fin de `tests/unit/test_dm_exchanges.py` (POST, en-têtes, schéma).

## Connexion et état de la connexion : `shell/connection_state.py`

`connection_state.check(station, service)` rend l'état affiché dans Paramètres, sans UNO. Quand le DM utilise Keycloak, la session passe d'abord : sans session, l'état dit si elle peut être renouvelée ou s'il faut se connecter. Puis une demande `/models` part au service d'IA avec le jeton de l'assistant : un 2xx ou un 404/405 (service qui ne publie pas ses modèles) donnent `CONNECTED`, un 401 ou un 403 `REFUSED`, le reste `UNREACHABLE`. `REFUSED` renvoie l'utilisateur vers son support : un refus ne le donne que si le DM a répondu pendant la vérification et ne retient aucun jeton, sinon il donne `UNREACHABLE`. Une erreur n'est rendue qu'après une réparation de chaque sorte : relire `/config` (y compris sans session, le DM a pu changer de Keycloak ou de client), renouveler la session sans le jeton que le service vient de refuser, enrôler à nouveau si le DM répond mais retient le jeton du service d'IA (`llmToken` vide, ou `_auth_notice` quand il donne une clé fixe).

- `workstation(job)` relie ces étapes à `MainJob`. `Service` est relu à chaque demande, une réparation pouvant changer son adresse et son jeton.
- `reload_config(job)` : la configuration redemandée au Device Management (`force=True`), après avoir attendu une récupération déjà en route. Le bouton Recharger des deux fenêtres l'appelle.
- `shell/latest_task.py` : `LatestTask`, partagé par `StatusLine` et `SettingsSession`, vit jusqu'à `close()`. Chaque `start` lance un thread `mirai-connection` ; `work` reçoit `attendu()`, faux dès que personne n'attend plus le résultat, et seul le dernier demandé conclut, sur le thread principal (`MainThreadDispatcher`). Un travail qui lève conclut avec `broken`.
- `shell/status_line.py` : `StatusLine` écrit la vérification dans la fenêtre à champs (version développeur ou sans Device Management). `described` traduit l'état en texte et gravité (`ok`, `warn`, `fail`).
- `shell/settings_session.py` : `open_settings(job)` ouvre la fenêtre Paramètres d'une version normale et rend la main à sa fermeture. `SettingsSession` retient la dernière situation établie ; `act` lance la connexion ou l'annule, `reload` relit la configuration, `run` ferme le tout. `Services` rassemble ce que la fenêtre demande au poste ; `services_of(job)` les rend, en lisant le service de l'assistant par `settings_endpoint.service("", "")`. Le verrou `ShellRuntime.settings_browser` fait attendre une connexion ou un rechargement que la connexion abandonnée soit finie, même après une fermeture et une réouverture de la fenêtre : elle tient encore le port du retour.
- `ui/settings_window.py` + `ui/dsfr_components.py` : `SettingsWindow` montre une `View` (badge, phrase, bouton de situation, modèle et description, erreur, rechargement) et transmet les gestes ; ce qu'elle montre se décide dans `settings_session.py`. Chaque composant DSFR est un vrai contrôle UNO, qui porte le nom, le rôle, le clavier et la lecture par lecteur d'écran, recouvert d'une fenêtre peinte qui le dessine et reçoit la souris. Mesures en pixels CSS multipliées par la densité de l'écran ; couleurs, mesures et icônes de @gouvfr/dsfr 1.15.4, thème clair.
- `settings_endpoint.service(typed, key)` : dans une version normale, la vérification porte sur le service de l'assistant ; la fenêtre normale l'appelle avec `("", "")`, sans champs. Dans une version développeur ou sans Device Management, elle porte sur l'adresse et la clé saisies.
- `shell/sign_in.py` : la connexion Keycloak sans boîte de dialogue. `client_of` rend le client ou les messages à montrer ; `open_session` ouvre la page de connexion et attend le retour. `browse(url)` ouvre la page une fois le serveur de callback à l'écoute : `MainJob._authorization_code_flow` l'ouvre directement ; la fenêtre normale laisse Python ouvrir le navigateur en tâche de fond, parce qu'il attend parfois plusieurs secondes celui qu'il démarre, et ne revient au thread principal que pour l'ouvrir par LibreOffice (`open_url(..., on_main_thread)`). C'est l'appelant qui montre l'attente et les messages, et qui peut annuler (`cancel_event`). `_authorization_code_flow` demande en plus une confirmation ; la fenêtre normale n'en demande pas. La session courante n'est remplacée que par une connexion réussie ; la fenêtre normale écarte aussi les jetons arrivés après une annulation ou une fermeture (`wanted`). Le port du retour est unique : quand il est pris ou refusé, le plus souvent parce qu'une autre connexion attend encore, par exemple celle du démarrage, `open_session` rend `callback_server_error`. La fenêtre normale conseille de finir ou d'annuler l'autre, puis de s'adresser au support.

## Fichiers locaux et secrets — modules partagés de `src/mirai/`

- `local_config.py` : dossier `<UserConfig>/mirai/`, écritures atomiques, aucune valeur secrète
  (`redact_dm_config` vide les clés de `SECRET_DM_KEYS` avant `dm_snapshot.json`), effacement
  complet à la désinstallation. Voir `docs/donnees-locales.md`.
- `config_store.py` : la valeur que prend une clé de configuration. Il fixe d'où une clé peut
  venir (`TRANSPORT_KEYS` de l'OXT, `LOCAL_ONLY_KEYS` jamais du DM, `SECRET_DM_KEYS` jamais de
  l'instantané) et les règles propres à l'adresse, au jeton et au modèle du service d'IA. Ordre :
  réponse du DM en mémoire, sinon son instantané, puis réglages de l'utilisateur, puis défauts de
  l'OXT ; le modèle est celui du DM, sauf dans une version où l'utilisateur règle lui-même son
  service d'IA (`user_sets_service`) : le sien a alors la priorité. Sans modèle du DM, c'est le
  premier de la liste que la palette a reçue du service d'IA (`shell/model_list.py`) ; sans liste,
  et toujours pour `=PROMPT()`, la demande part sans modèle : le proxy du DM y met le sien. Les
  couches lui sont
  passées : `MainJob.get_config`, `_get_config_from_file` et `LocalConfig.get` lui délèguent,
  `load_config` de l'add-in `=PROMPT()` via `config_store.merged`.
- `shell/user_service.py` : dans une version normale, efface au démarrage l'adresse, la clé et le
  modèle enregistrés (réglages, coffre, mémoire) et `set_config` refuse de les enregistrer. Le
  journal nomme les clés effacées, sans valeur.
- `credentials.py` : jetons courts en mémoire, secrets durables dans le coffre de l'OS
  (Gestionnaire d'identification Windows, trousseau macOS, mémoire ailleurs). Partagé avec
  l'add-in `=PROMPT()` sous le même nom de module.
- `log_setup.py` : journal `mirai/mirai.log`, rotation 1 Mo × 1. Ni jeton, ni réponse `/config`
  brute du DM, ni corps de requête envoyé au modèle, ni texte du document (les lignes `[journal]`
  n'y portent que la taille des extraits, affichés dans l'onglet « Actions »). Porte aussi le
  User-Agent commun à tous les appels HTTP de l'extension et le masquage des en-têtes sensibles
  (Authorization, clés d'API, relais, proxy) avant qu'ils n'atteignent le journal.

## Ajouter un tool en 5 étapes

> Avant d'écrire quoi que ce soit, poser les trois questions de complétude :
> existe-t-il (a) une lecture pour se repérer, (b) une écriture de même
> granularité, (c) une consigne du prompt système qui impose d'utiliser la
> seconde ? Répondre « non » à l'une des trois donne un assistant qui commente
> au lieu d'agir.

1. Handler `def mon_tool(ctx, args) -> ToolResult` dans `core/tools/…`. Un tool
   Calc écrit par `safe_set_string` ou après `formula_refusal` (règle 6). Il
   teste d'abord `calc_tools.any_locked` : la protection de feuille ne bloque
   que l'interface.
2. `registry.register(ToolSpec(name="app_mon_tool", description=…, parameters=
   {schema}, handler=…, apps=(…), mutates=bool))` dans `register()`.
3. Libellé du journal d'actions : une clé `tool.<nom>` dans
   `ui/palette.py:TOOL_LABELS`, son texte dans les cinq `src/mirai/locales/*.json`.
4. Test dans `tests/unit/core/test_tools_uno.py` (fakes `tests/stubs/fake_docs.py`).
5. Si le tool sert un preset : câbler dans `core/presets.py` + test golden.

## Tests

`python3 -m pytest tests/unit/ tests/integration/ -q` (ou `./scripts/03-test-local.sh`) : coquille + moteur.

Outils partagés des tests (`tests/stubs/`, `tests/unit/conftest.py`) :
- `fast_clock` : les `sleep` de la coquille rendent la main tout de suite et
  `time()` avance d'autant, si bien que les boucles à échéance se terminent.
- `helpers.http_response` : réponse `urllib` factice.
- `network` : faux réseau placé sous la coquille (`fake_network.FakeNetwork`). Il
  montre chaque requête telle qu'elle partirait (en-têtes, corps, délai, proxy,
  vérification des certificats) sans citer un membre de `MainJob`, et fait
  échouer le test si une requête part sans réponse prévue. Sans lui, un test
  unitaire reste hors ligne : toute requête échoue comme sur un poste sans réseau.
  `network.on(..., hold=evt)` garde la requête en vol (déjà visible dans
  `network.sent`) jusqu'à ce que le `threading.Event` `evt` soit levé, deux
  secondes au plus : un test peut observer un envoi encore en cours. `network.settle()` attend les envois
  faits en arrière-plan, et `helpers.spans_sent` rend les spans reçus par le
  collecteur de télémétrie.
- `dm_responses.dm_response(nom)` : une réponse `/config` du Device Management,
  lue dans `tests/fixtures/dm/` (`v2`, `settings_section`, `flat`,
  `access_denied`, `keycloak`) ; un dict neuf à chaque appel.
- `make_job()` : `MainJob` sur un UNO simulé. `announce_load=True` garde le span
  de télémétrie envoyé au chargement ; `background_refresh=True` garde le
  rafraîchissement en arrière-plan de la configuration du Device Management, que
  remplace un mock par défaut ; `extension_version="1.4.0"` donne la version
  installée de l'extension, inconnue sinon.
- `thread_guard` : enveloppe un faux document ou ServiceManager dans un
  `ThreadGuard` ; tout accès hors du thread propriétaire fait échouer le test.

Golden iso-fonctionnels : `test_presets_writer.py` / `test_presets_calc.py`
rejouent chaque fonction historique via le moteur (FakeShell + SSE scripté +
faux documents à état réel).

## Dette nommée

La refacto de la coquille et les suppressions décidées sont suivies par
[l'ADR 0001](adr/0001-refacto-strangler.md) et le ticket #98.

1. Unifier `=PROMPT()` (`calc_prompt_function.py`) sur la façade (≈150 lignes
   dupliquées de la coquille, sans Keycloak ni relais).
2. `ui_ask_user` (questions de clarification interactives dans la palette).
3. Multi-conversations + recherche ; sidebar historique ;
   permissions par tool ; rafraîchir les chips quand l'app change sous une
   palette ouverte.

## Diagnostic

- **« Il ne se passe rien »** recouvre plusieurs causes : demande prise pour une
  question, modèle qui n'enchaîne pas lecture et écriture, réglage débranché,
  chemin sans écriture, réponse absente parce que le raisonnement a épuisé
  `max_tokens`. On lit d'abord le chemin emprunté (`run.kind` du span
  `AssistantRun`, lignes `[journal]` de `mirai/mirai.log`), avant de chercher
  pourquoi il a échoué.
- **Palette restée « occupée »** : une pile du processus LibreOffice (par exemple
  `sample <pid>` sous macOS) distingue deux gels.
  - Thread principal dans `SalYieldMutex::doAcquire` : interblocage, un thread
    détient le SolarMutex. Sa pile porte l'appel fautif.
  - Thread principal au repos dans `Application::Yield`, sans thread Python
    vivant : le run est fini, mais ses messages postés n'ont pas été délivrés.
    `heal_if_stuck()` rattrape ce cas à l'activation de la fenêtre.

## Environnement de dev macOS — piège connu

macOS 26 (Darwin 25.5) tue les binaires auxiliaires de LibreOffice.app
(`uno`, `unopkg`, python embarqué) : SIGKILL « Launch Constraint Violation »
→ `unopkg add` et l'install in-process échouent. Réparation :
re-signature ad hoc (`codesign --force -s - <binaire>`) de
`Contents/MacOS/{uno,unopkg,gengal,regview,senddoc,unoinfo,uri-encode,xpdfimport,opencltest}`
et du framework Python embarqué. **À refaire après chaque mise à jour de
LibreOffice.app.**

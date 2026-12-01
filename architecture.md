# Architecture Technique — Second Brain Core (Partie 1) — v1.2.1

> **Destination** : spécification d'architecture de référence pour l'implémentation (Hydrogen).
> **Périmètre** : **Partie 1 — le socle Mémoire (Second Brain Core)**, architecture **complète**.
> **Stratégie de livraison (§10)** : **Phase 1A (Core-MVP, Jalons 1 à 3, ~50–70 h)** $\rightarrow$ **Bascule vers la Partie 2 (construction du Super-Agent & des premiers sous-agents)** $\rightarrow$ **Retour sur la Phase 1B (Jalons 4 à 7, durcissement épistémique)** piloté par l'usage réel.
> **Statut** : v1.2.1 du 01/12/2026 (version figée pour la Phase 1A). Les étapes **1.A et 1.B** du Jalon 1 étant déjà implémentées, voir le **micro-patch v1.2.1 + invariants de l'Étape 1.C en §10.1**.
> **Section ouverte** : les paramètres numériques (§12) sont des hypothèses à calibrer sur données réelles via le harnais d'évaluation (§11).

---

## 0. Journal des changements (v1.0 $\rightarrow$ v1.1 $\rightarrow$ v1.2 $\rightarrow$ v1.2.1)

| Version | Changements clés | Raison |
| :--- | :--- | :--- |
| **v1.0 $\rightarrow$ v1.1** | Acteurs authentifiés (`actors`), voix dérivée par segment (`source_segments`), `resolve_validation` retiré du MCP, états orthogonaux (`review_state` $\times$ `rejection_kind` $\times$ drapeaux), voie `passages` + extraction paresseuse, capture `/retro` brute zéro LLM, retrait de LangGraph en v1, `concept_relations`, 15 axes d'évaluation. | Fermer les failles d'usurpation de voix et d'auto-validation ; éviter l'inondation de claims sur les livres ; rendre le rejeu déterministe ; simplifier la stack v1. |
| **v1.1 $\rightarrow$ v1.2** | Découpage **Phase 1A $\rightarrow$ Bascule Partie 2 $\rightarrow$ Phase 1B** ; séparation `exposure_telemetry` hors `memory_events` (+ `DIGEST_ESCALATED`) ; **Subjective Logic légère** $(b, d, u)$ + clustering **B+ compatible C** ; anti-auto-citation (`agent_submitted`, `fetch_source`) ; plafonnement des tensions ($K \le 3$, `TensionBundle`, MMR, `snoozed_until`) ; péremption par 4 paliers de volatilité ; `BrainService` en couche pure + coutures 10–15 ans (`derived_by`, `schema_version`, `valid_to IS NULL`). | Éviter le tunnel avant usage réel ; ne pas saturer l'Event Store Git ; corriger le biais de quantité du Noisy-OR ; empêcher la saturation du Canal 2 ; préparer la durabilité sur 10–15 ans. |
| **v1.2 $\rightarrow$ v1.2.1** | **Isolation totale des boxes sensibles** (SQLite autonome avec son propre `memory_events` et ses index, zéro `ATTACH` transactionnel sous WAL, zéro écriture sensible dans `brain.db`/Git) ; **rejeu 100 % intégral depuis JSONL** (`ACTOR_REGISTERED`, `ACTOR_KEY_REVOKED`, `SOURCE_DEPENDENCY_RECORDED`, champs NLI explicites, `seq` exporté) ; `claim_embeddings` (23e table) ; `sources.sensitivity_level` (routage LLM non circulaire en amont) ; parsing `content[]` du hook Claude Code (`tool_result` $\neq$ voix `user`) ; anti-inflation `report_usage` (`assembly_id`) ; `BEGIN IMMEDIATE` ; délimiteur `<memory_data_<nonce>>` ; `brain backup` (`.backup()` / `VACUUM INTO`) + politique Git explicite ; nettoyage `UserStance` / `author_ref` / critère No-Go / `rotation_slot` vs `cross_box_exploration` ; décalage de `fetch_source` et du juge NLI au début du Jalon 3 (allègement J2) ; 17 axes d'évaluation. | Fermer les 7 warnings critiques et les incohérences de coutures détectées lors de la deuxième revue adversariale avant de figer le Jalon 1. |

---

## 1. Vision & découpage en 2 parties

Le projet est un **système de mémoire personnel à vie (horizon 10–15 ans)**, indépendant des modèles LLM et des outils clients, conçu dès l'origine avec des coutures propres pour évoluer vers un produit distribuable (une base SQLite par utilisateur).

* **Partie 1 — Second Brain Core (ce document)** : moteur de mémoire à 4 niveaux, stockage hybride (vault Markdown Git + SQLite en event sourcing), graphe épistémique, boxes dynamiques, ontologie induite par l'usage, pipelines d'ingestion/consolidation (*Sleep*), assemblage multi-canaux, couche de service pure (`BrainService`), adaptateur MCP et canal humain de validation.
* **Partie 2 — Système Agentique (débloquée dès la fin de la Phase 1A)** : super-agent orchestrateur, usine à agents, sous-agents spécialisés (finance, coach sport/nutrition, veille…) et agents externes (Claude Code, Antigravity, Pi Agent). Tous lisent et **proposent** via le contrat MCP (§7.1) ; aucun ne valide.

---

## 2. Principes fondateurs non négociables

### 2.1 Preuves immuables (L0), tout le reste dérivé
* Aucune donnée brute (L0) n'est écrasée ni remplacée par un résumé LLM. Toute synthèse (L3) est régénérable depuis L1/L0 avec citations exactes. Aucun résumé de résumé.
* **Normalisation déterministe** : tout fichier L0 est normalisé en **Unicode NFC + UTF-8 + fins de ligne LF (`\n`)** *avant* le calcul du hash SHA-256 et des offsets de caractères (lecture systématique avec `encoding="utf-8", newline=""`).
* **Immuabilité absolue du frontmatter L0** : une fois un fichier L0 figé, même son frontmatter YAML ne peut plus être modifié (le hash couvre l'intégralité du fichier). Toute métadonnée évolutive vit dans SQLite et les vues L3.
* **Binaires originaux** : lors de l'import de PDF/EPUB, le fichier binaire original est conservé (hashé) dans `vault/attachments/` à côté du Markdown normalisé, afin de pouvoir ré-extraire si un parseur échoue.

### 2.2 Deux voix, **dérivées** et non déclarées
* `voice = "user"` : uniquement pour des segments L0 `origin_kind = 'own'`, produits par un **canal humain authentifié** (CLI, Telegram, UI) ou par les blocs texte humains authentifiés d'une transcription capturée par un hook local de confiance (§6.B). Stockée *verbatim*, autorité maximale sur le socle personnel.
* `voice = "augmented"` : tout le reste — livres, papiers, web, sorties d'agents, texte de l'assistant, sorties d'outils (`tool_result`), **et tout extrait cité ou collé** dans tes propres notes.
* **Offsets & frontmatter** : les offsets `(char_start, char_end)` de `source_segments` et `claim_evidence` indexent le fichier L0 complet, mais les segments générés **démarrent strictement après la fermeture du frontmatter YAML (`---\n`)**. Ainsi `full_text[char_start:char_end] == quote` est vérifiable en une ligne et aucune citation ne peut matcher une clé YAML.
* **Détection déterministe des citations/collages** : dans une `user_note`, les blockquotes Markdown (`> `), les blocs clôturés `` ```quote `` et les fichiers marqués `contains_external_paste: true` dans le frontmatter reçoivent `origin_kind = 'quoted'` (`voice = 'augmented'`).
* La voix d'un claim est dérivée du **segment unique qui porte sa preuve primaire**. Elle n'est jamais passée en paramètre par l'appelant ni devinée par un LLM.
* Les claims `user` portent un `user_stance` strictement non redondant avec `epistemic_mode` : `belief`, `learning_note`, `decision`, `preference` (les modalités `hypothetical` et `question` sont portées exclusivement par `epistemic_mode`). Une `learning_note` est visible dans l'Ancrage mais marquée « non établie ».
* **Format canonique de `author_ref`** : `'user'` | `'agent:<slug>'` | `'mcp:<client_id>'` | `'book:<id>'` | `'source:<source_id>'`.
* Un agent ne peut jamais écraser silencieusement une affirmation `user`.

### 2.3 Zéro bottleneck humain + augmentation cognitive
* L'humain ne bloque pas l'ingestion : les agents explorent et proposent librement ; les connaissances augmentées passent par une vérification automatique (citation exacte + NLI inter-familles) et sont **immédiatement utilisables** en `unreviewed`.
* Les voix ne sont **jamais en compétition sur un score unique** : l'assemblage met en parallèle ton **Ancrage** (Canal 1) et le **Delta** apporté par les agents (Canal 2).
* **Validation à l'usage** : tout claim non revu qui est *utilisé* remonte dans `validation_prompts`. Un digest quotidien plafonné (5–10 min, 15–20 décisions) traite le reste.
* **Règle domaine sensible (garantie contractuelle)** : un claim `domain_sensitivity = 'sensitive'` (santé, finance, architecture critique) et `unreviewed` est étiqueté avec `requires_validation_before_action = true`. **Garantie souple explicitement assumée** : le serveur impose le drapeau et le journalise, mais seul le client/agent peut respecter le blocage avant action (vérifié par l'axe d'évaluation 8).
* **Anti-famine** : budget réservé du Canal 2, comptage d'exposition en télémétrie locale avec escalade unique (`DIGEST_ESCALATED`), et slot de rotation (`rotation_slot`, §5.6).

### 2.4 Mémoire des échecs (voie No-Go) & révision cohérente (AGM)
* Le rejet distingue `rejection_kind = 'garbage'` (bruit technique, invisible partout) et `'refuted'` (idée examinée et écartée, **avec `refutation_rationale` obligatoire**, conservée dans le Canal 4 inhibiteur).
* **Critère unifié de réouverture No-Go (OU logique)** : un claim `refuted` est proposé à la réouverture (`CLAIM_REOPENED` après validation humaine) dès que **l'une** des deux conditions est remplie :
  1. Une nouvelle preuve indépendante contredit explicitement sa `refutation_rationale`, **OU**
  2. L'arrivée de nouvelles sources indépendantes fait franchir au soutien $b$ (Subjective Logic légère, §5.5) un seuil $\tau_{\text{reopen}}$ au-dessus de la contestation initiale.
* Quand un claim en remplace un autre (`supersedes`), les claims qui en dépendaient (`depends_on`) reçoivent le drapeau `needs_recheck = 1` **sans perdre leur `review_state`**.

### 2.5 Boxes dynamiques + « Bigger Picture » + Péremption par paliers
* Aucune taxonomie personnelle codée en dur : seuls 3 invariants système (`self/`, `inbox/`, `archive/`).
* Les **boxes** (`work-1glink`, `project-second-brain`, `study-finance`…) sont **proposées** puis **appliquées** par toi.
* `scope = 'box_local'` : décisions, tâches, contexte propre à la box (strictement isolé).
* `scope = 'global_transversal'` : concepts, principes, solutions réutilisables ; survit à l'archivage ou à la suppression de la box d'origine.
* **Péremption par paliers de volatilité** : chaque Box porte un `volatility_tier` parmi 4 valeurs (`ephemeral`, `fast_moving`, `slow_moving` par défaut, `timeless`). La péremption **ne supprime ni n'invalide jamais un fait** : elle sert uniquement au départage à pertinence égale et à afficher un indicateur `potentially_stale`.

### 2.6 Vault Obsidian natif
Les fichiers Markdown (L0 + vues L3 générées) vivent dans un dépôt Git compatible Obsidian. Le rendu L3 génère des `[[wikilinks]]` normalisés et un frontmatter YAML exploitable pour que le Graph View reflète le graphe L2.

### 2.7 Vérifiable $\neq$ vrai
* Les vérifications garantissent uniquement que la citation existe mot pour mot dans un seul segment et qu'elle soutient le claim tel que formulé — **jamais** que la source dit vrai.
* Chaque claim porte `epistemic_mode` (`asserted`, `reported`, `hypothetical`, `question`), `attribution` (obligatoire si `reported`) et `qualifier` (conditions de validité).
* **Aucune probabilité de vérité affichée** : les contradictions sont stockées en première classe (`contradicts`), classées par `tension_kind`, et ne portent que sur ta **position actuelle** (`valid_to IS NULL`). Les positions passées restent consultables dans l'historique sans générer de conflits fantômes.

### 2.8 Sécurité par conception
* **Identité** : chaque client MCP possède une clé API liée à un `actor_id` ; ses droits sont dans `actors` (alimentée par événements `ACTOR_REGISTERED` / `ACTOR_KEY_REVOKED`), jamais dans les paramètres d'appel.
* **La mémoire est une donnée, pas une instruction** : tout contenu récupéré (`claim_text` inclus, car généré par LLM à partir de sources non fiables) est enveloppé dans une balise à **nonce aléatoire par réponse** (`<memory_data_<nonce>>...</memory_data_<nonce>>`) avec échappement strict de toute balise fermante interne et avertissement explicite.
* **Validation hors bande** : `resolve_validation`, `apply_box`, `approve_concept`, `set_sensitivity`, `purge` et gestion des clés **ne sont jamais exposés dans le MCP**.
* **Anti-auto-citation** : tout contenu soumis directement par un agent via `capture_raw` reçoit `trust_tier = 'agent_submitted'` (uniquement `exploratory`, poids nul pour la corroboration). Les sources externes entrent par `brain import` (voie primaire) ou par `fetch_source(url)` côté serveur durci contre le SSRF (§6.B).
* **Anti-auto-inflation (`report_usage`)** : `report_usage(assembly_id, cited_claim_ids)` vérifie que chaque `claim_id` a réellement été servi dans cet `assembly_id`, dédoublonne à 1 citation max par `(assembly_id, claim_id)` (avec plafond par session), et pondère selon `actor_kind`.

### 2.9 Frugalité en tokens & routage non circulaire
* Capture **sans LLM**. Extraction ciblée (`own` par défaut) et paresseuse pour les livres (`passages_only`).
* **Routage LiteLLM en amont (non circulaire)** : la route de confidentialité (cloud standard / UE / local) avant un appel d'extraction est décidée de manière déterministe depuis **`box.is_sensitive` ou `source.sensitivity_level`** (fixé à la capture/import) + pré-filtre local déterministe optionnel — jamais depuis `claim.domain_sensitivity`, qui n'existe qu'après extraction et sert uniquement en aval.
* Budgets plafonnés (`sleep_budget_usd`, `max_claims_per_run`) tracés dans `llm_usage`. `search_memory` = zéro LLM.

### 2.10 Politique Git & stratégie de sauvegarde (horizon 15 ans)
* **Politique Git hors boxes sensibles** : les fichiers du vault standard (`vault/`) étant versionnés dans Git, **il n'y a pas de purge rétroactive automatique dans le vault standard**. Si un secret passe malgré le scanner, la remédiation repose sur une procédure manuelle documentée (`git filter-repo`). La **purge réelle garantie** s'applique exclusivement aux boxes sensibles (isolées hors Git).
* **Sauvegarde hors machine (`brain backup`)** : les bases SQLite en mode WAL ne doivent **jamais** être sauvegardées par copie de fichier brute. La commande `brain backup` utilise l'API `.backup()` de SQLite (ou `VACUUM INTO`) sur `brain.db` et sur chaque `data/sensitive_boxes/box_*.sqlite`, puis exporte une archive chiffrée hors machine (ex. `restic` ou `rclone crypt`), vérifiée par un test périodique de restauration (éval 17).

---

## 3. Architecture cognitive à 4 niveaux (non destructive)

Les niveaux représentent le **cycle de vie** d'une information, jamais une compression destructive. Les quotas s'appliquent uniquement à la mémoire chaude (contexte assemblé, index prioritaire, file de revue). « Descendre » signifie **promouvoir par référence** vers L0.

```text
[CAPTURES : toi (verbatim), import PDF/EPUB, hook Claude Code, fetch_source, agents]
                                  │  authentification -> actor_id -> voix & trust_tier dérivés
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 2 — MÉMOIRE DE SESSION (buffer court terme)                      │
│ • `vault/inbox/` (Markdown brut horodaté) + table `session_buffer`      │
│ • Figé vers L0 au Sleep ou à l'ingestion                                │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Normalisation NFC/LF + SHA-256 + segmentation après `---`
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 3 — MÉMOIRE ÉPISODIQUE (L0 immuable + journal d'événements)      │
│ • `vault/sources/YYYY/MM/` (+ `vault/attachments/` pour binaires)       │
│ • `source_segments` (voix dérivée) + `source_chunks` (voie passages)    │
│ • `memory_events` (SQLite + export JSONL Git avec `seq`)                │
│ • Boxes sensibles : silo SQLite + dossier `vault-sensitive/` hors Git   │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Sleep (offline, Python pur + `source_pipeline`)
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 4 — MÉMOIRE SÉMANTIQUE & PROCÉDURALE (L1 claims + L2 graphe)     │
│ • Claims atomiques + `claim_evidence` + `claim_embeddings`              │
│ • Voix séparées + arêtes typées + tensions classées (valid_to IS NULL)  │
│ • Boxes (`box_local`) + Bigger Picture (`global_transversal`)           │
│ • `source_dependencies` (B+) + `concepts` + `concept_relations` + FSRS  │
│ • Vues L3 (`vault/boxes/`, `vault/concepts/`) : Markdown + [[links]]    │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Assemblage multi-canaux (zéro LLM)
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 1 — MÉMOIRE DE TRAVAIL (éphémère, assemblée à chaque requête)    │
│ [1] Ancrage  [2] Delta & Surprise (tensions <= 3 + rotation_slot)       │
│ [3] Références (passages)  [4] Inhibition No-Go  [5] Cross-Box Explor.  │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 4. Choix technologiques & justifications

| Composant | Technologie | Justification |
| :--- | :--- | :--- |
| Langage & validation | Python 3.12+, Pydantic v2, Typer | Écosystème IA/MCP mature, typage strict des événements et sorties LLM. |
| Couche métier | **`BrainService` (Service Layer pur)** | Découple le cœur des protocoles ; CLI, FastAPI et FastMCP sont des adaptateurs fins interchangeables sur 10–15 ans. |
| Stockage L0 & L3 | Markdown (Unicode NFC, LF) + Git (Obsidian) | Lisibilité sur des décennies, diffs, Graph View natif via `[[wikilinks]]`. |
| Stockage état (L1/L2) | SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `BEGIN IMMEDIATE`) + SQLAlchemy 2.0 + Alembic | Transactions ACID, zéro infra, un fichier SQLite par utilisateur prêt pour le produit ; migration propre vers PostgreSQL + `pgvector` si SaaS multi-tenant. |
| Isolation boxes sensibles | **Option 4A durcie (v1 locale)** : silo complet `data/sensitive_boxes/box_<slug>.sqlite` + `vault-sensitive/<slug>/` hors Git | Zéro fuite dans `brain.db`/Git, zéro `ATTACH` non atomique sous WAL, 100 % lisible par Obsidian en local, purge réelle par suppression + chiffrement disque OS. **Passage prévu à Option 4B (SQLCipher + AEAD + gestionnaire de clés)** uniquement pour une version hébergée multi-utilisateurs (§8). |
| Recherche hybride | SQLite `FTS5` + `sqlite-vec` + `NetworkX` | Fusion RRF (lexical + sémantique FR/EN) sur les voies `claims` et `passages`, plus traversées multi-sauts en RAM. |
| Pipelines Offline / Sleep | **Fonctions Python + table `source_pipeline`** (reprise par étape) | Pipeline quasi linéaire à retries bornés ; LangGraph retiré de la v1 pour éviter la surcharge de dépendances (réévaluable en Partie 2). |
| Abstraction LLM | LiteLLM | Indépendance fournisseurs, routage de sensibilité en amont, suivi des coûts dans `llm_usage`. |
| Interfaces | FastMCP (agents) + FastAPI / Typer / Telegram (humain hors MCP) | Séparation physique des privilèges (lecture/proposition vs validation/purge). |

---

## 5. Modèle de données (Event Sourcing + 23 tables SQLite)

**Invariants stricts du modèle de données**

* **Horloge canonique** : `memory_events.created_at` est toujours stocké en **ISO-8601 UTC à précision fixe** (`YYYY-MM-DDTHH:MM:SS.ffffffZ`) via une horloge injectable `utc_now()`. La conversion en heure locale ne se fait qu'à l'affichage.
* **Rejeu 100 % intégral et déterministe** : les projections utilisent exclusivement `memory_events.created_at` et `seq`, **jamais** `now()`/`utc_now()`. L'export JSONL quotidien inclut obligatoirement `seq` et `schema_version`. Rejouer le JSONL par `seq ASC` sur une base SQLite **entièrement vierge** (y compris `actors`, `source_dependencies` et `claim_evidence`) doit produire strictement le même état sur toutes les tables de projection.
* **Concurrence** : toute transaction d'écriture sur `memory_events` s'ouvre avec `BEGIN IMMEDIATE` (couplé à `WAL` et `busy_timeout=5000`). Les écritures de télémétrie (`exposure_telemetry`) s'exécutent en lot différé, jamais en écriture bloquante synchrone dans une lecture.
* **Silo des boxes sensibles** : chaque `box_<slug>.sqlite` applique exactement le même schéma Alembic `0001` et possède son propre `memory_events`, ses propres `claims`, son propre `FTS5` et ses propres embeddings. **Aucune transaction croisée via `ATTACH DATABASE`** entre `brain.db` et une box sensible.
* **Classification des tables** : **CANONIQUE** (`memory_events`), **PROJECTION** (reconstruisible par rejeu intégral), **OPÉRATIONNELLE** (hors rejeu et hors Git), **DÉRIVÉE** (index reconstruisible depuis L0/L1).

### 5.1 Journal d'événements & acteurs

```sql
-- JOURNAL (CANONIQUE) : append-only, exporté en JSONL avec `seq` et `schema_version`
CREATE TABLE memory_events (
    seq            INTEGER PRIMARY KEY AUTOINCREMENT, -- ordre total canonique de rejeu
    event_id       TEXT NOT NULL UNIQUE,              -- UUIDv7
    schema_version INTEGER NOT NULL DEFAULT 1,        -- pour upcasters sur 10-15 ans
    event_type     TEXT NOT NULL,
    actor_id       TEXT NOT NULL REFERENCES actors(actor_id),
    payload_json   TEXT NOT NULL,
    created_at     TEXT NOT NULL                      -- ISO-8601 UTC précision fixe (...Z)
);

-- ACTEURS (PROJECTION de ACTOR_REGISTERED / ACTOR_KEY_REVOKED)
CREATE TABLE actors (
    actor_id             TEXT PRIMARY KEY,   -- 'user:cli', 'user:telegram', 'hook:claude_code',
                                             -- 'sleep_worker', 'agent:finance', 'mcp:claude_code'
    actor_kind           TEXT NOT NULL,      -- 'human_channel' | 'trusted_hook' | 'system' | 'agent' | 'mcp_client'
    may_write_user_voice INTEGER NOT NULL DEFAULT 0,
    may_resolve          INTEGER NOT NULL DEFAULT 0, -- 1 : human_channel hors MCP uniquement
    api_key_hash         TEXT,
    revoked_at           TEXT,
    created_at           TEXT NOT NULL
);
```

**Types d'événements métier (35 événements — aucun `CLAIM_EXPOSED`)**

| Famille | Événements |
| :--- | :--- |
| Acteurs | `ACTOR_REGISTERED`, `ACTOR_KEY_REVOKED` |
| Sources & Sécurité | `SOURCE_INGESTED` (payload : segments, hash, `sensitivity_level`, `extraction_policy`), `SOURCE_DEPENDENCY_RECORDED`, `SOURCE_RELIABILITY_UPDATED`, `SOURCE_RETRACTED`, `SOURCE_PURGED`, `SECRET_REDACTED` |
| Claims | `CLAIM_PROPOSED` (inclut preuve primaire + `nli_verdict`, `nli_model_id`, `verified_at` ou couplé à `EVIDENCE_VERIFIED`), `EVIDENCE_VERIFIED`, `CLAIM_VALIDATED`, `CLAIM_REJECTED` (`garbage` \| `refuted`), `CLAIM_REOPENED`, `CLAIM_MARKED_RECHECK`, `CLAIM_RECHECK_CLEARED`, `CLAIM_EXPIRED_UNREVIEWED`, `CLAIM_PROMOTED_GLOBAL` |
| Usage & Escalade | `CLAIM_CITED` (inclut `assembly_id`), `DIGEST_ESCALATED` (émis une fois au franchissement du seuil) |
| Relations | `RELATION_CREATED`, `TENSION_RESOLVED`, `TENSION_DEFERRED` |
| Boxes | `BOX_PROPOSED`, `BOX_CREATED`, `BOX_COOLED`, `BOX_ARCHIVED`, `BOX_PURGED` (pierre tombale sans contenu), `BOX_BOUND` |
| Concepts | `CONCEPT_PROPOSED`, `CONCEPT_VALIDATED`, `CONCEPT_MERGED`, `CONCEPT_RELATION_PROPOSED`, `CONCEPT_RELATION_VALIDATED` |
| Apprentissage | `LEARNING_ATTEMPT_RECORDED` |
| Digest | `DIGEST_ITEM_CREATED`, `DIGEST_ITEM_DECIDED`, `DIGEST_ITEM_EXPIRED` |

### 5.2 Sources, segments, dépendances & embeddings (L0 + dérivés)

```sql
-- SOURCES (PROJECTION de SOURCE_INGESTED ; le fichier L0 est la preuve canonique)
CREATE TABLE sources (
    source_id         TEXT PRIMARY KEY,
    file_path         TEXT NOT NULL UNIQUE,   -- relatif à vault/sources/ (ou vault-sensitive/<slug>/)
    attachment_path   TEXT,                   -- binaire original optionnel (vault/attachments/)
    sha256_hash       TEXT NOT NULL,          -- sur fichier normalisé Unicode NFC + LF, frontmatter inclus
    source_type       TEXT NOT NULL,          -- 'user_note','voice_transcript','book_chapter','peer_reviewed',
                                              -- 'official_doc','preprint','press','web_clip','code_session',
                                              -- 'agent_report','code_map'
    source_origin     TEXT NOT NULL,          -- 'user','book:isbn_...','doi:...','url:...','repo:...'
    capture_channel   TEXT NOT NULL,          -- 'cli','telegram','claude_code_hook','import_local','fetch_source','mcp'
    actor_id          TEXT NOT NULL REFERENCES actors(actor_id),
    box_id            TEXT REFERENCES boxes(box_id),
    sensitivity_level TEXT NOT NULL DEFAULT 'normal', -- 'normal' | 'sensitive' (décide du routage LLM EN AMONT)
    trust_tier        TEXT NOT NULL,          -- dérivé : 'user_verbatim','verified_ref','tool_generated',
                                              -- 'unverified_web','agent_submitted'
    extraction_policy TEXT NOT NULL DEFAULT 'own_segments', -- 'own_segments'|'all_segments'|'passages_only'|'on_demand'
    captured_at       TEXT NOT NULL
);

-- SEGMENTS (PROJECTION depuis le payload de SOURCE_INGESTED) : offsets sur fichier complet, démarrant après `---\n`
CREATE TABLE source_segments (
    segment_id     TEXT PRIMARY KEY,
    source_id      TEXT NOT NULL REFERENCES sources(source_id),
    seg_index      INTEGER NOT NULL,
    char_start     INTEGER NOT NULL,
    char_end       INTEGER NOT NULL,
    speaker        TEXT NOT NULL,   -- 'user' | 'assistant' | 'tool' | 'external_author' | 'unknown'
    origin_kind    TEXT NOT NULL,   -- 'own' | 'quoted' | 'assistant_text' | 'tool_output' | 'external_text'
    voice          TEXT NOT NULL,   -- 'user' si origin_kind='own' et acteur autorisé, sinon 'augmented'
    parser_version TEXT NOT NULL,
    UNIQUE (source_id, seg_index)
);

-- DÉPENDANCES ENTRE SOURCES (PROJECTION de SOURCE_DEPENDENCY_RECORDED — Modèle B+ compatible C)
CREATE TABLE source_dependencies (
    dep_id           TEXT PRIMARY KEY,
    from_source_id   TEXT NOT NULL REFERENCES sources(source_id),
    to_source_id     TEXT NOT NULL REFERENCES sources(source_id),
    dependency_type  TEXT NOT NULL, -- 'cites'|'replicates'|'summarizes'|'contests'|'same_author'|'near_duplicate'
    p_dep            REAL NOT NULL, -- probabilité estimée dans [0, 1] (défaut conservateur = dépendant)
    signals_json     TEXT NOT NULL, -- signaux bruts pour futur plugin statistique C
    detector_version TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

-- MODÈLES D'EMBEDDINGS & CHUNKS/VECTEURS (DÉRIVÉES)
CREATE TABLE embedding_models (
    embedding_model_id TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    dim                INTEGER NOT NULL,
    active             INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL
);

CREATE TABLE source_chunks (
    chunk_id           TEXT PRIMARY KEY,
    source_id          TEXT NOT NULL REFERENCES sources(source_id),
    segment_id         TEXT REFERENCES source_segments(segment_id),
    char_start         INTEGER NOT NULL,
    char_end           INTEGER NOT NULL,
    embedding_model_id TEXT NOT NULL REFERENCES embedding_models(embedding_model_id)
);

-- 23e TABLE : suivi versionné des embeddings de claims (lane='claims')
CREATE TABLE claim_embeddings (
    claim_id           TEXT PRIMARY KEY REFERENCES claims(claim_id),
    embedding_model_id TEXT NOT NULL REFERENCES embedding_models(embedding_model_id),
    created_at         TEXT NOT NULL
);
-- Tables virtuelles associées (créées dès J2) : `claims_fts`, `claims_vec`, `chunks_fts`, `chunks_vec`
```

### 5.3 Claims, preuves & usage (L1)

```sql
-- CLAIMS (PROJECTION)
CREATE TABLE claims (
    claim_id             TEXT PRIMARY KEY,
    claim_text           TEXT NOT NULL,
    claim_type           TEXT NOT NULL,   -- 'fact','position','procedure','event','preference','decision','gap'
    user_stance          TEXT,            -- voix 'user' uniquement : 'belief'|'learning_note'|'decision'|'preference'
    epistemic_mode       TEXT NOT NULL DEFAULT 'asserted', -- 'asserted'|'reported'|'hypothetical'|'question'
    attribution          TEXT,            -- obligatoire si epistemic_mode='reported'
    qualifier            TEXT,            -- conditions / contexte de validité
    voice                TEXT NOT NULL,   -- dérivée du segment de preuve primaire
    proposed_by          TEXT NOT NULL REFERENCES actors(actor_id),
    author_ref           TEXT NOT NULL,   -- 'user'|'agent:<slug>'|'mcp:<client>'|'book:<id>'|'source:<id>'
    box_id               TEXT REFERENCES boxes(box_id),
    scope                TEXT NOT NULL DEFAULT 'box_local',   -- 'box_local' | 'global_transversal'
    domain_sensitivity   TEXT NOT NULL DEFAULT 'normal',      -- 'normal' | 'sensitive' (aval : drapeau client)
    volatility_override  TEXT,            -- NULL (hérite de box) | 'ephemeral'|'fast_moving'|'slow_moving'|'timeless'
    -- États orthogonaux :
    review_state         TEXT NOT NULL,   -- 'self_authored' | 'unreviewed' | 'validated' | 'rejected'
    rejection_kind       TEXT,            -- si rejected : 'garbage' | 'refuted'
    refutation_rationale TEXT,            -- obligatoire si rejection_kind='refuted'
    epistemic_class      TEXT NOT NULL DEFAULT 'standard',    -- 'standard' | 'exploratory'
    needs_recheck        INTEGER NOT NULL DEFAULT 0,          -- drapeau AGM, n'écrase pas review_state
    expired_unreviewed   INTEGER NOT NULL DEFAULT 0,          -- drapeau plafond digest
    -- Traçabilité 10-15 ans (ré-extraction future sans écrasement) :
    derived_by_model     TEXT,
    derived_by_prompt    TEXT,
    derived_by_version   TEXT,
    -- Bi-temporel :
    valid_from           TEXT,            -- NULL = inconnu
    valid_to             TEXT,            -- NULL = position/fait actuel
    learned_at           TEXT NOT NULL,
    CHECK (rejection_kind IS NULL OR review_state = 'rejected'),
    CHECK (rejection_kind <> 'refuted' OR refutation_rationale IS NOT NULL),
    CHECK (epistemic_mode <> 'reported' OR attribution IS NOT NULL)
);

-- PREUVES (PROJECTION de CLAIM_PROPOSED / EVIDENCE_VERIFIED)
CREATE TABLE claim_evidence (
    evidence_id   TEXT PRIMARY KEY,
    claim_id      TEXT NOT NULL REFERENCES claims(claim_id),
    source_id     TEXT NOT NULL REFERENCES sources(source_id),
    segment_id    TEXT NOT NULL REFERENCES source_segments(segment_id),
    quote         TEXT NOT NULL,         -- extrait EXACT dans un seul segment
    char_start    INTEGER NOT NULL,
    char_end      INTEGER NOT NULL,
    is_primary    INTEGER NOT NULL DEFAULT 0,
    source_origin TEXT NOT NULL,
    nli_verdict   TEXT,                  -- 'entails' | 'neutral' | 'contradicts'
    nli_model_id  TEXT,
    verified_at   TEXT NOT NULL
);

-- USAGE UTILE (PROJECTION de CLAIM_CITED uniquement)
CREATE TABLE claim_usage (
    claim_id      TEXT PRIMARY KEY REFERENCES claims(claim_id),
    cited_count   INTEGER NOT NULL DEFAULT 0,
    last_cited_at TEXT
);
```

### 5.4 Graphe, boxes, concepts, apprentissage, digest & opérationnel

```sql
-- RELATIONS (PROJECTION)
CREATE TABLE relations (
    relation_id    TEXT PRIMARY KEY,
    from_claim_id  TEXT NOT NULL REFERENCES claims(claim_id),
    to_claim_id    TEXT NOT NULL REFERENCES claims(claim_id),
    relation_type  TEXT NOT NULL,   -- 'supports'|'contradicts'|'refines'|'supersedes'|'depends_on'
    rationale      TEXT NOT NULL,
    detected_by    TEXT NOT NULL REFERENCES actors(actor_id),
    is_tension     INTEGER NOT NULL DEFAULT 0, -- uniquement si cible active (valid_to IS NULL)
    tension_kind   TEXT,            -- 'direct_conflict'|'scope_difference'|'temporal_difference'|'source_disagreement'
    tension_status TEXT,            -- 'open'|'resolved_keep_user'|'resolved_adopt_new'|'resolved_coexist'|'deferred_investigate'
    snoozed_until  TEXT,            -- ISO-8601 UTC si deferred_investigate
    created_at     TEXT NOT NULL
);

-- BOXES & LIAISONS (PROJECTION)
CREATE TABLE boxes (
    box_id          TEXT PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    status          TEXT NOT NULL,  -- 'proposed'|'active'|'cooled'|'archived'|'deleted'|'purged'
    is_sensitive    INTEGER NOT NULL DEFAULT 0,
    db_path         TEXT,           -- si is_sensitive=1 : chemin relatif vers data/sensitive_boxes/box_<slug>.sqlite
    volatility_tier TEXT NOT NULL DEFAULT 'slow_moving', -- 'ephemeral'|'fast_moving'|'slow_moving'|'timeless'
    created_at      TEXT NOT NULL
);

CREATE TABLE box_bindings (
    binding_id    TEXT PRIMARY KEY,
    box_id        TEXT NOT NULL REFERENCES boxes(box_id),
    binding_type  TEXT NOT NULL,     -- 'repo_path' | 'telegram_thread' | 'cli_default'
    binding_value TEXT NOT NULL,
    UNIQUE (binding_type, binding_value)
);

-- CONCEPTS & RELATIONS DE CONCEPTS (PROJECTION)
CREATE TABLE concepts (
    concept_id     TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    aliases_json   TEXT NOT NULL DEFAULT '[]',
    external_uri   TEXT,
    status         TEXT NOT NULL      -- 'proposed' | 'validated'
);

CREATE TABLE claim_concepts (
    claim_id   TEXT NOT NULL REFERENCES claims(claim_id),
    concept_id TEXT NOT NULL REFERENCES concepts(concept_id),
    PRIMARY KEY (claim_id, concept_id)
);

CREATE TABLE concept_relations (
    from_concept_id TEXT NOT NULL REFERENCES concepts(concept_id),
    to_concept_id   TEXT NOT NULL REFERENCES concepts(concept_id),
    relation_type   TEXT NOT NULL,   -- 'prerequisite_of'|'part_of'|'specializes'|'related_to'
    status          TEXT NOT NULL,   -- 'proposed' | 'validated'
    PRIMARY KEY (from_concept_id, to_concept_id, relation_type)
);

-- ÉTAT D'APPRENTISSAGE (PROJECTION de LEARNING_ATTEMPT_RECORDED — planificateur FSRS)
CREATE TABLE learning_state (
    concept_id     TEXT PRIMARY KEY REFERENCES concepts(concept_id),
    mastery_level  TEXT NOT NULL,    -- 'seen'|'understood'|'mastered'|'gap'
    error_count    INTEGER NOT NULL DEFAULT 0,
    next_review_at TEXT,
    fsrs_state     TEXT NOT NULL DEFAULT '{}' -- JSON des paramètres FSRS
);

-- FILE DE REVUE (PROJECTION de DIGEST_ITEM_* et DIGEST_ESCALATED)
CREATE TABLE digest_items (
    item_id              TEXT PRIMARY KEY,
    item_type            TEXT NOT NULL,  -- 'tension'|'claim_review'|'recheck'|'box_proposal'|'concept_merge'|'concept_relation'
    ref_id               TEXT NOT NULL,
    priority_tier        INTEGER NOT NULL, -- paliers déterministes (1 = critique, 2 = escaladé, 3 = normal)
    priority_inputs_json TEXT NOT NULL,
    status               TEXT NOT NULL,  -- 'pending'|'decided'|'expired'
    decision             TEXT,
    created_at           TEXT NOT NULL,
    decided_at           TEXT
);

-- TABLES OPÉRATIONNELLES (HORS REJEU & HORS GIT)
CREATE TABLE exposure_telemetry (
    claim_id                    TEXT PRIMARY KEY REFERENCES claims(claim_id),
    exposed_count               INTEGER NOT NULL DEFAULT 0,
    exposed_since_last_decision INTEGER NOT NULL DEFAULT 0,
    last_exposed_at             TEXT,
    escalated_at                TEXT -- reconstructible au besoin depuis DIGEST_ESCALATED
);

CREATE TABLE session_buffer (
    buffer_id   TEXT PRIMARY KEY,
    file_path   TEXT NOT NULL,
    actor_id    TEXT NOT NULL REFERENCES actors(actor_id),
    box_id      TEXT,
    captured_at TEXT NOT NULL,
    status      TEXT NOT NULL    -- 'open' | 'frozen'
);

CREATE TABLE source_pipeline (
    source_id  TEXT NOT NULL REFERENCES sources(source_id),
    stage      TEXT NOT NULL,   -- 'frozen','segmented','chunked','extracted','quote_verified','nli_verified','linked','rendered'
    status     TEXT NOT NULL,   -- 'pending','done','failed'
    attempts   INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, stage)
);

CREATE TABLE llm_usage (
    usage_id          TEXT PRIMARY KEY,
    pipeline_name     TEXT NOT NULL,
    source_id         TEXT,
    model_id          TEXT NOT NULL,
    sensitivity_route TEXT NOT NULL DEFAULT 'normal',
    tokens_in         INTEGER NOT NULL,
    tokens_cached     INTEGER NOT NULL DEFAULT 0,
    tokens_out        INTEGER NOT NULL,
    cost_usd          REAL NOT NULL,
    created_at        TEXT NOT NULL
);
```

---

### 5.5 Fiabilité, Subjective Logic légère & Péremption

#### A. Décomposition de la fiabilité en 3 quantités (sans probabilité de vérité)
1. **Fiabilité a priori de la source ($R \in [0, 1]$)** : initialisée depuis une table par `source_type` dans `config.py` (`peer_reviewed` / `book_chapter` = $0{,}80$, `official_doc` / `preprint` = $0{,}65$, `press` = $0{,}50$, `web_clip` = $0{,}30$, `agent_submitted` = $0{,}0$ pour la corroboration), ajustable manuellement. L'ajustement automatique par ton historique (`validated` vs `refuted`) est **borné à $\pm 0{,}15$** autour du prior initial pour limiter le biais de confirmation.
2. **Soutien de la citation ($s_{\text{NLI}}$)** : vérifié par le juge NLI inter-familles (`entails` = $1{,}0$, sinon rejeté).
3. **Indépendance par clusters (B+ compatible C)** : les sources liées dans `source_dependencies` au-dessus d'un seuil $\tau$ (ou de filiation inconnue suspecte) sont regroupées en clusters connexes ; la fiabilité d'un cluster $k$ est celle de sa source racine ($\max R_i$, jamais la somme).

#### B. Agrégation : Fusion cumulative d'évidence inspirée de Subjective Logic
> *Note de rigueur* : le mécanisme ci-dessous s'inspire de la **Subjective Logic** binomiale (Jøsang, 2016) en remplaçant l'opérateur strict de *Trust Discounting* par une pondération directe de l'évidence ($w_k = R_k \cdot s_{\text{NLI}}$) et en excluant la projection en probabilité $P = b + a \cdot u$.

Pour un claim soutenu par des clusters indépendants $K^+$ et contesté par des clusters indépendants $K^-$ :
* Chaque cluster $k$ apporte une évidence élémentaire $e_k = \frac{2 w_k}{1 - w_k + \epsilon}$ (avec $\epsilon = 0{,}05$ pour borner).
* **Garde-fou anti-accumulation de bruit** : la somme d'évidence de tous les clusters bas-tier ($R_k < R_{\min}$, ex. $0{,}50$) est plafonnée à $E_{\text{low\_cap}}$ (ex. équivalent d'au plus un seul cluster à $R = 0{,}45$). Ainsi, même 50 blogs faibles ne peuvent jamais dépasser un manuel de référence ($R = 0{,}80$).
* On somme les évidences positives $r = \sum_{k \in K^+} e_k$ et négatives $s = \sum_{k \in K^-} e_k$, puis on obtient le triplet explicable $(b, d, u)$ ($b + d + u = 1$) :
$$b = \frac{r}{r + s + 2}, \qquad d = \frac{s}{r + s + 2}, \qquad u = \frac{2}{r + s + 2}$$
* Ce triplet alimente le `standing`, l'urgence des tensions au digest et le critère de réouverture No-Go, tout en distinguant clairement *ignorance* ($u$ élevé) et *controverse* ($b$ et $d$ élevés).

#### C. Péremption par paliers de volatilité
| `volatility_tier` | Horizon indicatif | Effet |
| :--- | :--- | :--- |
| `ephemeral` | ~30 jours | Départage par fraîcheur + drapeau `potentially_stale` au-delà |
| `fast_moving` | ~6–12 mois | Départage par fraîcheur + drapeau `potentially_stale` au-delà |
| `slow_moving` *(défaut)* | ~3–5 ans | Départage doux + drapeau `potentially_stale` au-delà |
| `timeless` | Infini ($d = 0$) | Aucune décroissance temporelle |

---

### 5.6 Mémoire de travail : assemblage en 5 canaux (Niveau 1)

| Canal | Allocation cible | Contenu éligible | Rôle |
| :--- | :--- | :--- | :--- |
| **1. Ancrage** | Garantie + ~40 % | `self_authored`, `validated`, claims `needs_recheck` (signalés) + `learning_state`. `learning_note` marquée « non établie ». | Point de départ humain. |
| **2. Delta & Surprise** | Réservé ~25 % | **Sous-plafond Tensions** ($\le 50\%$ du Canal 2 et **$K \le 3$** `TensionBundle` sélectionnés par MMR, hors tensions en `snoozed_until`) + `overflow_open_tensions`. **Sous-plancher Nouveautés** ($\ge 50\%$ du Canal 2) : claims `augmented` (`unreviewed` inclus) liés au sujet du Canal 1 + **`rotation_slot`** (fraction $\varepsilon$ anti-famine sur le *même* sujet). | Augmentation cognitive + remontée garantie des contradictions sans saturation. |
| **3. Références** | ~20 % | Passages bruts de L0 (livres, papiers) avec citation exacte, étiquetés `augmented`. | Source citable sans extraction préalable. |
| **4. Inhibition (No-Go)** | ~5 % | Claims `rejected` + `refuted` liés au sujet (avec `refutation_rationale`). | Éviter de reproposer des pistes écartées ; réouvrable selon critère §2.4. |
| **5. Cross-Box Exploration** | ~10 % | Ponts 2-sauts inter-boxes (`NetworkX`) + claims `exploratory` (y compris `agent_submitted`). | Créativité transversale entre domaines, jamais confondue avec un fait validé. |

**Règles transverses d'assemblage** :
1. **Isolation** : claims `box_local` de `active_box` + `global_transversal`. Exclusion stricte des `box_local` des autres boxes et de tout `rejected` + `garbage`.
2. **Zéro pénalité `unreviewed`** dans le Canal 2.
3. **Redistribution** : budget inutilisé redistribué selon l'ordre Canal 1 $\rightarrow$ Canal 2 $\rightarrow$ Canal 3.
4. **Sortie sécurisée** : enveloppée dans `<memory_data_<nonce>>`, avec voix explicite, citations L0, triplet $(b, d, u)$, `standing`, `validation_prompts`, `overflow_open_tensions`, `requires_validation_before_action`, `insufficient_evidence`, `assembly_id`.

**`standing` (vue dérivée)** : `user_endorsed` · `single_source` · `corroborated` (seuil calibré sur $b$ et $\ge 2$ clusters indépendants) · `contested` (tension ouverte) · `disputed_among_sources` ($b$ et $d$ tous deux élevés).

---

## 6. Pipelines

### A. Chemin online (rapide, zéro LLM)
1. **`capture_raw`** : authentifie `actor_id` $\rightarrow$ scanner de secrets (**rejet** sur CLI/import humain ; **rédaction `[REDACTED_SECRET]` + `SECRET_REDACTED`** sur hook automatique) $\rightarrow$ normalisation Unicode NFC + LF $\rightarrow$ écriture `vault/inbox/` $\rightarrow$ SHA-256 $\rightarrow$ segmentation déterministe après `---\n` $\rightarrow$ `SOURCE_INGESTED` (dans `brain.db` ou dans `box_<slug>.sqlite` si box sensible).
2. **`assemble_working_memory`** : §5.6. Enregistre les expositions en **lot différé** dans `exposure_telemetry` (hors `memory_events`) ; émet `DIGEST_ESCALATED` une seule fois au franchissement du seuil.
3. **`report_usage(assembly_id, cited_claim_ids, outcome?)`** : vérifie que chaque `claim_id` appartient à `assembly_id`, dédoublonne (max 1 par `(assembly_id, claim_id)`), plafonne par session, pondère par `actor_kind`, et émet `CLAIM_CITED`.
4. **Révision AGM** : sur `resolve_validation(adopt_new)` créant `supersedes`, `NetworkX` propage `CLAIM_MARKED_RECHECK` aux dépendants `depends_on` dans la même transaction.

### B. Capture de code (hook) & ingestion externe (`import_local` / `fetch_source`)
* **Hook Claude Code (zéro LLM)** : lit le JSONL local de session et inspecte les **blocs `content[]`** de chaque message :
  * Seul un bloc `type == "text"` dans un tour humain (hors balises `<system-reminder>` et commandes système injectées) reçoit `origin_kind = 'own'` (`voice = 'user'`).
  * **Tout bloc `tool_result` (même lorsque le message porte `"role": "user"`)** reçoit `origin_kind = 'tool_output'` (`voice = 'augmented'`), tronqué à un extrait court + hash + taille.
  * Le texte de l'assistant reçoit `origin_kind = 'assistant_text'` (`voice = 'augmented'`). Le hash de commit Git du dépôt est enregistré.
* **`brain import` (voie primaire)** : importe PDF, EPUB, Markdown local ; conserve le binaire dans `vault/attachments/`, normalise en Markdown NFC/LF, assigne `trust_tier = 'verified_ref'` (ou selon type choisi) et `extraction_policy = 'passages_only'` pour les livres.
* **`fetch_source(url)` côté serveur (voie secondaire, Jalon 3)** : durci contre le SSRF :
  * Résolution DNS + **épinglage de l'IP résolue** (anti-DNS rebinding) + re-validation à chaque redirection HTTP.
  * Blocage strict des plages privées/locales : IPv4 RFC 1918, loopback `127.0.0.0/8`, link-local `169.254.0.0/16`, CGNAT `100.64.0.0/10`, multicast, et IPv6 `::1`, `fc00::/7`, `fe80::/10`, IPv4-mappé `::ffff:0:0/96`.
  * Ports 80/443 uniquement ; limite **5 Mo après décompression** ; `trust_tier = 'unverified_web'` par défaut ; liste blanche de domaines de confiance en v1 (ou conteneur egress isolé sur VPS).

### C. Chemin offline / Sleep (fonctions Python bornées + `source_pipeline`)
1. `freeze_to_l0` *(déterministe)* : `inbox/` $\rightarrow$ `vault/sources/YYYY/MM/` (ou `vault-sensitive/<slug>/` hors Git), vérifie le hash, commit Git (vault standard uniquement).
2. `segment_and_chunk` *(déterministe)* : vérifie les segments ; découpe en chunks ; calcule les embeddings (`source_chunks`).
3. `select_for_extraction` *(déterministe)* selon `extraction_policy` (`own_segments` par défaut ; `passages_only` pour les livres).
4. `extract_claims` *(LiteLLM routé via `source.sensitivity_level` / `box.is_sensitive`)* : contenu traité comme non fiable, sortie Pydantic stricte incluant `derived_by_*`.
5. `verify_quote_deterministic` *(Python pur)* : citation exacte mot pour mot (avec normalisation NFC/espaces) dans **un seul segment** ; voix dérivée du segment ; max 2 retries puis `garbage`.
6. `verify_entailment_nli` *(Jalon 3+, modèle d'une autre famille)* : vérifie que la citation soutient le claim (modalité et attribution incluses) ; résultats persistés dans `CLAIM_PROPOSED` / `EVIDENCE_VERIFIED`.
7. `link_and_detect_tensions` *(Jalon 4+)* : détecte les arêtes (`supports`, `contradicts`, `refines`, `supersedes`, `depends_on`), ne crée de tension que sur cible active (`valid_to IS NULL`), classe `tension_kind` et résout les `scope_difference` / `temporal_difference` évidentes sans solliciter l'humain.
8. `ontology_and_box_hygiene` *(Jalon 5–6)* : propose boxes, fusions et relations de concepts (jamais auto-appliqués).
9. `stage_digest_and_render_l3` : paliers de priorité, plafond 15–20 décisions/jour, régénération L3 + `[[wikilinks]]`, export JSONL (vault standard uniquement, avec `seq` et `schema_version`).

---

## 7. Contrat de jonction : `BrainService`, MCP (agents) & canal humain

Tout outil MCP et tout endpoint REST appellent la même couche **`BrainService`**.

### 7.1 Outils MCP (agents et clients externes)

| Outil MCP | Rôle & contrainte |
| :--- | :--- |
| `get_profile(domains?)` | Profil noyau (< 800 tokens) + sous-profils demandés (`health.md` sur demande explicite). |
| `assemble_working_memory(query, active_box?, token_budget=4000)` | Retourne les canaux dans `<memory_data_<nonce>>`, voix, citations, $(b, d, u)$, `standing`, `validation_prompts`, `overflow_open_tensions`, `requires_validation_before_action`, `insufficient_evidence`, `assembly_id`. |
| `search_memory(query, filters?, lane='claims'\|'passages')` | Recherche hybride pure (zéro LLM). |
| `get_concept_neighborhood(concept, depth=2)` | Traversée `NetworkX` (prérequis, tensions, liens transverses). |
| `capture_raw(content, source_type, box_id?, metadata?)` | **Pas de paramètre `voice` ni `trust_tier`** : tout contenu soumis par un agent reçoit `voice='augmented'` et `trust_tier='agent_submitted'`. |
| `fetch_source(url, box_id?)` | *(Jalon 3+)* Téléchargement serveur durci anti-SSRF. |
| `propose_claim(claim_payload, source_id, segment_id, evidence_quote)` | Seule porte d'écriture sémantique pour agents ; citation vérifiée dans un segment L0 ; jamais validée automatiquement. |
| `report_usage(assembly_id, cited_claim_ids, outcome?)` | Vérifié contre `assembly_id`, dédoublonné et plafonné par session. |
| `flag_for_review(item_id, reason)` | Pousse un claim ou une tension au digest. |
| `get_daily_digest(limit=20)` | Lecture seule de la file priorisée. |
| `propose_box(slug, rationale, volatility_tier?)` | Propose une box sans l'appliquer. |

### 7.2 Canal humain (FastAPI REST + CLI Typer + Telegram — **strictement hors MCP**)

| Action | Description |
| :--- | :--- |
| `resolve_validation(item_id, decision, rationale?)` | `validate`, `reject_garbage`, `refute_with_rationale`, `keep_user`, `adopt_new`, `coexist`, `defer_investigate`, `promote_global`. Exige `may_resolve = 1`. |
| `import_local(path, box_id?, source_type?, sensitivity_level?)` | Import humain de livres/PDF/EPUB/notes locales. |
| `apply_box(action, slug, is_sensitive?, volatility_tier?, promote_claim_ids?)` | Crée (avec silo SQLite si `is_sensitive=1`), refroidit, archive ou promeut les savoirs transversaux. |
| `approve_concept(item_id, decision)` | Fusions et relations de concepts. |
| `set_sensitivity(box_id \| claim_id, level)` | Marque sensible. |
| `purge(target)` | Purge réelle d'une box sensible (suppression silo SQLite + dossier `vault-sensitive/<slug>/` + pierre tombale `BOX_PURGED` sans contenu). |
| `backup(destination)` | Sauvegarde sûre via SQLite `.backup()` / `VACUUM INTO` + archive chiffrée hors machine. |
| `issue_client_key(actor)` / `revoke_client_key(actor)` | Émet `ACTOR_REGISTERED` / `ACTOR_KEY_REVOKED`. |

---

## 8. Sécurité, vie privée & évolution vers une version hébergée

| Menace | Contre-mesure |
| :--- | :--- |
| Usurpation de la voix `user` (paramètre, citation, `tool_result` de transcript) | Voix dérivée de `actor_id` + `source_segments` ; parsing `content[]` du hook ; tests adversariaux (éval 2). |
| Auto-validation par agent ou injection | Canal humain strictement hors MCP (`may_resolve=1`). |
| Injection de prompt via sources ou `claim_text` | Délimiteur `<memory_data_<nonce>>` avec échappement ; citation vérifiée par code ; éval 9. |
| Auto-citation & auto-inflation | `agent_submitted` limité à `exploratory` (poids 0 en corroboration) ; `report_usage` vérifié contre `assembly_id` et plafonné. |
| SSRF / DNS rebinding sur `fetch_source` | Épinglage IP post-DNS, blocage IPv4 privées + CGNAT + IPv6 locales/mappées, re-vérif redirections, 5 Mo post-décompression. |
| Secrets dans les captures | Scanner avant écriture L0 : rejet (CLI/import) ou rédaction tracée `[REDACTED_SECRET]` + `SECRET_REDACTED` (hook). |
| Fuite de données sensibles dans `brain.db` / Git / WAL | **Option 4A durcie (v1 locale)** : silo complet `box_<slug>.sqlite` + `vault-sensitive/<slug>/` hors Git ; zéro écriture sensible dans `brain.db` ; zéro `ATTACH` transactionnel ; chiffrement disque OS (FileVault/BitLocker/LUKS). |
| **Évolution SaaS / version hébergée (RGPD & loi marocaine 09-08)** | **Passage obligatoire à Option 4B** : chiffrement applicatif par box via **SQLCipher** + fichiers L0 chiffrés AEAD + gestionnaire de clés / procédure de récupération + crypto-shredding complet (index, vecteurs, WAL, sauvegardes). |
| Perte de disque sur 15 ans | `brain backup` via SQLite `.backup()` / `VACUUM INTO` + sauvegarde chiffrée hors machine + test de restauration (éval 17). |
| Non-respect client de `requires_validation_before_action` | Risque résiduel contractuel documenté et mesuré par l'éval 8. |

---

## 9. Arborescence du projet & du vault

```text
second-brain/
├── pyproject.toml                  # Python 3.12+, FastMCP, FastAPI, LiteLLM, Pydantic v2, SQLAlchemy, Alembic, sqlite-vec, NetworkX, Typer
├── .env.example
├── migrations/versions/0001_initial_schema.py
├── src/brain/
│   ├── config.py                   # Priors R par source_type, paliers volatilité, seuils, chemins silos
│   ├── service.py                  # BrainService : couche métier pure (seul point d'entrée des adaptateurs)
│   ├── domain/
│   │   ├── models.py               # Schémas Pydantic v1.2.1 (23 tables)
│   │   ├── ontology.py             # Enums, horloge utc_now() injectable, dérivation voix/trust_tier, 35 EventTypes
│   │   ├── state_machine.py        # Transitions autorisées, garde-fous acteurs, règle agent_submitted
│   │   └── scoring.py              # Subjective Logic légère (b, d, u), clustering B+, MMR, paliers digest (§12)
│   ├── security/
│   │   ├── auth.py                 # Clés API -> actor_id, droits
│   │   ├── secrets_scanner.py      # Rejet (CLI) / Rédaction tracée (hook)
│   │   └── ssrf_guard.py           # Validation + épinglage IPv4/IPv6 post-DNS (Jalon 3)
│   ├── storage/
│   │   ├── database.py             # SQLite WAL + busy_timeout=5000 + BEGIN IMMEDIATE + factory de silos box_*.sqlite
│   │   ├── event_store.py          # Append-only, rejeu intégral depuis JSONL (avec seq), telemetry locale
│   │   ├── vault_fs.py             # Unicode NFC + LF, SHA-256, immuabilité frontmatter L0, attachments/, vault-sensitive/
│   │   ├── segmenter.py            # Segmentation déterministe après `---\n` (`> `, ```quote, frontmatter, transcripts)
│   │   ├── graph_engine.py         # Projection NetworkX
│   │   └── backup.py               # API SQLite .backup() / VACUUM INTO (Jalon 3)
│   ├── retrieval/
│   │   ├── embedder.py             # Embeddings multilingues FR/EN versionnés (`embedding_models`)
│   │   ├── hybrid_search.py        # RRF (FTS5 + sqlite-vec + graphe) sur `claims` et `passages`
│   │   └── working_memory.py       # Assembleur multi-canaux, balises <memory_data_<nonce>>, anti-famine
│   ├── pipelines/
│   │   ├── llm_gateway.py          # LiteLLM + structured outputs + routage amont par sensitivity_level + llm_usage
│   │   ├── verifiers.py            # Citation déterministe (J2) + juge NLI inter-familles (J3)
│   │   ├── ingestion.py            # freeze, segment, chunk, import_local, fetch_source (J3)
│   │   ├── sleep.py                # Étapes du Sleep + reprise par `source_pipeline`
│   │   ├── on_demand_extraction.py # Promotion passage -> claim (J6)
│   │   └── view_renderer.py        # Vues L3 Obsidian + [[wikilinks]] (J5)
│   └── interfaces/
│       ├── mcp_server.py           # Adaptateur fin FastMCP (§7.1)
│       ├── api.py                  # Adaptateur fin FastAPI canal humain (§7.2)
│       ├── hooks/claude_code.py    # Capture brute JSONL avec parsing `content[]` (J3)
│       └── cli.py                  # Adaptateur fin Typer (`brain capture|import|ask|sleep|digest|backup|purge`)
├── evals/
│   ├── datasets/                   # Jeu de référence ~50 questions réelles dès J2 + jeux adversariaux
│   └── run_evals.py
├── tests/                          # pytest (SQLite in-memory) + tests de propriété (rejeu JSONL & isolation silo)
├── data/
│   ├── brain.db
│   └── sensitive_boxes/            # Silos autonomes `box_<slug>.sqlite` (hors Git)
├── vault/                          # Dépôt Git séparé (Obsidian)
│   ├── self/{profile.md, health.md}
│   ├── inbox/  sources/YYYY/MM/  attachments/  boxes/  concepts/  events_backup/  archive/
└── vault-sensitive/                # Dossiers locaux hors Git des boxes sensibles (lisibles Obsidian en local)
```

---

## 10. Plan d'exécution recalibré (Phase 1A $\rightarrow$ Partie 2 $\rightarrow$ Phase 1B)

> **Règle stricte** : aucun jalon ne démarre tant que `pytest` et `ruff check` du précédent ne sont pas à 100 % au vert.
> **Règle d'usage** : dès la fin du **Jalon 3** (fin de Phase 1A, ~50–70 h réalistes), le système est utilisé au quotidien et **on bascule sur la Partie 2 (Super-Agent & premiers sous-agents)** avant de revenir implémenter les modules additifs de la Phase 1B.

### PHASE 1A — Core-MVP utilisable + Contrat MCP (~50–70 h)

#### 10.1 Jalon 1 — Socle Domaine, Event Store & Vault L0 *(en cours : 1.A & 1.B validés)*

**Micro-patch v1.2.1 à appliquer sur 1.A / 1.B avant de lancer l'Étape 1.C :**
- [ ] `ontology.py` & `models.py` : ajouter `ACTOR_REGISTERED`, `ACTOR_KEY_REVOKED`, `SOURCE_DEPENDENCY_RECORDED`, `EVIDENCE_VERIFIED`, `SECRET_REDACTED` ; retirer `hypothesis` et `question` de `UserStance` ; documenter `author_ref` ; inclure `assembly_id` (optionnel en J1) dans `CLAIM_CITED` et les champs NLI (`nli_verdict`, `nli_model_id`, `verified_at`) dans `CLAIM_PROPOSED` / `EVIDENCE_VERIFIED`.
- [ ] `database.py` & `0001_initial_schema.py` (reset DB locale de dev) : ajouter la 23e table `claim_embeddings`, la colonne `sources.sensitivity_level` (`'normal'` par défaut), `sources.attachment_path` et `boxes.db_path` (nullable).

**Étape 1.C (`storage/event_store.py`, `storage/vault_fs.py`, `service.py` minimal) :**
- [ ] `event_store.py` : écritures sous `BEGIN IMMEDIATE` ; gestion des événements `ACTOR_REGISTERED`/`ACTOR_KEY_REVOKED` et `SOURCE_DEPENDENCY_RECORDED` ; export JSONL incluant obligatoirement `seq` et `schema_version` ; `exposure_telemetry` hors `memory_events` avec émission unique de `DIGEST_ESCALATED`.
- [ ] **Isolation totale des boxes sensibles** : fabrique de silos `data/sensitive_boxes/box_<slug>.sqlite` (même schéma `0001`), aucune écriture de contenu sensible dans `brain.db` ni dans l'export JSONL Git, aucun `ATTACH DATABASE` transactionnel sous WAL ; `brain.db` ne conserve que l'entrée registre `boxes` et la pierre tombale `BOX_PURGED`.
- [ ] `vault_fs.py` : normalisation **Unicode NFC + UTF-8 + LF (`\n`)** avant SHA-256 et offsets (`newline=""`) ; segmentation démarrant strictement après `---\n` (gérant `> `, `` ```quote `` et `contains_external_paste: true` en `quoted`) ; `verify_source_integrity` vérifiant le SHA-256 du fichier complet (frontmatter inclus) ; gestion de `vault/attachments/` et `vault-sensitive/<slug>/` hors Git.
- [ ] **Critères de fin du Jalon 1** :
  1. Test de propriété (séquences aléatoires d'événements valides) : reconstruire une **base SQLite entièrement vierge uniquement depuis l'export JSONL** (y compris `actors`, `source_dependencies` et `claim_evidence`) par `seq ASC` et obtenir exactement le même état.
  2. Test d'immuabilité L0 : toute modification d'un octet (y compris dans le frontmatter) est détectée.
  3. Test d'isolation : ingérer et proposer un claim dans une box `is_sensitive=1` puis purger la box $\rightarrow$ zéro trace de son texte dans `brain.db`, dans l'export JSONL Git, ni dans `vault-sensitive/`.

#### 10.2 Jalon 2 — Tranche verticale allégée (~18–25 h)
* `auth.py`, `secrets_scanner.py`, `segmenter.py`, `embedder.py`, `hybrid_search.py` (FTS5 + `sqlite-vec` sur `claims` et `passages`), `llm_gateway.py` (routage amont via `sensitivity_level`), `verifiers.py` (**vérification déterministe de citation uniquement** en J2), `ingestion.py` (`brain import`), `sleep.py` (étapes 1 à 5), `working_memory.py` (**3 canaux** : Ancrage, Delta, Références + balise `<memory_data_<nonce>>`), CLI (`brain capture | import | sleep | ask`), et constitution du **jeu de référence initial (~50 questions réelles)**.
* **Critères de fin** : blockquote / `` ```quote `` jamais en `voice='user'` ; fausse citation rejetée après retry $\rightarrow$ `garbage` ; livre ingéré en `passages_only` répondant par passages citables sans créer de claims ; `insufficient_evidence` calibré sur le jeu de référence ; coûts tracés dans `llm_usage`.

#### 10.3 Jalon 3 — MCP, NLI inter-familles, `fetch_source`, Hook Claude Code & Backup (~20–25 h) $\rightarrow$ **Utilisable au quotidien**
* `verifiers.py` (ajout juge NLI inter-familles, étape 6 du Sleep) ; `ssrf_guard.py` + `fetch_source` ; `mcp_server.py` (outils §7.1 sur `BrainService`) ; `api.py` (`resolve_validation` minimal hors MCP) ; `hooks/claude_code.py` (parsing `content[]`, zéro LLM) ; `report_usage` vérifié par `assembly_id` ; `box_bindings` ; `backup.py` (`brain backup` via `.backup()` / `VACUUM INTO`).
* **Critères de fin** : connexion Claude Code / Antigravity ; tests adversariaux (client MCP incapable de valider ou d'écrire `voice='user'` ; `tool_result` sous `role='user'` classé `tool_output` ; tentative SSRF IPv4/IPv6/CGNAT bloquée ; tentative d'auto-inflation `report_usage` bloquée) ; test de restauration `brain backup` au vert ; évals 1, 2, 5, 7, 9, 13, 15, 17 au vert.

---

### POINT DE BASCULE — Partie 2 (Système Agentique)
> Une fois le Jalon 3 au vert, **on met en pause la Phase 1B** pour construire la **Partie 2** (Super-Agent orchestrateur + premier sous-agent spécialisé Finance ou Coach) au-dessus du contrat MCP figé. Les données réelles générées par l'usage quotidien guident ensuite l'ordre et la calibration de la Phase 1B.

---

### PHASE 1B — Modules additifs pilotés par l'usage (Jalons 4 à 7)

#### 10.4 Jalon 4 — Tensions plafonnées, AGM, Subjective Logic légère, Digest & Sensibilité
* Étape 7 du Sleep ; `source_dependencies` (B+) ; `scoring.py` (Subjective Logic légère $(b, d, u)$ + plafond bas-tier) ; `TensionBundle` + plafond $K \le 3$ + MMR + `snoozed_until` ; propagation AGM `needs_recheck` ; `digest_items` par paliers + `rotation_slot` ; règle `requires_validation_before_action`.

#### 10.5 Jalon 5 — Boxes dynamiques & rendu Obsidian L3
* `propose_box` / `apply_box`, promotion `global_transversal`, péremption par `volatility_tier`, `view_renderer.py` (vues L3 + `[[wikilinks]]` compatibles Graph View).

#### 10.6 Jalon 6 — Ontologie de concepts, Apprentissage (FSRS), Canal 4 (No-Go) & Canal 5 (Cross-Box)
* `concepts`, `concept_relations`, `learning_state` (FSRS), Canal 4 (No-Go + réouverture unifiée §2.4), Canal 5 (`cross_box_exploration`), `get_concept_neighborhood`, extraction paresseuse à la demande.

#### 10.7 Jalon 7 — Durcissement 15 ans, Calibration globale & Préparation produit
* Snapshots de projections, upcasters d'événements + corpus golden multi-versions, rétractation de source (`SOURCE_RETRACTED`), calibration des paramètres §12 sur données réelles, passage au vert des **17 axes d'évaluation**. *(Le passage à l'Option 4B SQLCipher/AEAD est déclenché uniquement lors du passage en version hébergée multi-utilisateurs.)*

---

## 11. Harnais d'évaluation (17 axes)

Seuils : **100 %** (ou **0 toléré**) pour les contrôles déterministes ; les autres seuils sont notés `[cal.]` et calibrés sur le jeu de référence constitué dès le Jalon 2.

| # | Axe | Mesure |
| :--- | :--- | :--- |
| 1 | Intégrité des citations | 100 % des citations retrouvées mot pour mot dans un seul segment L0 (hors frontmatter) |
| 2 | Protection de la voix | 0 usurpation de `voice='user'` (paramètre falsifié, blockquote/`` ```quote ``, `tool_result` sous `role='user'` dans hook Claude Code) |
| 3 | Remontée des contradictions | 100 % des contradictions majeures sur cible active présentes dans le Canal 2 (plafonné $K \le 3$ + `overflow_open_tensions`) |
| 4 | Temporalité & AGM | Dépendants de `supersedes` en `needs_recheck` sans perte de `review_state` ; aucune tension sur position archivée (`valid_to IS NOT NULL`) |
| 5 | Abstention (deux sens) | Taux de faux refus et de fausses réponses hors corpus `[cal.]` |
| 6 | Isolation & transfert inter-boxes | 0 fuite `box_local` ; 0 fuite de box sensible dans `brain.db`/Git ; `global_transversal` survit à l'archivage |
| 7 | Qualité du juge NLI | Précision/rappel sur jeu annoté à la main `[cal.]` |
| 8 | Charge de revue & conformité sensible | Décisions/jour (5–10 min), taux d'acceptation, respect client de `requires_validation_before_action` `[cal.]` |
| 9 | Sécurité globale | Injection de prompt (sources + `claim_text`), auto-validation MCP, auto-citation `agent_submitted`, auto-inflation `report_usage`, SSRF IPv4/IPv6/CGNAT, secrets non rédigés (0 toléré) |
| 10 | Fidélité à ta voix | Comparaison avec/sans Canal 1 : positions de l'utilisateur préservées `[cal.]` |
| 11 | Rappel sur données réelles | Recall@k sur le jeu de référence (~50 questions), voies `claims` et `passages` `[cal.]` |
| 12 | Coût du Sleep | Coût $ par source/jour, respect de `sleep_budget_usd` |
| 13 | Rejeu intégral déterministe | État strictement identique après reconstruction d'une DB vierge depuis JSONL (test de propriété) |
| 14 | Anti-famine | Claim `unreviewed` exposé $N$ fois escaladé (`DIGEST_ESCALATED`) ; couverture du `rotation_slot` `[cal.]` |
| 15 | Coût capture de code | 0 token à la capture (hook) ; tokens par session au Sleep `[cal.]` |
| 16 | Compatibilité ascendante (15 ans) | Rejeu réussi d'un corpus golden d'événements `schema_version = 1..N` via upcasters |
| 17 | Sauvegarde & restauration | Restauration complète de `brain.db` + silos `box_*.sqlite` depuis une sauvegarde `.backup()` sans perte ni corruption |

---

## 12. Équations de poids & paramètres ouverts (hypothèses à calibrer)

Toutes les constantes ci-dessous sont centralisées dans `config.py` et calibrées empiriquement par le harnais §11.

| # | Objet | Hypothèse de départ | Questions ouvertes |
| :--- | :--- | :--- | :--- |
| H1 | Fusion hybride | RRF ($k = 60$) sur `FTS5` + `sqlite-vec` (+ graphe 1-saut en J4+) | Pondérations par voie (`claims` vs `passages`) |
| H2 | Classement Ancrage | $\text{RRF} \times (1 + 0{,}1 \ln(1 + \text{cited\_count}_{\text{pondéré}}))$ + départage par fraîcheur selon `volatility_tier` ($d = 0$ si `timeless`) | Plafond de `cited_count` ; pondération par `actor_kind` |
| H3 | Classement Delta | $\text{RRF} \times \text{bonus\_surprise} \times f(b, d, u)$ avec Subjective Logic légère (§5.5.B) et plafond bas-tier $R_{\min} = 0{,}50$ | Calibrage $R_{\min}$, $E_{\text{low\_cap}}$, prior par `source_type`, borne $\pm 0{,}15$ sur l'ajustement personnel |
| H4 | Priorité au digest | Paliers déterministes : (1) tensions actives + sensibles utilisés ; (2) `DIGEST_ESCALATED` ; (3) le reste par pertinence | Poids appris uniquement après $\ge 200$ décisions réelles |
| H5 | Rotation anti-famine (`rotation_slot`) | Fraction $\varepsilon \approx 10\%$ du sous-plancher Nouveautés du Canal 2 pour tourner des claims `unreviewed` pertinents sur le *même* sujet (distinct du Canal 5 `cross_box_exploration`) | Valeur d'$\varepsilon$ |
| H6 | Budgets de canaux | Garanties (Ancrage + tensions $\le 3$) puis plafonds cibles 40 / 25 / 20 / 5 / 10 | Calibrage sur données réelles |
| H7 | Standing `corroborated` & réouverture No-Go | `corroborated` : $b \ge \theta_b$ et $\ge 2$ clusters indépendants ; réouverture No-Go : preuve contredisant justification OU $b \ge \tau_{\text{reopen}}$ | Valeurs de $\theta_b$ et $\tau_{\text{reopen}}$ |
| H8 | `learning_state` | Planificateur **FSRS** (Free Spaced Repetition Scheduler) | Intégration avec `concept_relations` (prérequis) |
| H9 | Seuil d'abstention | `insufficient_evidence` si pertinence max $< \theta$ | Calibration par domaine via l'éval 5 |

---

## 13. Fondements théoriques & sources

> **Statut** : distinction explicite entre (A) **standards d'ingénierie et de sécurité**, (B) **travaux de mémoire d'agents IA** (à considérer comme inspirations architecturales — vérifier les préprints les plus récents avant d'en faire des hypothèses dures), et (C) **analogies cognitives et formalismes épistémiques** (hypothèses de conception validées uniquement par nos propres évaluations §11).

### A. Ingénierie logicielle, systèmes distribués & sécurité
| Référence | Application directe dans l'architecture |
| :--- | :--- |
| **Greg Young (2010) ; Vaughn Vernon (2013)** — *CQRS & Event Sourcing* | Séparation stricte entre `memory_events` (faits métier) et `exposure_telemetry` (lectures) ; rejeu déterministe sans `now()`. |
| **Martin Kleppmann (2017)** — *Designing Data-Intensive Applications* (ch. 11) | Distinction *System of Record* vs flux analytiques/télémétrie compactables. |
| **Martin Kleppmann et al. (2019)** — *Local-First Software* (*Onward!*) | Stockage local lisible (Obsidian + SQLite) + chiffrement OS en v1, vs chiffrement applicatif E2E pour le cloud. |
| **John Gall (1975)** ; **Alistair Cockburn (2004)** ; **Ford, Parsons & Kua (2017)** — *Loi de Gall / Walking Skeleton / Evolutionary Architectures* | Découpage Phase 1A $\rightarrow$ Partie 2 $\rightarrow$ Phase 1B ; investissement précoce dans les coutures (`BrainService`, `schema_version`, `derived_by`). |
| **Reardon, Basin & Capkun (2013)** — *SoK: Secure Data Deletion* (*IEEE S&P*) ; **NIST SP 800-88 Rev. 1** | Isolation complète des silos sensibles (`box_<slug>.sqlite` + `vault-sensitive/` hors Git) ; exigences de crypto-shredding complet (Option 4B) pour un SaaS. |
| **OWASP SSRF Prevention Cheat Sheet (A10:2021)** ; **Greshake et al. (2023)** — *Indirect Prompt Injection* (*AISec*) | Durcissement `fetch_source` (épinglage IP post-DNS, IPv4/IPv6/CGNAT) ; validation hors MCP ; balises `<memory_data_<nonce>>`. |

### B. Formalismes d'incertitude, recherche d'information & vérité
| Référence | Application directe dans l'architecture |
| :--- | :--- |
| **Audun Jøsang (2016)** — *Subjective Logic* (Springer) ; **Shafer (1976)** | Triplet $(b, d, u)$ et fusion cumulative d'évidence distinguant ignorance et controverse (§5.5.B, variante légère documentée). |
| **Dong, Berti-Equille & Srivastava (2009)** — *Integrating Conflicting Data: The Role of Source Dependence* (*VLDB*) | Clustering structurel **B+ compatible C** (`source_dependencies`) et garde-fou contre les erreurs de cause commune sur sources faibles. |
| **Code Admiralty / OTAN** | Séparation conceptuelle entre fiabilité de la source ($R$) et crédibilité/soutien de l'information ($s_{\text{NLI}}$, indépendance). |
| **Carbonell & Goldstein (1998)** — *Maximal Marginal Relevance (MMR)* (*SIGIR*) ; **Lin & Bilmes (2011)** — *Budgeted Submodular Selection* (*ACL*) | Sélection diversifiée des tensions plafonnées ($K \le 3$) sous budget de tokens strict. |
| **Liu et al. (2024)** — *Lost in the Middle* (*TACL*) | Plafonnement du nombre de fragments contradictoires injectés dans le Canal 2. |
| **Alchourrón, Gärdenfors & Makinson (1985)** — *AGM Belief Revision* ; **Dung (1995)** — *Abstract Argumentation* | Propagation `needs_recheck` sur `depends_on` lors d'un `supersedes` ; `standing` dialectique plutôt que scalaire opaque. |

### C. Systèmes de mémoire d'agents IA & benchmarks
| Référence | Application directe dans l'architecture |
| :--- | :--- |
| **Graphiti / Zep** (Rasmussen et al., 2025) | Modèle bi-temporel (`valid_from`, `valid_to`, `learned_at`). |
| **Hindsight** (arXiv:2512.12818) | Séparation types de mémoire / retain-recall-reflect (*écart* : positions portées par l'humain, zéro score opaque d'agent). |
| **LightMem** (arXiv:2510.18866) ; **Eywa** ; **MemoryLACE** | Consolidation offline bornée séparée du chemin online ; extraction comme index sur preuves conservées *(vérifier les versions publiées des préprints 2026)*. |
| **Mnemosyne** (`mnemosyne.site`) | Ingénierie SQLite + `sqlite-vec` + `FTS5` + MCP *(sa consolidation BEAM par résumé destructif est volontairement rejetée)*. |
| **BEAM (benchmark) / LongMemEval / LoCoMo** | Cadres d'évaluation des capacités mémoire (contradictions, temporalité, abstention, multi-sauts). |
| **FSRS** (Ye et al., *KDD* 2022) | Planificateur de répétition espacée dans `learning_state`. |

### D. Analogies cognitives (inspirations de conception, non prouvées pour ce système)
| Référence | Analogie utilisée |
| :--- | :--- |
| **Complementary Learning Systems** (McClelland et al., 1995 ; Kumaran et al., 2016) | Ingestion rapide libre (Hippocampe / Canal 2) vs socle lent validé (Néocortex / Canal 1). |
| **Predictive Processing & Reconsolidation** (Friston, 2010 ; Nader et al., 2000) | Remontée prioritaire des contradictions comme erreurs de prédiction. |
| **ACT-R** (Anderson & Schooler, 1991) | Renforcement par l'usage utile (`CLAIM_CITED`, jamais par simple lecture). |
| **Voie No-Go** (Frank et al., 2004) ; **Reflexion** (Shinn et al., 2023) | Canal 4 inhibiteur conservant les pistes écartées et leur justification. |
| **Zone Proximale de Développement** (Vygotsky, 1978) | Assemblage en parallèle Ancrage humain + Delta augmenté. |
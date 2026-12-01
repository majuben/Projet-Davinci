# Architecture Technique — Second Brain Core (Partie 1) — v1.2

> **Destination** : spécification d'architecture de référence pour l'implémentation (Hydrogen).
> **Périmètre** : **Partie 1 — le socle Mémoire (Second Brain Core)**, architecture **complète**.
> **Stratégie de livraison (§10)** : **Phase 1A (Core-MVP ~35–45 h)** $\rightarrow$ **Bascule vers la Partie 2 (construction du Super-Agent & des premiers sous-agents)** $\rightarrow$ **Retour sur la Phase 1B (durcissement épistémique)** piloté par l'usage réel.
> **Statut** : v1.2 du 01/12/2026. Le Jalon 1 (v1.0) étant déjà commencé, voir la **checklist exacte de mise en conformité en §10.1**.
> **Section ouverte** : les paramètres numériques (§12) sont des hypothèses à calibrer sur données réelles via le harnais d'évaluation (§11).

---

## 0. Journal des changements (v1.0 $\rightarrow$ v1.1 $\rightarrow$ v1.2)

| Version | Changements clés | Raison |
| :--- | :--- | :--- |
| **v1.0 $\rightarrow$ v1.1** | Acteurs authentifiés (`actors`), voix dérivée par segment (`source_segments`), `resolve_validation` retiré du MCP, états orthogonaux (`review_state` $\times$ `rejection_kind` $\times$ drapeaux), voie `passages` + extraction paresseuse, capture `/retro` brute zéro LLM, retrait de LangGraph en v1, `concept_relations`, 15 axes d'évaluation. | Sécurité (usurpation de voix / auto-validation), anti-inondation par les livres, rejeu déterministe, réduction de la complexité v1. |
| **v1.1 $\rightarrow$ v1.2** | **1.** Découpage **Phase 1A (Core-MVP)** $\rightarrow$ **Bascule Partie 2 (Agents)** $\rightarrow$ **Phase 1B**.<br>**2.** Retrait de `CLAIM_EXPOSED` de `memory_events` (télémétrie opérationnelle + seul événement métier `DIGEST_ESCALATED`).<br>**3.** **Subjective Logic légère $(b, d, u)$** avec plafond sur sources bas-tier + **B+ (`source_dependencies`)** compatible C.<br>**4.** Anti-auto-citation (`agent_submitted` = `exploratory` uniquement) + `import_local` primaire + `fetch_source` durci SSRF.<br>**5.** Plafonnement des tensions au Canal 2 ($K=3$, `TensionBundle`, MMR, `snoozed_until`).<br>**6.** Boxes sensibles : **isolation physique hors Git + SQLite dédiée (Option 4A)** en local, avec **note d'évolution obligatoire vers le crypto-shredding (Option 4B)** pour une version hébergée.<br>**7.** Coutures 10–15 ans (`derived_by`, `BrainService`, `volatility_tier` en 4 paliers, table de priors par type de source). | Éviter l'abandon avant usage réel, garder un Event Store propre sur 15 ans, corriger le biais de quantité du Noisy-OR, préserver la compatibilité Obsidian en local, bloquer le SSRF et la saturation du contexte. |

---

## 1. Vision & découpage en 2 parties

Le projet est un **système de mémoire personnel à vie (horizon 10–15 ans)**, indépendant des modèles LLM et des outils clients, conçu pour pouvoir évoluer vers un produit (architecture *1 fichier SQLite par utilisateur*).

* **Partie 1 — Second Brain Core (ce document)** : moteur de mémoire à 4 niveaux, stockage hybride (vault Markdown Obsidian + SQLite en Event Sourcing), graphe épistémique, boxes dynamiques, ontologie induite par l'usage, pipelines d'ingestion/consolidation (*Sleep*), assemblage multi-canaux, `BrainService` (API cœur) exposé via **FastMCP** (adaptateur fin) et canal humain hors MCP.
* **Partie 2 — Système Agentique (débloquée dès la fin de la Phase 1A)** : Super-Agent orchestrateur, usine à agents, sous-agents spécialisés (Finance, Coach Sport/Nutrition, Veille) et agents externes (Claude Code, Antigravity, Pi Agent). Tous lisent et **proposent** via le serveur MCP ; aucun ne valide.

---

## 2. Principes fondateurs non négociables

### 2.1 Preuves immuables, tout le reste dérivé
Aucune donnée brute (L0) n'est écrasée ni remplacée par un résumé LLM. Toute synthèse (L3) est régénérable depuis L1/L0 avec citations exactes. Chaque claim et vérification porte `derived_by` (modèle, version du prompt/extracteur) afin qu'un modèle futur puisse ré-extraire depuis L0 sans écraser l'historique.

### 2.2 Deux voix strictement séparées, **dérivées** et non déclarées
* `voice = "user"` : uniquement pour des segments L0 `origin_kind = 'own'`, écrits par un **canal humain authentifié** (CLI, Telegram, UI) ou par les tours `user` d'une transcription capturée par un hook local de confiance. Stockée *verbatim*.
* `voice = "augmented"` : tout le reste — livres, papiers, web, sorties d'agents, texte de l'assistant, et **extraits cités (blockquotes)** dans tes propres notes.
* La voix d'un claim est celle du **segment qui porte sa preuve**. Elle n'est jamais passée en paramètre par l'appelant.
* Les claims `user` portent un `user_stance` (`belief`, `hypothesis`, `learning_note`, `decision`, `preference`, `question`). Une `learning_note` ou `hypothesis` est marquée « non établie » dans l'Ancrage.

### 2.3 Zéro bottleneck humain + augmentation cognitive
* Les agents explorent, ingèrent et proposent librement sans bloquer sur l'humain. Les connaissances augmentées passent par une double vérification automatique (citation exacte + NLI inter-familles) et sont **immédiatement utilisables** en `unreviewed`.
* Les voix ne sont **jamais en compétition sur un score unique** : l'assemblage met en parallèle ton **Ancrage** et le **Delta** apporté par les agents.
* **Validation à l'usage** : tout claim non revu *utilisé* remonte dans `validation_prompts`. Un digest quotidien plafonné (5–10 min) traite le reste.
* **Domaine sensible** : un claim `domain_sensitivity = 'sensitive'` (santé, finance, architecture critique) et `unreviewed` porte `requires_validation_before_action = true` (aucune recommandation actionnable avant validation).

### 2.4 Mémoire des échecs (voie No-Go) & révision cohérente (AGM)
* Le rejet distingue `rejection_kind = 'garbage'` (bruit technique, invisible partout) et `'refuted'` (idée examinée et écartée **avec justification obligatoire**, conservée en Canal 4 No-Go et réouvrable si une nouvelle preuve indépendante contredit sa justification).
* Quand un claim en remplace un autre (`supersedes`), les claims dépendants (`depends_on`) reçoivent `needs_recheck = 1` **sans perdre leur `review_state`**.

### 2.5 Boxes dynamiques + « Bigger Picture »
* Seuls 3 invariants système (`self/`, `inbox/`, `archive/`). Les **boxes** sont proposées puis validées par l'humain.
* `scope = 'box_local'` : contexte propre à la box (isolé, ne fuit jamais dans une autre box).
* `scope = 'global_transversal'` : concepts, principes, solutions réutilisables qui alimentent la **Bigger Picture** globale et survivent à l'archivage/suppression de la box d'origine.

### 2.6 Vault Obsidian natif
Les fichiers Markdown (L0 + vues L3 générées) vivent dans un dépôt Git compatible Obsidian. Le rendu L3 génère des `[[wikilinks]]` normalisés pour que le Graph View reflète le graphe L2.

### 2.7 Vérifiable $\neq$ vrai & fiabilité décomposée
* Les vérifications garantissent uniquement que la citation existe mot pour mot et soutient le claim tel que formulé. Chaque claim porte une **modalité** (`asserted`, `reported`, `hypothetical`, `question`), une **attribution** (« selon X ») et un **qualificatif** de validité.
* **Fiabilité en 3 quantités séparées** : (1) prior de la source $R$ (issu d'une table de types de sources dans `config.py`, modulé par ton historique réel `validated` vs `refuted`), (2) soutien NLI $s_{\text{NLI}}$, (3) indépendance structurelle par clusters (B+). Combinées par **Subjective Logic légère $(b, d, u)$** sans jamais afficher de « probabilité de vérité ».
* Les contradictions sont stockées sans verdict (`keep_user`, `adopt_new`, `coexist`, `defer_investigate`). Les tensions ne portent que sur ta **position actuelle** (`valid_to IS NULL`).

### 2.8 Sécurité par conception
* **Identité** : chaque client MCP possède une clé API liée à un `actor_id` ; ses droits sont dans `actors`, jamais dans les paramètres d'appel.
* **Anti-auto-citation** : `trust_tier` est dérivé de l'acteur et du canal. Tout contenu soumis par un agent via `capture_raw` reçoit `agent_submitted` : il ne peut soutenir que des claims `exploratory` et ne compte **jamais** pour `corroborated`.
* **Validation hors bande** : `resolve_validation`, `apply_box`, `approve_concept`, `purge` sont **strictement hors MCP** (REST/CLI/Telegram authentifiés).
* **Données $\neq$ instructions** : tout contenu mémoire renvoyé aux agents est enveloppé dans `<memory_data>` avec avertissement explicite.

---

## 3. Architecture cognitive à 4 niveaux (non destructive)

Les 4 niveaux représentent des **états de cycle de vie**, pas une compression destructive. « Descendre » signifie **promouvoir par référence** vers L0. Deux voies coexistent sur L0 : la voie **claims** (structurée, vérifiée) et la voie **passages** (extraits bruts de livres/PDF, citables, promus en claims à la demande).

```text
[CAPTURES : toi (verbatim), hook Claude Code (brut), brain import, fetch_source, agents]
                                  │  authentification → actor_id → voix & trust_tier dérivés
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 2 — MÉMOIRE DE SESSION (buffer court terme)                      │
│ • `vault/inbox/` (Markdown brut horodaté) + table `session_buffer`      │
│ • Figé vers L0 au Sleep ou à l'ingestion                                │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ SHA-256 + Git + segmentation déterministe
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 3 — MÉMOIRE ÉPISODIQUE (L0 immuable + journal d'événements)      │
│ • `vault/sources/YYYY/MM/` : Markdown append-only                       │
│ • `source_segments` (qui parle ?) + `source_chunks` (voie passages)     │
│ • `memory_events` (SQLite + export JSONL Git) : faits métier uniquement │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Sleep (offline) : extraction ciblée + vérifs
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 4 — MÉMOIRE SÉMANTIQUE & PROCÉDURALE (L1 claims + L2 graphe)     │
│ • Claims atomiques + preuves + derived_by + Subjective Logic (b, d, u)  │
│ • Voix séparées + arêtes typées + TensionBundles + source_dependencies  │
│ • Boxes (`box_local`, volatility_tier) + Bigger Picture (`global`)      │
│ • Vues L3 (`vault/boxes/`, `vault/concepts/`) : Markdown + [[links]]    │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Assemblage 5 canaux (Zéro LLM)
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 1 — MÉMOIRE DE TRAVAIL (éphémère, assemblée à chaque requête)    │
│ [1] Ancrage  [2] Delta & Surprise (tensions plafonnées)                 │
│ [3] Références (passages)  [4] Inhibition No-Go  [5] Exploration        │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 4. Choix technologiques & justifications

| Composant | Technologie | Justification |
| :--- | :--- | :--- |
| **Cœur métier** | Python 3.12+, Pydantic v2, **`BrainService`** | API de service interne pure : CLI, FastAPI et FastMCP ne sont que des adaptateurs fins (pérennité si MCP évolue). |
| **Stockage L0 & L3** | Markdown + Git (Vault Obsidian) | Lisibilité sur 15+ ans, propriété totale, diffs Git, Graph View via `[[wikilinks]]`. |
| **Stockage état (L1/L2)** | SQLite (WAL) + SQLAlchemy 2.0 + Alembic | Transactions ACID, 1 fichier SQLite par utilisateur (prêt pour un produit), zéro infra lourde. |
| **Recherche hybride** | SQLite `FTS5` + `sqlite-vec` + `NetworkX` | Fusion RRF (lexical + sémantique FR/EN) + traversées multi-sauts en RAM, sans Neo4j. |
| **Pipelines Offline / Sleep** | **Fonctions Python + table `source_pipeline`** | Pipeline quasi linéaire à retries bornés ; pas de dépendance LangGraph en v1 (réévaluable en Partie 2). |
| **Abstraction LLM** | LiteLLM | Indépendance fournisseurs + suivi `llm_usage` + routage selon `domain_sensitivity`. |
| **Interfaces** | FastMCP (agents) + FastAPI / CLI Typer / Telegram (humain) | Isolation physique entre droits agents et droits de validation humains. |

---

## 5. Modèle de données (Event Sourcing + Projections SQLite)

**Règles de rejeu déterministe** :
* `memory_events` est **CANONIQUE** (faits métier uniquement, exporté en JSONL dans Git). **La télémétrie haute fréquence (`exposure_telemetry`) n'y entre jamais** : seul le franchissement de seuil émet `DIGEST_ESCALATED`.
* Toutes les tables **PROJECTION** utilisent uniquement `memory_events.created_at` et `seq`, **jamais `now()`**.

### 5.1 Acteurs & journal d'événements

```sql
-- ACTEURS (CANONIQUE)
CREATE TABLE actors (
    actor_id             TEXT PRIMARY KEY,   -- 'user:cli', 'user:telegram', 'hook:claude_code',
                                             -- 'sleep_worker', 'agent:finance', 'mcp:claude_code'
    actor_kind           TEXT NOT NULL,      -- 'human_channel' | 'trusted_hook' | 'system' | 'agent' | 'mcp_client'
    may_write_user_voice INTEGER NOT NULL DEFAULT 0,
    may_resolve          INTEGER NOT NULL DEFAULT 0, -- 1 uniquement pour human_channel (jamais via MCP)
    api_key_hash         TEXT,
    created_at           TEXT NOT NULL
);

-- JOURNAL MÉTIER (CANONIQUE, append-only)
CREATE TABLE memory_events (
    seq            INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id       TEXT NOT NULL UNIQUE,              -- UUIDv7
    schema_version INTEGER NOT NULL DEFAULT 1,        -- support upcasters long terme
    event_type     TEXT NOT NULL,
    actor_id       TEXT NOT NULL REFERENCES actors(actor_id),
    payload_json   TEXT NOT NULL,
    created_at     TEXT NOT NULL                      -- ISO-8601 UTC ; seule horloge des projections
);
```

**Événements métier (`memory_events`)** :
* *Sources* : `SOURCE_INGESTED`, `SOURCE_RELIABILITY_UPDATED`, `SOURCE_PURGED`
* *Claims* : `CLAIM_PROPOSED`, `CLAIM_VALIDATED`, `CLAIM_REJECTED` (`garbage` \| `refuted`), `CLAIM_REOPENED`, `CLAIM_MARKED_RECHECK`, `CLAIM_RECHECK_CLEARED`, `CLAIM_EXPIRED_UNREVIEWED`, `CLAIM_PROMOTED_GLOBAL`
* *Usage utile & escalade* : `CLAIM_CITED` (via `report_usage`), `DIGEST_ESCALATED` (émis une seule fois au franchissement du seuil d'expositions)
* *Relations* : `RELATION_CREATED`, `TENSION_RESOLVED`, `TENSION_DEFERRED` (avec `snoozed_until`)
* *Boxes & Concepts* : `BOX_PROPOSED`, `BOX_CREATED`, `BOX_COOLED`, `BOX_ARCHIVED`, `BOX_PURGED`, `BOX_BOUND`, `CONCEPT_PROPOSED`, `CONCEPT_VALIDATED`, `CONCEPT_MERGED`, `CONCEPT_RELATION_PROPOSED`, `CONCEPT_RELATION_VALIDATED`
* *Apprentissage & Digest* : `LEARNING_ATTEMPT_RECORDED`, `DIGEST_ITEM_CREATED`, `DIGEST_ITEM_DECIDED`, `DIGEST_ITEM_EXPIRED`

### 5.2 Sources, segments, chunks & dépendances (L0)

```sql
-- SOURCES (CANONIQUE côté fichier)
CREATE TABLE sources (
    source_id         TEXT PRIMARY KEY,
    file_path         TEXT NOT NULL UNIQUE,
    sha256_hash       TEXT NOT NULL,
    source_type       TEXT NOT NULL,          -- 'user_note','voice_transcript','peer_reviewed','textbook',
                                              -- 'official_doc','preprint','press','blog','code_session',
                                              -- 'agent_report','code_map','web_clip'
    source_origin     TEXT NOT NULL,          -- identifiant auteur/éditeur/URL canonique
    capture_channel   TEXT NOT NULL,          -- 'cli','telegram','claude_code_hook','import_local','fetch_source','mcp'
    actor_id          TEXT NOT NULL REFERENCES actors(actor_id),
    box_id            TEXT REFERENCES boxes(box_id),
    trust_tier        TEXT NOT NULL,          -- DÉRIVÉ : 'user_verbatim' | 'verified_ref' | 'tool_generated'
                                              -- | 'unverified_web' | 'agent_submitted'
    extraction_policy TEXT NOT NULL DEFAULT 'own_segments', -- 'own_segments'|'all_segments'|'passages_only'|'on_demand'
    captured_at       TEXT NOT NULL
);

-- SEGMENTS (CANONIQUE via payload SOURCE_INGESTED)
CREATE TABLE source_segments (
    segment_id     TEXT PRIMARY KEY,
    source_id      TEXT NOT NULL REFERENCES sources(source_id),
    seg_index      INTEGER NOT NULL,
    char_start     INTEGER NOT NULL,
    char_end       INTEGER NOT NULL,
    speaker        TEXT NOT NULL,   -- 'user' | 'assistant' | 'tool' | 'external_author' | 'unknown'
    origin_kind    TEXT NOT NULL,   -- 'own' | 'quoted' | 'assistant_text' | 'tool_output' | 'external_text'
    voice          TEXT NOT NULL,   -- 'user' si origin_kind='own' ET actor.may_write_user_voice=1, sinon 'augmented'
    parser_version TEXT NOT NULL,
    UNIQUE (source_id, seg_index)
);

-- DÉPENDANCES ENTRE SOURCES (PROJECTION — Mode B+ compatible C)
CREATE TABLE source_dependencies (
    dep_id           TEXT PRIMARY KEY,
    from_source_id   TEXT NOT NULL REFERENCES sources(source_id),
    to_source_id     TEXT NOT NULL REFERENCES sources(source_id),
    dependency_type  TEXT NOT NULL, -- 'cites' | 'replicates' | 'summarizes' | 'contests' | 'same_author' | 'near_duplicate'
    p_dep            REAL NOT NULL, -- [0, 1] ; défaut = 1.0 si dépendance détectée non répliquée
    signals_json     TEXT NOT NULL, -- signaux bruts pour futur plugin statistique C
    detector_version TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

-- CHUNKS (DÉRIVÉE : voie passages pour livres/PDF)
CREATE TABLE embedding_models (
    embedding_model_id TEXT PRIMARY KEY,
    name TEXT NOT NULL, dim INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE source_chunks (
    chunk_id           TEXT PRIMARY KEY,
    source_id          TEXT NOT NULL REFERENCES sources(source_id),
    segment_id         TEXT REFERENCES source_segments(segment_id),
    char_start         INTEGER NOT NULL,
    char_end           INTEGER NOT NULL,
    embedding_model_id TEXT NOT NULL REFERENCES embedding_models(embedding_model_id)
);
```

### 5.3 Claims, preuves & usage (L1)

```sql
-- CLAIMS (PROJECTION)
CREATE TABLE claims (
    claim_id                  TEXT PRIMARY KEY,
    claim_text                TEXT NOT NULL,
    claim_type                TEXT NOT NULL,   -- 'fact','position','procedure','event','preference','decision','gap'
    user_stance               TEXT,            -- voix 'user' : 'belief','hypothesis','learning_note','decision','preference','question'
    epistemic_mode            TEXT NOT NULL DEFAULT 'asserted', -- 'asserted'|'reported'|'hypothetical'|'question'
    attribution               TEXT,            -- obligatoire si epistemic_mode='reported'
    qualifier                 TEXT,            -- conditions de validité
    voice                     TEXT NOT NULL,   -- dérivée du segment de preuve primaire
    proposed_by               TEXT NOT NULL REFERENCES actors(actor_id),
    author_ref                TEXT NOT NULL,
    box_id                    TEXT REFERENCES boxes(box_id),
    scope                     TEXT NOT NULL DEFAULT 'box_local', -- 'box_local' | 'global_transversal'
    domain_sensitivity        TEXT NOT NULL DEFAULT 'normal',    -- 'normal' | 'sensitive'
    volatility_tier           TEXT,            -- NULL = hérite de la Box ('ephemeral'|'fast_moving'|'slow_moving'|'timeless')
    -- États orthogonaux :
    review_state              TEXT NOT NULL,   -- 'self_authored' | 'unreviewed' | 'validated' | 'rejected'
    rejection_kind            TEXT,            -- 'garbage' | 'refuted'
    refutation_rationale      TEXT,            -- obligatoire si rejection_kind='refuted'
    epistemic_class           TEXT NOT NULL DEFAULT 'standard',  -- 'standard' | 'exploratory'
    needs_recheck             INTEGER NOT NULL DEFAULT 0,
    expired_unreviewed        INTEGER NOT NULL DEFAULT 0,
    -- Traçabilité 10-15 ans :
    derived_by_model          TEXT,
    derived_by_prompt_version TEXT,
    -- Bi-temporel :
    valid_from                TEXT,            -- NULL = inconnu
    valid_to                  TEXT,            -- NULL = position/fait actuel
    learned_at                TEXT NOT NULL,
    CHECK (rejection_kind IS NULL OR review_state = 'rejected'),
    CHECK (rejection_kind <> 'refuted' OR refutation_rationale IS NOT NULL),
    CHECK (epistemic_mode <> 'reported' OR attribution IS NOT NULL)
);

-- PREUVES (PROJECTION : multi-sources)
CREATE TABLE claim_evidence (
    evidence_id               TEXT PRIMARY KEY,
    claim_id                  TEXT NOT NULL REFERENCES claims(claim_id),
    source_id                 TEXT NOT NULL REFERENCES sources(source_id),
    segment_id                TEXT NOT NULL REFERENCES source_segments(segment_id),
    quote                     TEXT NOT NULL,
    char_start                INTEGER NOT NULL,
    char_end                  INTEGER NOT NULL,
    is_primary                INTEGER NOT NULL DEFAULT 0,
    nli_verdict               TEXT,            -- 'entails' | 'neutral' | 'contradicts'
    nli_model_id              TEXT,
    derived_by_prompt_version TEXT,
    verified_at               TEXT NOT NULL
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
    is_tension     INTEGER NOT NULL DEFAULT 0,
    tension_kind   TEXT,            -- 'direct_conflict'|'scope_difference'|'temporal_difference'|'source_disagreement'
    tension_status TEXT,            -- 'open'|'resolved_keep_user'|'resolved_adopt_new'|'resolved_coexist'|'deferred_investigate'
    snoozed_until  TEXT,            -- ISO-8601 UTC ; mis en sourdine si deferred_investigate
    created_at     TEXT NOT NULL
);

-- BOXES (PROJECTION)
CREATE TABLE boxes (
    box_id           TEXT PRIMARY KEY,
    slug             TEXT NOT NULL UNIQUE,
    display_name     TEXT NOT NULL,
    status           TEXT NOT NULL,  -- 'proposed'|'active'|'cooled'|'archived'|'deleted'|'purged'
    is_sensitive     INTEGER NOT NULL DEFAULT 0, -- si 1 : stockage isolé hors Git (§8)
    volatility_tier  TEXT NOT NULL DEFAULT 'slow_moving', -- 'ephemeral'|'fast_moving'|'slow_moving'|'timeless'
    created_at       TEXT NOT NULL
);
CREATE TABLE box_bindings (
    binding_id TEXT PRIMARY KEY, box_id TEXT NOT NULL REFERENCES boxes(box_id),
    binding_type TEXT NOT NULL, binding_value TEXT NOT NULL, UNIQUE (binding_type, binding_value)
);

-- CONCEPTS, APPRENTISSAGE, DIGEST (PROJECTIONS)
CREATE TABLE concepts (
    concept_id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL UNIQUE,
    aliases_json TEXT NOT NULL DEFAULT '[]', external_uri TEXT, status TEXT NOT NULL
);
CREATE TABLE claim_concepts (
    claim_id TEXT NOT NULL REFERENCES claims(claim_id), concept_id TEXT NOT NULL REFERENCES concepts(concept_id),
    PRIMARY KEY (claim_id, concept_id)
);
CREATE TABLE concept_relations (
    from_concept_id TEXT NOT NULL REFERENCES concepts(concept_id),
    to_concept_id TEXT NOT NULL REFERENCES concepts(concept_id),
    relation_type TEXT NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (from_concept_id, to_concept_id, relation_type)
);
CREATE TABLE learning_state (
    concept_id TEXT PRIMARY KEY REFERENCES concepts(concept_id),
    mastery_level TEXT NOT NULL, error_count INTEGER NOT NULL DEFAULT 0,
    next_review_at TEXT, fsrs_state_json TEXT -- planificateur FSRS standard
);
CREATE TABLE digest_items (
    item_id TEXT PRIMARY KEY, item_type TEXT NOT NULL, ref_id TEXT NOT NULL,
    priority_tier INTEGER NOT NULL, priority_score REAL NOT NULL, priority_inputs_json TEXT NOT NULL,
    status TEXT NOT NULL, decision TEXT, created_at TEXT NOT NULL, decided_at TEXT
);

-- TABLES OPÉRATIONNELLES (HORS REJEU & HORS GIT)
CREATE TABLE exposure_telemetry (
    claim_id                    TEXT PRIMARY KEY REFERENCES claims(claim_id),
    exposed_count               INTEGER NOT NULL DEFAULT 0,
    exposed_since_last_decision INTEGER NOT NULL DEFAULT 0,
    escalated_at                TEXT,
    last_exposed_at             TEXT
);
CREATE TABLE session_buffer (
    buffer_id TEXT PRIMARY KEY, file_path TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(actor_id),
    box_id TEXT, captured_at TEXT NOT NULL, status TEXT NOT NULL
);
CREATE TABLE source_pipeline (
    source_id TEXT NOT NULL REFERENCES sources(source_id), stage TEXT NOT NULL,
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, stage)
);
CREATE TABLE llm_usage (
    usage_id TEXT PRIMARY KEY, pipeline_name TEXT NOT NULL, source_id TEXT, model_id TEXT NOT NULL,
    sensitivity_route TEXT NOT NULL DEFAULT 'normal', tokens_in INTEGER NOT NULL,
    tokens_cached INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL,
    cost_usd REAL NOT NULL, created_at TEXT NOT NULL
);
```

---

## 5.5 Évaluation épistémique (Subjective Logic légère) & Péremption

### A. Subjective Logic légère $(b, d, u)$
Plutôt qu'un score scalaire ou un Noisy-OR brut (où 5 blogs faibles battent 1 livre de référence), chaque claim porte un **triplet binomial calculé à la volée** $(b, d, u)$ avec $b + d + u = 1$ (*belief*, *disbelief*, *uncertainty*), **sans jamais projeter en probabilité de vérité** :

1. **Clustering B+** : les sources liées dans `source_dependencies` ($p_{\text{dep}} > \tau$) sont regroupées en un seul cluster indépendant ; la fiabilité du cluster $R_k$ est celle de sa source racine ($\max$, pas somme). Les sources `agent_submitted` ont $R_k = 0$ pour la corroboration.
2. **Prior initial & boucle personnelle** : $R_k$ démarre depuis la table de types de sources dans `config.py` (`peer_reviewed/textbook = 0.80`, `official_doc/preprint = 0.65`, `press = 0.50`, `blog/web = 0.30`), puis s'ajuste progressivement selon ton ratio historique `validated` / `refuted` sur cette source.
3. **Trust Discounting & plafond bas-tier** : chaque cluster $k$ produit une évidence $e_k$ pondérée par $R_k \cdot s_{\text{NLI}}$. L'évidence cumulée de tous les clusters sous le seuil $R_{\min} = 0{,}50$ est **plafonnée** à un maximum $E_{\text{low\_cap}}$ (empêchant la quantité de bruit de dépasser une source d'autorité).
4. **Fusion cumulative (Jøsang)** : on additionne les évidences *pour* ($r = \sum r_k$) et *contre* ($s = \sum s_k$) des clusters indépendants :
$$b = \frac{r}{r + s + 2}, \qquad d = \frac{s}{r + s + 2}, \qquad u = \frac{2}{r + s + 2}$$
* *Usage direct* : distingue immédiatement ignorance ($u$ élevé) et controverse ($b$ et $d$ élevés $\implies$ `disputed_among_sources`), pilote l'urgence au digest et la réouverture de la voie No-Go.

### B. Péremption en 3 couches (sans jamais effacer)
1. **Phase 1A** : uniquement `claim_type` (`event` décroît, `procedure`/`position` à $d = 0$) + date explicite `valid_to` extraite de L0.
2. **Phase 1B** : 4 paliers discrets (`volatility_tier` : `ephemeral` ~30 j, `fast_moving` ~6–12 mois, `slow_moving` ~3–5 ans, `timeless` $d=0$) portés par la Box (modifiables en un clic, jamais un float libre inventé par LLM).
3. **Effet** : sert uniquement au départage à pertinence égale et à afficher un drapeau `potentially_stale`.

---

## 5.6 Mémoire de travail : assemblage en 5 canaux (Niveau 1)

| Canal | Cible | Contenu éligible | Rôle & garde-fous |
| :--- | :--- | :--- | :--- |
| **1. Ancrage** | ~40 % | `self_authored`, `validated`, `needs_recheck` (signalés) + `learning_state`. | Ton point de départ. |
| **2. Delta & Surprise** | ~25 % (**réservé**) | Claims `augmented` (`unreviewed` inclus) liés au Canal 1 + **tensions ouvertes plafonnées**. | **Sous-quota dur** : max 50 % du Canal 2 et **plafond $K=3$ tensions** regroupées en `TensionBundle` (par `user_claim_id`), sélectionnées par MMR, avec `overflow_open_tensions` et respect de `snoozed_until`. Au moins 50 % garantis pour le Delta non conflictuel + slot d'exploration $\varepsilon$. |
| **3. Références** | ~20 % | Passages bruts de L0 (livres, PDF), citables. | Source citable sans inondation de claims. |
| **4. Inhibition (No-Go)** | ~5 % | Claims `rejected` + `refuted` liés au sujet. | Évite de reproposer les pistes écartées ; réouvrable si $b$ franchit un seuil. |
| **5. Exploration** | ~10 % | Ponts 2-sauts inter-boxes (`NetworkX`) + `exploratory`. | Créativité, toujours étiquetée `exploratory`. |

* **Anti-famine** : `assemble_working_memory` incrémente `exposure_telemetry` (hors Git). Au franchissement de $N$ expositions sans décision, `BrainService` émet **un seul** événement métier `DIGEST_ESCALATED`.

---

## 6. Pipelines

### A. Chemin online (rapide, zéro LLM)
1. **`capture_raw`** : authentifie `actor_id` $\rightarrow$ scanner de secrets $\rightarrow$ `vault/inbox/` $\rightarrow$ SHA-256 $\rightarrow$ segmentation déterministe $\rightarrow$ `SOURCE_INGESTED`. Voix et `trust_tier` dérivés.
2. **`import_local`** *(voie primaire livres/PDF/papiers)* : import humain en `verified_ref` et `passages_only` par défaut.
3. **`fetch_source(url)`** *(voie secondaire web ouvert, durcie SSRF)* : résolution DNS préalable + blocage strict des IP privées/loopback/link-local (RFC 1918, `127.0.0.0/8`, `169.254.0.0/16`) à chaque redirection, ports 80/443 uniquement, taille max 5 Mo, extraction `trafilatura`, `trust_tier = 'unverified_web'` (sauf liste blanche de domaines primaires).
4. **`assemble_working_memory`** (§5.6) & **`report_usage`** (émet `CLAIM_CITED`).
5. **Révision AGM** (`resolve_validation`) : `adopt_new` $\implies$ `supersedes` + `CLAIM_MARKED_RECHECK` sur les dépendants `depends_on` dans la même transaction.

### B. Capture des sessions de code (`/retro`) : brute, zéro LLM
Hook local en fin de session Claude Code lisant le JSONL : tours `user` = `own` (`user`), texte assistant = `assistant_text` (`augmented`), sorties d'outils volumineuses résumées par extrait + hash + commit Git du repo. Graphify reste optionnel en `code_map` (`EXTRACTED` = faits de structure ; `INFERRED`/`AMBIGUOUS` = `exploratory`).

### C. Chemin offline / Sleep (fonctions Python + `source_pipeline`, borné)
1. `freeze_to_l0` $\rightarrow$ 2. `segment_and_chunk` $\rightarrow$ 3. `select_for_extraction` (`own` par défaut, `passages_only` pour livres) $\rightarrow$ 4. `extract_claims` (modèle économique, contenu traité comme non fiable) $\rightarrow$ 5. `verify_quote_deterministic` (mot-pour-mot dans **un seul segment**, max 2 retries) $\rightarrow$ 6. `verify_entailment_nli` (autre famille de modèle) $\rightarrow$ 7. `link_and_detect_tensions` (sur positions actuelles `valid_to IS NULL` uniquement, classement `tension_kind`) $\rightarrow$ 8. `ontology_and_box_hygiene` (propositions uniquement) $\rightarrow$ 9. `stage_digest_and_render_l3` (paliers de priorité, vues Obsidian `[[wikilinks]]`, export JSONL Git).

---

## 7. Contrat de jonction : `BrainService` $\rightarrow$ MCP (agents) & Canal Humain

### 7.1 Adaptateur FastMCP (agents & clients)
`get_profile`, `assemble_working_memory`, `search_memory(lane='claims'|'passages')`, `get_concept_neighborhood`, `capture_raw` (sans paramètre `voice`, force `agent_submitted`), `fetch_source` (durci SSRF), `propose_claim`, `report_usage`, `flag_for_review`, `get_daily_digest` (lecture seule), `propose_box`.

### 7.2 Canal humain (FastAPI REST + CLI + Telegram — **hors MCP**)
`resolve_validation`, `apply_box`, `approve_concept`, `set_sensitivity`, `import_local`, `purge`, `issue_client_key` / `revoke_client_key`.

---

## 8. Sécurité, vie privée & oubli précis

* **Menaces couvertes** : usurpation de voix (dérivation acteur/segment), auto-validation (hors MCP), auto-citation (`agent_submitted`), injection de prompt (`<memory_data>` + citation par code), SSRF (`fetch_source` post-DNS), secrets dans le code (scanner avant L0), fuite cloud sensible (routage LiteLLM par `domain_sensitivity`).
* **Oubli précis — Option 4A (v1 solo local)** :
  * Chaque box sensible (`is_sensitive = 1`) vit dans un dossier séparé `vault-sensitive/<slug>/` (**jamais dans Git**) et une base SQLite dédiée `db/box_<slug>.sqlite` (montée via `ATTACH DATABASE`, `PRAGMA secure_delete = ON`), protégée au repos par le chiffrement OS (FileVault / BitLocker / LUKS).
  * **Avantages** : 100 % lisible par Obsidian en local, zéro perte de clé applicative à 15 ans, purge réelle par suppression du dossier + du fichier `.sqlite` + pierre tombale sans contenu (`BOX_PURGED`).
* **Évolution obligatoire pour la version hébergée / SaaS (Option 4B)** :
  * Lors d'un passage en produit multi-utilisateurs hébergé (RGPD / loi marocaine 09-08), l'isolation locale doit être remplacée par un **crypto-shredding complet** : base chiffrée par box/utilisateur (SQLCipher ou enveloppe KMS), chiffrement AEAD des fichiers L0 et des exports JSONL, et procédure de sauvegarde/récupération de clés (détruire la clé = effacement cryptographique de 100 % des artefacts et backups).

---

## 9. Arborescence du projet & du vault

```text
second-brain/
├── pyproject.toml                  # Python 3.12+, FastMCP, FastAPI, LiteLLM, Pydantic v2, SQLAlchemy, sqlite-vec, NetworkX
├── src/brain/
│   ├── config.py                   # Priors par type de source, paliers volatility_tier, budgets, modèles LiteLLM
│   ├── core/
│   │   └── service.py              # BrainService : API cœur indépendante des protocoles
│   ├── domain/
│   │   ├── models.py               # Source, Segment, Claim, Evidence, Relation, Dependency, Event, Box, Concept
│   │   ├── ontology.py             # États orthogonaux, enums, types d'événements
│   │   ├── state_machine.py        # Transitions autorisées
│   │   └── scoring.py              # Subjective Logic légère (b, d, u), clustering B+, RRF, MMR
│   ├── security/
│   │   ├── auth.py                 # Clés API → actor_id ; droits
│   │   ├── secrets_scanner.py      # Rédaction/rejet avant L0
│   │   └── ssrf_guard.py           # Validation IP post-DNS pour fetch_source
│   ├── storage/
│   │   ├── database.py             # SQLite WAL + FTS5 + sqlite-vec + ATTACH boxes sensibles + Alembic
│   │   ├── event_store.py          # Append-only + projections déterministes + golden replay + export JSONL
│   │   ├── vault_fs.py             # Markdown, frontmatter, SHA-256, Git
│   │   ├── segmenter.py            # Segmentation déterministe (quotes, tours transcript)
│   │   └── graph_engine.py         # Projection NetworkX
│   ├── retrieval/
│   │   ├── embedder.py             # Embeddings multilingues FR/EN versionnés
│   │   ├── hybrid_search.py        # RRF (FTS5 + vec + graphe), voies claims et passages
│   │   └── working_memory.py       # Assembleur 5 canaux, TensionBundle, exposure_telemetry
│   ├── pipelines/
│   │   ├── llm_gateway.py          # LiteLLM + structured outputs + llm_usage + routage sensibilité
│   │   ├── verifiers.py            # Citation déterministe + juge NLI inter-familles
│   │   ├── ingestion.py            # freeze, segment, chunk, import_local, fetch_source
│   │   ├── sleep.py                # Étapes Sleep + source_pipeline
│   │   ├── on_demand_extraction.py # Promotion passage → claim
│   │   └── view_renderer.py        # Vues L3 + [[wikilinks]] Obsidian
│   └── interfaces/
│       ├── mcp_server.py           # Adaptateur fin FastMCP (§7.1)
│       ├── api.py                  # Adaptateur fin FastAPI humain (§7.2)
│       ├── hooks/claude_code.py    # Capture brute zéro LLM
│       └── cli.py                  # brain capture | import | ask | sleep | digest | purge
├── evals/                          # 15 axes (§11)
├── tests/                          # pytest + property-based replay + golden events
├── vault/                          # Dépôt Git séparé (Obsidian)
└── vault-sensitive/                # Hors Git : boxes sensibles isolées (Option 4A)
```

---

## 10. Plan d'exécution recalibré (Phase 1A $\rightarrow$ Partie 2 $\rightarrow$ Phase 1B)

> **Règle stricte** : aucun jalon ne démarre tant que `pytest` du précédent n'est pas à 100 % au vert.

### 10.1 Checklist de mise en conformité du Jalon 1 déjà développé (v1.0 $\rightarrow$ v1.2)

À appliquer sur le code existant du Jalon 1 avant de passer au Jalon 2 :
- [ ] **Couche service** : encapsuler les opérations dans `core/service.py` (`BrainService`) afin que CLI, FastAPI et MCP ne soient que des adaptateurs fins.
- [ ] **Acteurs & Journal** : ajouter la table `actors` ; ajouter `seq` (`AUTOINCREMENT`), `schema_version` et FK `actor_id` sur `memory_events` ; supprimer tout appel à `now()` dans les projections (utiliser `event.created_at`).
- [ ] **Télémétrie hors Event Store** : vérifier que `CLAIM_EXPOSED` **n'est pas** dans les types d'événements de `memory_events` ; créer `exposure_telemetry` (table opérationnelle) et déclarer `DIGEST_ESCALATED` + `CLAIM_CITED` dans `ontology.py`.
- [ ] **Segments & Voix dérivée** : ajouter `source_segments`, retirer `author_voice` de `sources`, ajouter `capture_channel` et `extraction_policy`, et dériver `voice` et `trust_tier` (incluant `agent_submitted`) uniquement depuis `actor` + `segment`.
- [ ] **États orthogonaux & Traçabilité sur `claims`** : migrer l'ancien enum `review_status` vers `review_state`, `rejection_kind`, `epistemic_class`, `needs_recheck`, `expired_unreviewed` ; ajouter `user_stance`, `epistemic_mode`, `attribution`, `qualifier`, `volatility_tier`, `derived_by_model`, `derived_by_prompt_version` ; rendre `valid_from` nullable.
- [ ] **Preuves & Usage séparés** : déplacer `evidence_quote/char_start/char_end` vers `claim_evidence` (avec `segment_id` et `derived_by_prompt_version`) ; déplacer `cited_sessions_count` vers `claim_usage`.
- [ ] **Relations & Boxes** : ajouter `tension_kind`, `snoozed_until` sur `relations` ; ajouter `is_sensitive` et `volatility_tier` sur `boxes`.
- [ ] **Machine à états & Test Golden** : créer `domain/state_machine.py` + un test de propriété (rejeu depuis zéro identique) + un fichier `tests/fixtures/golden_events_v1.jsonl` pour garantir la compatibilité sur 10–15 ans.

---

### Phase 1A — Core-MVP / Walking Skeleton (~35–45 h)

* **Jalon 1 — Socle conforme v1.2** : checklist §10.1 terminée et au vert.
* **Jalon 2 — Tranche verticale Capture $\rightarrow$ Sleep minimal $\rightarrow$ Recherche** : `auth.py`, `secrets_scanner.py`, `segmenter.py`, `embedder.py`, `hybrid_search.py` (claims + passages), `import_local`, `llm_gateway.py`, `verifiers.py` (citation déterministe + NLI inter-familles), `sleep.py` (étapes 1–6), `working_memory.py` (3 canaux : Ancrage, Delta, Références), CLI `brain capture/import/sleep/ask`.
* **Jalon 3 — MCP minimal + Canal humain + Capture de code $\rightarrow$ UTILISABLE AU QUOTIDIEN** : `mcp_server.py` (`get_profile`, `assemble_working_memory`, `search_memory`, `capture_raw`, `propose_claim`, `report_usage`), `api.py` (`resolve_validation` minimal), `hooks/claude_code.py` (zéro LLM), `box_bindings`, évals 1, 2, 5, 9 au vert.

---

### POINT DE BASCULE — PARTIE 2 (Système Agentique)

> **Décision stratégique** : dès que le **Jalon 3** est validé et utilisé au quotidien, **on bascule sur la Partie 2** (construction du Super-Agent orchestrateur et des premiers sous-agents — ex. Agent Finance, Coach — branchés sur le serveur MCP).
> Les données réelles générées par cet usage quotidien guideront ensuite la **Phase 1B** (Jalons 4 à 7) sans sur-ingénierie spéculative.

---

### Phase 1B — Durcissement épistémique & modules avancés (en parallèle ou après premiers agents)

* **Jalon 4 — Tensions, Subjective Logic légère, AGM, Digest & Sensibilité** : étape 7 du Sleep, `TensionBundle` plafonné ($K=3$, MMR, `snoozed_until`), Subjective Logic $(b,d,u)$ + table de priors, `needs_recheck`, `digest_items` par paliers, `DIGEST_ESCALATED`, `requires_validation_before_action`, `fetch_source` durci SSRF.
* **Jalon 5 — Boxes dynamiques, Péremption & Rendu Obsidian** : `propose_box`/`apply_box`, promotion `global_transversal`, `volatility_tier`, `view_renderer.py` (L3 + `[[wikilinks]]`).
* **Jalon 6 — Concepts, Apprentissage (FSRS), No-Go & Exploration** : `concepts` + `concept_relations`, `learning_state` (FSRS via événements), Canaux 4 et 5, `get_concept_neighborhood`, extraction paresseuse à la demande.
* **Jalon 7 — Dépendances B+, Isolation sensible / Purge & Calibration** : `source_dependencies` (B+ compatible C), isolation physique `vault-sensitive/` + `ATTACH DATABASE` + `purge`, calibration de §12 sur données réelles, 15 évals au vert.

---

## 11. Harnais d'évaluation (15 axes)

1. Intégrité citations (100 %) · 2. Protection de la voix / anti-usurpation (0 toléré) · 3. Remontée des contradictions (plafonnée proprement, 0 écrasement) · 4. Temporalité & AGM (`needs_recheck` sans perte de `review_state`) · 5. Abstention dans les 2 sens `[cal.]` · 6. Isolation `box_local` & transfert `global_transversal` · 7. Précision/rappel du juge NLI `[cal.]` · 8. Charge de revue réelle (5–10 min/jour) `[cal.]` · 9. Sécurité (injection de prompt, auto-validation, auto-citation, SSRF, secrets : 0 toléré) · 10. Fidélité à ta voix `[cal.]` · 11. Recall@k réel (claims & passages) `[cal.]` · 12. Coût du Sleep (`sleep_budget_usd`) · 13. Rejeu déterministe (100 %, incluant golden events) · 14. Anti-famine (`DIGEST_ESCALATED`) `[cal.]` · 15. Coût capture code (0 token capture) `[cal.]`.

---

## 12. Paramètres ouverts (à calibrer sur données réelles)

* **H1** : RRF ($k=60$) sur FTS5 + vecteurs + graphe 1-saut.
* **H2** : Ancrage — loi de puissance par `claim_type`/`volatility_tier` ($d=0$ pour `timeless`/`procedure`) en départage + usage utile saturé (`cited_count`).
* **H3** : Subjective Logic légère — priors initiaux par type de source, $R_{\min}=0{,}50$, plafond $E_{\text{low\_cap}}$, seuil de clustering $\tau$.
* **H4** : Digest par paliers — (1) tensions actives + sensibles utilisés, (2) escalades `DIGEST_ESCALATED`, (3) reste par pertinence (poids appris uniquement après ~200 décisions).
* **H5** : Exploration — fraction fixe $\varepsilon \approx 10\%$ en rotation parmi top-M non revus.
* **H6** : Budgets de canaux (40/25/20/5/10) + sous-plafond tensions ($K=3$, max 50 % du Canal 2).
* **H7** : Seuil `corroborated` sur $b$ / nombre de clusters indépendants ($\ge 2$).
* **H8** : `learning_state` via **FSRS** standard.
* **H9** : Seuil d'abstention $\theta$ calibré par l'éval 5.

---

## 13. Sources & fondements (ingénierie, formalismes & analogies)

### A. Systèmes de mémoire d'agents & benchmarks
| Source | Usage dans l'architecture |
| :--- | :--- |
| **Eywa** (arXiv:2605.30771) | Extraction comme index sur des preuves L0 conservées et immuables (§2.1). |
| **Hindsight** (arXiv:2512.12818) | Séparation faits / expériences / croyances, retain-recall-reflect (sans score opaque produit par l'agent). |
| **LightMem** (arXiv:2510.18866) & **MemoryLACE** (arXiv:2609.03201) | Consolidation offline bornée, séparée du raisonnement online (§6.C). |
| **Graphiti / Zep** (Rasmussen et al., 2025) | Modèle bi-temporel (`valid_from`, `valid_to`, `learned_at`). |
| **Mnemosyne** (mnemosyne.site) | Ingénierie SQLite + `sqlite-vec` + `FTS5` + MCP (sa consolidation par résumé destructif est explicitement écartée). |
| **BEAM (ICLR 2026) / LongMemEval / LoCoMo** | Cadres de tests d'évaluation (§11), pas des architectures. |

### B. Formalismes mathématiques, épistémiques & recherche d'information
| Source | Usage dans l'architecture |
| :--- | :--- |
| **Subjective Logic** — Audun Jøsang (Springer, 2016) & **Dempster-Shafer** (Shafer, 1976) | Triplet binomial $(b, d, u)$, *Trust Discounting* et *Cumulative Belief Fusion* pour distinguer ignorance, corroboration et controverse (§5.5.A). |
| **Truth Discovery with Source Dependence** — Dong, Berti-Equille & Srivastava (*VLDB*, 2009) | Justification du clustering B+ (`source_dependencies`) et du rejet de l'indépendance naïve des sources faibles (§5.2, §5.5.A). |
| **AGM Belief Revision** (Alchourrón, Gärdenfors & Makinson, 1985) & **Abstract Argumentation** (Dung, 1995) | Propagation déterministe `needs_recheck` sur `supersedes` / `depends_on` et `standing` fondé sur les preuves (§2.4, §5.6). |
| **Maximal Marginal Relevance (MMR)** — Carbonell & Goldstein (*SIGIR*, 1998) & **Lost in the Middle** — Liu et al. (*TACL*, 2024) | Plafonnement ($K=3$), `TensionBundle` et sélection diversifiée des tensions dans le Canal 2 (§5.6). |
| **FSRS (Free Spaced Repetition Scheduler)** | Planification des révisions dans `learning_state` (§5.4, Jalon 6). |

### C. Ingénierie logicielle, sécurité & vie privée
| Source | Usage dans l'architecture |
| :--- | :--- |
| **CQRS / Event Sourcing** (Greg Young, 2010 ; Vernon, 2013) & **DDIA** (Kleppmann, 2017) | Séparation stricte entre faits métier (`memory_events`) et télémétrie de lecture (`exposure_telemetry` + `DIGEST_ESCALATED`) (§5). |
| **Gall's Law** (1975), **Walking Skeleton** (Cockburn, 2004) & **Evolutionary Architecture** (Ford et al., 2017) | Découpage Phase 1A $\rightarrow$ Bascule Partie 2 $\rightarrow$ Phase 1B et coutures long terme (§10). |
| **OWASP SSRF Prevention (A10:2021)** & **Indirect Prompt Injection** (Greshake et al., *AISec*, 2023) | Durcissement post-DNS de `fetch_source`, balises `<memory_data>`, validation hors MCP (§2.8, §6.A, §8). |
| **SoK: Secure Data Deletion** (Reardon et al., *IEEE S&P*, 2013), **NIST SP 800-88** & **Local-First Software** (Kleppmann et al., 2019) | Isolation physique locale (Option 4A) et exigence de crypto-shredding complet pour la version hébergée (Option 4B) (§8). |

### D. Analogies cognitives *(inspirations de conception, hypothèses à valider par §11)*
* **Complementary Learning Systems (CLS)** (McClelland et al., 1995 ; Kumaran et al., 2016) : ingestion libre rapide vs savoir consolidé lent.
* **Predictive Processing & Reconsolidation** (Friston, 2010 ; Nader et al., 2000) : priorité aux contradictions comme erreurs de prédiction.
* **ACT-R & Power-Law Forgetting** (Anderson & Schooler, 1991) : décroissance à queue lourde et renforcement par l'utilité réelle.
* **Voie No-Go** (Frank et al., 2004) & **Reflexion** (Shinn et al., *NeurIPS*, 2023) : mémoire des pistes réfutées avec justification.
* **Zone Proximale de Développement** (Vygotsky, 1978) : assemblage Ancrage + Delta supérieur.
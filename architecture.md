# Architecture Technique — Second Brain Core (Partie 1)

> **Destination** : Spécification d'architecture de référence pour l'implémentation (Hydrogen).
> **Périmètre** : **Partie 1 — Le socle Mémoire (Second Brain Core)**.
> **Hors périmètre immédiat** : **Partie 2 — Système Agentique** (Super-Agent orchestrateur, usine à agents, sous-agents spécialisés). La Partie 2 se branchera exclusivement sur le contrat **Serveur MCP** défini en Section 6.

---

## 1. Vision & Découpage en 2 Parties

Le projet est conçu comme un **système de mémoire personnel à vie**, indépendant des modèles LLM et des outils clients :

* **Partie 1 — Second Brain Core (ce document)** : moteur de mémoire à 4 niveaux, stockage hybride (Vault Obsidian + SQLite Event Sourcing), graphe épistémique, Boxes dynamiques, ontologie induite par l'usage, pipeline d'ingestion/consolidation (*Sleep*), recherche hybride et **Serveur MCP**.
* **Partie 2 — Système Agentique (futur)** : un **Super-Agent Orchestrateur** qui pilote des sous-agents spécialisés (ex. Agent Finance, Coach Sport/Nutrition, Veille) et des agents externes (ex. **Claude Code**, Antigravity). Tous lisent et **alimentent** la mémoire partagée exclusivement via le Serveur MCP de la Partie 1.

---

## 2. Principes Fondateurs Non Négociables

1. **Preuves immuables, tout le reste dérivé** : aucune donnée brute (L0) n'est jamais écrasée ni remplacée par un résumé LLM. Toute synthèse (L3) est régénérable depuis L1/L0 avec citations exactes. Cela élimine la dérive vers une « moyenne » impersonnelle.
2. **Séparation stricte des deux voix (`user` vs `augmented`)** :
   * `voice = "user"` : tes propres mots, réflexions, décisions et notes. Stockés *verbatim*, autorité maximale. Un agent ne peut jamais écraser une affirmation utilisateur.
   * `voice = "augmented"` : connaissances issues de livres, papiers, web, Claude Code ou futurs sous-agents. Toujours sourcées et citées.
3. **Zéro bottleneck humain + Alignement à l'usage (*Just-in-Time*)** :
   * L'humain ne bloque pas l'ingestion : les connaissances augmentées passent par une double vérification automatique (citation exacte + NLI cross-modèle) et deviennent **immédiatement utilisables** avec le statut `unvalidated`.
   * Quand le sujet revient sur la table (dans une requête ou une session de travail), le système remonte explicitement les claims `unvalidated` et les éventuelles **tensions** (contradictions avec ta voix) afin que tu prennes connaissance, alignes ta compréhension et valides/tranches d'un geste.
   * Un digest quotidien plafonné (budget **5–10 min/jour**, max 15–20 items) permet de traiter les tensions prioritaires en asynchrone.
4. **Boxes dynamiques (Contexte isolé) + « Bigger Picture » (Savoir transversal)** :
   * Aucune taxonomie personnelle codée en dur (seuls 3 invariants système : `self/`, `inbox/`, `archive/`).
   * Les **Boxes** (ex. `work-1glink`, `project-second-brain`, `study-finance`) sont créées dynamiquement sur proposition du *Sleep*.
   * Chaque affirmation a une portée explicite :
     * `scope = "box_local"` : décisions, tâches, contexte spécifique à cette Box. **Isolé** : ne pollue pas les autres Boxes.
     * `scope = "global_transversal"` : concepts, principes, solutions techniques réutilisables. Alimente la **Bigger Picture** globale du Second Brain et survit même si la Box d'origine est archivée ou supprimée.
5. **Vault Obsidian natif & compatible Graph View** :
   * Les fichiers Markdown (L0 sources + L3 vues générées) vivent dans un dépôt Git compatible Obsidian.
   * Le moteur de rendu L3 génère automatiquement des `[[wikilinks]]` normalisés entre concepts, Boxes et sources afin que le **Graph View natif d'Obsidian** reflète le graphe épistémique L2.

---

## 3. Architecture Cognitive à 4 Niveaux (Non-Destructive)

Les 4 niveaux représentent des **états de cycle de vie**, pas une compression destructive. Les quotas s'appliquent uniquement à la mémoire chaude (contexte assemblé, index prioritaire, file de revue), jamais à ce qui est conservé. « Descendre » d'un niveau signifie **promouvoir par référence** vers une preuve L0 immuable.

```text
[CAPTURES : Toi (verbatim), Claude Code (/retro), Livres/PDF, Futurs Sous-Agents]
                                  │
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 2 — MÉMOIRE DE SESSION (Buffer Court Terme)                      │
│ • `vault/inbox/` (Markdown brut horodaté) + table `session_buffer`      │
│ • Durée : session en cours → figé vers L0 au Sleep ou à l'ingestion     │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Immutabilité + Hash SHA-256 + Git
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 3 — MÉMOIRE ÉPISODIQUE (L0 Sources Immuables + Event Log)        │
│ • `vault/sources/YYYY/MM/` : Markdown append-only, jamais modifié       │
│ • `memory_events` (SQLite + export JSONL Git) : journal complet         │
│ • Refroidissement progressif au rappel (jamais supprimé)                │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Pipeline LangGraph (Offline / Sleep)
                                  │ Extraction + Citation exacte + NLI
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 4 — MÉMOIRE SÉMANTIQUE & PROCÉDURALE (L1 Claims + L2 Graphe)     │
│ • Claims atomiques avec pointeur L0 + citation exacte                   │
│ • Voix séparées (`user` vs `augmented`) + Arêtes typées + Tensions      │
│ • Boxes (`box_local`) + Bigger Picture (`global_transversal`)           │
│ • L3 Views (`vault/boxes/`, `vault/concepts/`) : Markdown + [[links]]   │
└─────────────────────────────────┬───────────────────────────────────────┘
                                  │ Assemblage déterministe (Zéro LLM)
                                  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ NIVEAU 1 — MÉMOIRE DE TRAVAIL (Working Memory — Éphémère)               │
│ Assemblée à la volée sous budget de tokens strict :                     │
│ Profil noyau + Box active + Top-K Claims pondérés + Tensions actives    │
│ + Citations L0 verbatim + Prompts de validation à l'usage.              │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 4. Choix Technologiques & Justifications

| Composant | Technologie retenue | Justification |
| :--- | :--- | :--- |
| **Langage & Validation** | Python 3.12+, Pydantic v2, Typer | Écosystème IA/MCP mature, validation stricte des schémas JSON/événements. |
| **Stockage L0 & L3** | Fichiers Markdown + Git (Vault Obsidian) | Lisibilité sur des décennies, propriété totale des données, diffs Git, Graph View Obsidian natif via `[[wikilinks]]`. |
| **Stockage L1/L2 & État** | SQLite (mode WAL) + SQLAlchemy 2.0 + Alembic | Transactions ACID (valider + lier en une opération atomique), écritures concurrentes multi-agents, zéro infra lourde. Repository Pattern prêt pour une migration PostgreSQL + `pgvector` si passage multi-utilisateurs. |
| **Recherche Hybride** | SQLite `FTS5` (BM25) + `sqlite-vec` + `NetworkX` | Fusion RRF (lexical + sémantique multilingue FR/EN) + traversées multi-sauts en RAM via `NetworkX` sans la lourdeur RAM/JVM de Neo4j. |
| **Pipelines Offline / Sleep** | **LangGraph** | Utilisé **uniquement** pour les graphes d'états cycliques asynchrones (Extraction → Vérification citation → Retry → NLI → Tensions → Digest). Offre checkpointing, reprise sur erreur et prépare le runtime de la Partie 2. **Jamais utilisé sur le chemin Online (Recall).** |
| **Abstraction LLM** | **LiteLLM** | Indépendance totale vis-à-vis des fournisseurs (DeepSeek, Gemini, Claude, Kimi, local) + suivi centralisé des coûts dans `llm_usage`. |
| **Interface de jonction** | **FastMCP** (MCP) + **FastAPI** (REST léger) | FastMCP connecte nativement Claude Code, Antigravity et le futur Super-Agent. FastAPI sert le digest/validation rapide (Telegram/UI future). |

---

## 5. Modèle de Données (Event Sourcing + Projections SQLite)

La table `memory_events` est la **source de vérité append-only de l'état** (exportée chaque nuit en JSONL dans Git). Toutes les autres tables sont des projections transactionnelles reconstructibles en rejouant le journal.

```sql
-- 1. JOURNAL D'ÉVÉNEMENTS (Append-Only — Source de vérité de l'état)
CREATE TABLE memory_events (
    event_id        TEXT PRIMARY KEY,       -- UUIDv7
    event_type      TEXT NOT NULL,          -- SOURCE_INGESTED, CLAIM_PROPOSED, CLAIM_VALIDATED,
                                            -- CLAIM_REJECTED, RELATION_CREATED, TENSION_RESOLVED,
                                            -- BOX_CREATED, BOX_ARCHIVED, CLAIM_PROMOTED_GLOBAL,
                                            -- CONCEPT_MERGED
    actor_id        TEXT NOT NULL,          -- 'user', 'sleep_worker', 'agent:finance', 'mcp:claude_code'
    payload_json    TEXT NOT NULL,
    created_at      TEXT NOT NULL           -- ISO-8601 UTC
);

-- 2. L0 : SOURCES IMMUABLES (Pointeurs vers vault/sources/)
CREATE TABLE sources (
    source_id       TEXT PRIMARY KEY,
    file_path       TEXT NOT NULL UNIQUE,   -- relatif à vault/sources/
    sha256_hash     TEXT NOT NULL,          -- vérifié à la lecture/démarrage
    source_type     TEXT NOT NULL,          -- 'user_note', 'voice_transcript', 'book_chapter', 'code_retro', 'agent_report', 'web_clip'
    author_voice    TEXT NOT NULL,          -- 'user' | 'augmented'
    box_id          TEXT REFERENCES boxes(box_id),
    trust_tier      TEXT NOT NULL,          -- 'user_verbatim', 'verified_ref', 'unverified_web'
    captured_at     TEXT NOT NULL
);

-- 3. L1 : AFFIRMATIONS ATOMIQUES (Claims)
CREATE TABLE claims (
    claim_id            TEXT PRIMARY KEY,
    claim_text          TEXT NOT NULL,
    claim_type          TEXT NOT NULL,      -- 'fact', 'position', 'procedure', 'event', 'preference', 'decision', 'gap'
    voice               TEXT NOT NULL,      -- 'user' | 'augmented'
    author_id           TEXT NOT NULL,      -- 'user' | 'agent:finance' | 'mcp:claude_code' | 'book:...'
    source_id           TEXT NOT NULL REFERENCES sources(source_id),
    evidence_quote      TEXT NOT NULL,      -- extrait EXACT vérifié dans le fichier L0
    evidence_char_start INTEGER NOT NULL,
    evidence_char_end   INTEGER NOT NULL,
    box_id              TEXT REFERENCES boxes(box_id),
    scope               TEXT NOT NULL DEFAULT 'box_local', -- 'box_local' | 'global_transversal'
    domain_sensitivity  TEXT NOT NULL DEFAULT 'normal',    -- 'normal' | 'sensitive' (santé, finance, archi critique)
    review_status       TEXT NOT NULL,      -- 'user_verbatim' | 'validated' | 'unvalidated' | 'rejected' | 'expired_unreviewed'
    valid_from          TEXT NOT NULL,
    valid_to            TEXT,               -- NULL si toujours valide
    learned_at          TEXT NOT NULL,
    access_count        INTEGER NOT NULL DEFAULT 0,
    last_accessed_at    TEXT
);

-- 4. L2 : GRAPHE ÉPISTÉMIQUE (Arêtes typées + Tensions)
CREATE TABLE relations (
    relation_id     TEXT PRIMARY KEY,
    from_claim_id   TEXT NOT NULL REFERENCES claims(claim_id),
    to_claim_id     TEXT NOT NULL REFERENCES claims(claim_id),
    relation_type   TEXT NOT NULL,          -- 'supports' | 'contradicts' | 'refines' | 'supersedes' | 'depends_on'
    rationale       TEXT NOT NULL,
    is_tension      INTEGER NOT NULL DEFAULT 0,
    tension_status  TEXT,                   -- 'open' | 'resolved_keep_user' | 'resolved_adopt_new' | 'resolved_coexist'
    created_at      TEXT NOT NULL
);

-- 5. BOXES DYNAMIQUES & ONTOLOGIE INDUITE
CREATE TABLE boxes (
    box_id          TEXT PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,   -- ex: 'work-1glink', 'study-finance'
    display_name    TEXT NOT NULL,
    status          TEXT NOT NULL,          -- 'proposed' | 'active' | 'cooled' | 'archived' | 'deleted'
    created_at      TEXT NOT NULL
);

CREATE TABLE concepts (
    concept_id      TEXT PRIMARY KEY,
    canonical_name  TEXT NOT NULL UNIQUE,
    aliases_json    TEXT NOT NULL DEFAULT '[]',
    external_uri    TEXT,                   -- optionnel (Wikidata / taxonomie)
    status          TEXT NOT NULL           -- 'proposed' | 'validated'
);

CREATE TABLE claim_concepts (
    claim_id        TEXT NOT NULL REFERENCES claims(claim_id),
    concept_id      TEXT NOT NULL REFERENCES concepts(concept_id),
    PRIMARY KEY (claim_id, concept_id)
);

-- 6. ÉTAT D'APPRENTISSAGE & SUIVI DES COÛTS LLM
CREATE TABLE learning_state (
    concept_id      TEXT PRIMARY KEY REFERENCES concepts(concept_id),
    mastery_level   TEXT NOT NULL,          -- 'seen' | 'understood' | 'mastered' | 'gap'
    error_count     INTEGER NOT NULL DEFAULT 0,
    next_review_at  TEXT,
    ease_factor     REAL NOT NULL DEFAULT 2.5
);

CREATE TABLE llm_usage (
    usage_id        TEXT PRIMARY KEY,
    pipeline_name   TEXT NOT NULL,
    model_id        TEXT NOT NULL,
    tokens_in       INTEGER NOT NULL,
    tokens_cached   INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL,
    cost_usd        REAL NOT NULL,
    created_at      TEXT NOT NULL
);
```

> **Tables virtuelles associées** : `claims_fts` (`FTS5` sur `claim_text` et `evidence_quote`) et `claims_vec` (`sqlite-vec` avec embeddings multilingues FR/EN).

### Formule de Poids Déterministe $W(c)$

Aucun LLM n'invente de score opaque. Le poids d'un claim est recalculé de manière déterministe et explicable :

$$W(c) = A(\text{voice}, \text{status}) \times (1 + 0.15 \cdot \ln(1 + N_{\text{indep}})) \times (1 + 0.1 \cdot \ln(1 + \text{access\_count})) \times e^{-\lambda \cdot \Delta t} \times P_{\text{tension}}$$

* **Autorité $A$** : `user_verbatim` = $1.0$, `augmented + validated` = $0.85$, `augmented + unvalidated` = $0.45$, `rejected` = $0.0$.
* **$N_{\text{indep}}$** : nombre de sources indépendantes reliées par `supports`.
* **Refroidissement $e^{-\lambda \cdot \Delta t}$** : décroissance plus rapide pour `event` que pour `position` ou `procedure`.
* **Pénalité de tension $P_{\text{tension}}$** : $0.65$ si le claim a une contradiction ouverte (`tension_status = 'open'`), forçant la remontée de la tension dans la Mémoire de Travail.

---

## 6. Pipelines : Online (Déterministe) vs. Offline / Sleep (LangGraph)

### A. Chemin Online (Rapide, Zéro LLM)
1. **Capture (`capture_raw`)** : écriture immédiate dans `vault/inbox/`, calcul SHA-256, événement `SOURCE_INGESTED`. Si `voice == "user"`, indexation immédiate dans `FTS5` + `sqlite-vec`.
2. **Assemblage Mémoire de Travail (`assemble_working_memory`)** :
   * Filtrage de portée strict : retourne les claims de la `active_box` (`scope = 'box_local'`) **+** les claims de la Bigger Picture (`scope = 'global_transversal'`). Les claims `box_local` des autres Boxes sont **exclus**.
   * Recherche hybride RRF (`FTS5` + `sqlite-vec` + expansion 1-saut `NetworkX`).
   * Re-classement par $W(c)$ sous budget de tokens strict.
   * Remontée explicite dans `validation_prompts` de tout claim `unvalidated` utilisé et de toute `open_tension` liée (mécanisme d'alignement à l'usage).
   * Flag `insufficient_evidence = true` si le meilleur score passe sous le seuil calibré.

### B. Chemin Offline / Sleep (Graphe LangGraph Borné)
Traite uniquement les nouvelles sources depuis le dernier run :
1. **`freeze_to_l0`** *(déterministe)* : déplace `inbox/` → `vault/sources/YYYY/MM/`, vérifie/stocke le hash SHA-256, commit Git.
2. **`extract_claims`** *(modèle économique via LiteLLM)* : extrait claims JSON (Pydantic), citation exacte, `scope` suggéré (`box_local` vs `global_transversal`), concepts candidats.
3. **`verify_quote_deterministic`** *(Python pur, zéro LLM)* : vérifie que `evidence_quote` existe mot-pour-mot dans le fichier L0. En cas d'échec, boucle vers `extract_claims` (max 2 retries).
4. **`verify_entailment_nli`** *(modèle d'une **autre famille**)* : vérifie que la citation soutient strictement le claim sans extrapolation. Rejette les hallucinations en log d'audit.
5. **`link_and_detect_tensions`** : relie le claim aux claims proches (`supports`, `contradicts`, `refines`, `supersedes`, `depends_on`). Toute contradiction avec un claim `user` crée une `open_tension` sans rien écraser.
6. **`ontology_and_box_hygiene`** : propose la création de nouvelles Boxes ou fusions de concepts (jamais appliquées sans validation).
7. **`stage_digest_and_render_l3`** :
   * Plafonne le digest quotidien à 15–20 décisions prioritaires (tensions d'abord) ; l'excédent passe en `expired_unreviewed`.
   * Régénère les vues Markdown L3 dans `vault/boxes/` et `vault/concepts/` avec `[[wikilinks]]` Obsidian et exporte le delta JSONL de `memory_events` dans Git.

---

## 7. Contrat de Jonction : Serveur MCP (Partie 1 ↔ Partie 2)

Interface unique exposée par **FastMCP** pour le Super-Agent, Claude Code, Antigravity et les futurs sous-agents :

| Outil MCP | Description & Contrainte de Sécurité |
| :--- | :--- |
| `get_profile(domains?: list[str])` | Retourne le profil noyau (<800 tokens) + sous-profils demandés. |
| `assemble_working_memory(query, active_box?, token_budget=4000)` | Assemble la Mémoire de Travail (Niveau 1) : claims filtrés (`active_box` + `global_transversal`), voix explicite, citations L0, tensions ouvertes, `validation_prompts` et `insufficient_evidence`. |
| `search_memory(query, filters?)` | Recherche hybride pure (zéro LLM) filtrable par `voice`, `box_id`, `scope`, `claim_type`, `review_status`, dates. |
| `get_concept_neighborhood(concept, depth=2)` | Traversée `NetworkX` sur le graphe L2 (prérequis, contradictions, liens transverses). |
| `capture_raw(content, source_type, voice, box_id?, metadata?)` | Permet à l'utilisateur, Claude Code (`/retro`) ou un sous-agent d'injecter une source brute dans `inbox/`. |
| `propose_claim(claim_payload, source_id, evidence_quote)` | **Seule porte d'écriture sémantique pour les agents.** Exige une citation vérifiée en L0 et crée un claim `unvalidated` (ou `open_tension`). Aucun agent ne peut valider. |
| `resolve_validation(item_id, decision, rationale?)` | **Strictement réservé à l'action humaine** (à l'usage ou via digest) : `validate`, `reject`, `keep_user`, `adopt_new`, `coexist`, `promote_global`. |
| `get_daily_digest(limit=20)` | File priorisée des validations et tensions pour la revue quotidienne (5–10 min). |
| `manage_box(action, slug, promote_claim_ids?)` | Crée, refroidit ou archive une Box en promouvant les savoirs transversaux en `global_transversal`. |

---

## 8. Arborescence du Projet & du Vault Obsidian

```text
second-brain/
├── pyproject.toml                  # Python 3.12+, FastMCP, LangGraph, LiteLLM, Pydantic v2, SQLAlchemy, sqlite-vec, NetworkX
├── .env.example
├── src/brain/
│   ├── config.py
│   ├── domain/
│   │   ├── models.py               # Modèles Pydantic (Source, Claim, Relation, Event, Box, Concept)
│   │   ├── ontology.py             # Squelette épistémique fixe & transitions autorisées
│   │   └── weighting.py            # Calcul déterministe de W(c)
│   ├── storage/
│   │   ├── database.py             # SQLite WAL + FTS5 + sqlite-vec + Alembic
│   │   ├── event_store.py          # Append-only log + projections + export JSONL
│   │   ├── vault_fs.py             # Markdown, frontmatter YAML, SHA-256, Git
│   │   └── graph_engine.py         # Projection NetworkX construite depuis `relations`
│   ├── retrieval/
│   │   ├── embedder.py             # Embeddings multilingues (FR/EN)
│   │   ├── hybrid_search.py        # RRF (FTS5 + sqlite-vec + Graph 1-hop) + isolation Box
│   │   └── working_memory.py       # Assembleur Niveau 1 sous budget de tokens
│   ├── pipelines/                  # LangGraph (Offline / Async uniquement)
│   │   ├── llm_gateway.py          # LiteLLM + structured outputs + logging `llm_usage`
│   │   ├── verifiers.py            # Vérificateur de citation déterministe + juge NLI cross-modèle
│   │   ├── ingestion_graph.py      # Ingestion de documents/livres/sessions
│   │   ├── sleep_graph.py          # Consolidation nocturne & digest
│   │   └── view_renderer.py        # Générateur Markdown L3 + [[wikilinks]] Obsidian
│   └── interfaces/
│       ├── mcp_server.py           # Serveur FastMCP (contrat Partie 1 <-> Partie 2)
│       ├── api.py                  # FastAPI (digest, validation rapide)
│       └── cli.py                  # CLI Typer (`brain capture`, `brain ask`, `brain sleep`, `brain digest`)
├── evals/                          # Harnais de tests inspiré de BEAM
│   ├── datasets/                   # Jeux de tests : abstention, contradictions, temporalité, isolation Box
│   └── run_evals.py
├── tests/                          # Tests pytest (SQLite in-memory)
└── vault/                          # Dépôt Git séparé (Vault Obsidian)
    ├── self/
    │   ├── profile.md              # Noyau < 800 tokens
    │   └── health.md               # Isolé, chargé sur demande explicite
    ├── inbox/                      # Niveau 2 : captures brutes
    ├── sources/                    # Niveau 3 (L0) : immuables, classés par YYYY/MM/
    ├── boxes/                      # Vues L3 par Box dynamique (avec [[wikilinks]])
    ├── concepts/                   # Vues L3 de la Bigger Picture globale (avec [[wikilinks]])
    ├── events_backup/              # Exports JSONL quotidiens de `memory_events`
    └── archive/
```

---

## 9. Plan d'Exécution par Jalons (Instructions pour Hydrogen)

> **Règle stricte** : Ne jamais démarrer un jalon tant que la suite `pytest` du jalon précédent n'est pas 100 % au vert.

### Jalon 1 — Socle Domaine, Event Store & Vault L0
* Initialiser `pyproject.toml`, `domain/models.py`, `domain/ontology.py`, `storage/database.py` (SQLite WAL + migrations), `storage/event_store.py` et `storage/vault_fs.py` (SHA-256 + commits Git).
* **Critère de fin** : ingérer une note brute, la figer en L0, créer/valider un claim par événement, rejouer `memory_events` depuis zéro et obtenir exactement le même état SQLite.

### Jalon 2 — Indexation Hybride, Isolation Box, Graphe & Niveau 1
* Implémenter `FTS5` + `sqlite-vec`, `graph_engine.py` (`NetworkX`), `domain/weighting.py`, `retrieval/hybrid_search.py` et `retrieval/working_memory.py` + CLI `brain ask`.
* **Critère de fin** : tests prouvant que `box_local` d'une Box A ne fuite pas dans une Box B, que `global_transversal` remonte partout, que $W(c)$ priorise `user_verbatim` > `validated` > `unvalidated`, et que `insufficient_evidence` se déclenche hors corpus.

### Jalon 3 — Pipelines LangGraph (Ingestion + Sleep + Rendu Obsidian)
* Implémenter `llm_gateway.py` (LiteLLM + `llm_usage`), `verifiers.py` (citation déterministe + NLI cross-modèle), `ingestion_graph.py`, `sleep_graph.py` et `view_renderer.py` (vues L3 avec `[[wikilinks]]`).
* **Critère de fin** : lancer `brain sleep` sur 5 notes contenant une contradiction avec une note `user` ; vérifier le retry automatique en cas de fausse citation, la création de l'`open_tension`, le digest plafonné et la génération des fichiers Obsidian reliés par `[[wikilinks]]`.

### Jalon 4 — Serveur MCP & Harnais d'Évaluation (BEAM-inspired)
* Implémenter `interfaces/mcp_server.py` (FastMCP exposant les 9 outils), la CLI `brain digest` et `evals/run_evals.py` (5 axes : 100 % intégrité citations, protection de la voix, temporalité, abstention < 5 % faux positifs, transfert inter-Boxes).
* **Critère de fin** : connexion réussie du serveur MCP depuis un client externe (Claude Code / Antigravity), cycle complet `capture_raw` → `sleep` → `assemble_working_memory` → `resolve_validation`, et passage au vert de `evals/run_evals.py`.
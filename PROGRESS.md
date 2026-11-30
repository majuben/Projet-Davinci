# Suivi d'Avancement — Second Brain Core

Ce document suit l'avancement réel de l'implémentation par rapport à la spécification [architecture.md](architecture.md) *(conservée intacte)*.

---

## 🧭 Vue globale des Jalons

| Jalon | Description | Statut | Suite `pytest` |
| :--- | :--- | :--- | :--- |
| **Jalon 1** | Socle Domaine, Event Store & Vault L0 | ✅ **Validé** | 17 / 17 passés |
| **Jalon 2** | Indexation Hybride (`FTS5` + `sqlite-vec`), `NetworkX`, $W(c)$ & Niveau 1 | ⏳ En attente de démarrage | — |
| **Jalon 3** | Pipelines LangGraph (`Ingestion` + `Sleep`), Vérificateurs & Rendu Obsidian L3 | ⏳ À venir | — |
| **Jalon 4** | Serveur MCP (`FastMCP`), CLI `brain digest` & Harnais d'évaluations BEAM | ⏳ À venir | — |

---

## ✅ Jalon 1 — Socle Domaine, Event Store & Vault L0

### Étapes réalisées
* **Étape 1.1 — Squelette & Configuration** :
  * [pyproject.toml](pyproject.toml), [.env.example](.env.example), [.gitignore](.gitignore) (ignore `vault/`, `.venv/`, `*.db*`).
  * [src/brain/config.py](src/brain/config.py) : `BrainSettings` (chemins Vault, SQLite, auto-commit Git, budgets cognitifs).
* **Étape 1.2 — Modèles du Domaine & Ontologie Épistémique** :
  * [src/brain/domain/ontology.py](src/brain/domain/ontology.py) : enums alignés sur la Section 5, générateur UUIDv7, transitions d'états autorisées, séparation stricte `user` vs `augmented`, garde-fous empêchant tout acteur non humain (`agent:*`, `mcp:*`, `sleep_worker`) de valider, rejeter, résoudre une tension ou usurper la voix `user`.
  * [src/brain/domain/models.py](src/brain/domain/models.py) : `MemoryEvent`, `Source`, `Claim`, `Relation`, `Box`, `Concept`, `LearningState`, `LLMUsage` avec horodatage système local (`system_now()`).
* **Étape 1.3 — Base SQLite WAL, Migrations Alembic & Event Store** :
  * [src/brain/storage/database.py](src/brain/storage/database.py) : les 9 tables ORM SQLAlchemy 2.0 + pragmas SQLite (`WAL`, `foreign_keys=ON`, `synchronous=NORMAL`, `busy_timeout=5000`).
  * [migrations/versions/0001_initial_schema.py](migrations/versions/0001_initial_schema.py) : migration initiale Alembic.
  * [src/brain/storage/event_store.py](src/brain/storage/event_store.py) : journal append-only `memory_events`, projections transactionnelles ACID, détection automatique d'`open_tension` sur contradiction avec un claim `user`, `rebuild_projections()` (replay complet depuis zéro), export/import JSONL.
* **Étape 1.4 — Vault Obsidian L0, SHA-256 & Dépôt Git séparé** :
  * [src/brain/storage/vault_fs.py](src/brain/storage/vault_fs.py) : initialisation de l'arborescence (`self/`, `inbox/`, `sources/`, `boxes/`, `concepts/`, `events_backup/`, `archive/`) avec dépôt Git séparé, capture brute en `inbox/`, figeage immuable vers `sources/YYYY/MM/` avec hash SHA-256 + commit Git, localisation exacte de citations et vérification d'intégrité, export JSONL vers `events_backup/`.

### Critère de fin vérifié
* **Tests exécutés** : `pytest` (`17 passed in 6.28s`), `ruff check src tests migrations` (`All checks passed!`).
* **Scénario validé** ([tests/test_vault_and_milestone1.py](tests/test_vault_and_milestone1.py)) : capture brute $\rightarrow$ figeage L0 + commit Git $\rightarrow$ `SOURCE_INGESTED` $\rightarrow$ `CLAIM_PROPOSED` avec offsets exacts $\rightarrow$ `CLAIM_VALIDATED` $\rightarrow$ `rebuild_projections()` produisant un état SQLite 100 % identique + vérification SHA-256.

---

## ⏳ Prochains Jalons (Reste à faire vs `architecture.md`)

### Jalon 2 — Indexation Hybride, Isolation Box, Graphe & Niveau 1
* `src/brain/domain/weighting.py` : formule déterministe $W(c)$.
* `src/brain/storage/graph_engine.py` : projection `NetworkX` depuis `relations`.
* `src/brain/retrieval/embedder.py` : embeddings multilingues FR/EN locaux.
* `src/brain/retrieval/hybrid_search.py` : `FTS5` (BM25) + `sqlite-vec` + RRF + expansion 1-saut + isolation stricte `box_local` vs `global_transversal`.
* `src/brain/retrieval/working_memory.py` : assembleur Niveau 1 sous budget de tokens + `validation_prompts` + `insufficient_evidence`.
* `src/brain/interfaces/cli.py` : commande `brain ask` (et `brain capture`).

### Jalon 3 — Pipelines LangGraph (Ingestion + Sleep + Rendu Obsidian)
* `src/brain/pipelines/llm_gateway.py` : LiteLLM + sorties structurées + suivi `llm_usage`.
* `src/brain/pipelines/verifiers.py` : vérification déterministe de citation + juge NLI cross-modèle.
* `src/brain/pipelines/ingestion_graph.py` & `sleep_graph.py` : graphes d'états LangGraph bornés.
* `src/brain/pipelines/view_renderer.py` : génération Markdown L3 dans `vault/boxes/` et `vault/concepts/` avec `[[wikilinks]]`.

### Jalon 4 — Serveur MCP & Harnais d'Évaluation (BEAM-inspired)
* `src/brain/interfaces/mcp_server.py` : serveur `FastMCP` exposant les 9 outils du contrat Partie 1 $\leftrightarrow$ Partie 2.
* `src/brain/interfaces/api.py` : API `FastAPI` légère pour le digest/validation rapide.
* CLI `brain sleep` & `brain digest`.
* `evals/datasets/` & `evals/run_evals.py` : 5 axes de test (intégrité citations 100 %, protection voix `user`, temporalité, abstention < 5 % faux positifs, transfert inter-Boxes).

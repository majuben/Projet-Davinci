# Suivi d'Avancement — Second Brain Core (v1.2.1)

Ce document suit l'avancement réel de l'implémentation par rapport à la spécification [architecture.md](architecture.md) **(v1.2.1)** *(conservée intacte)*.

---

## 🧭 Vue globale (Phase 1A $\rightarrow$ Bascule Partie 2 $\rightarrow$ Phase 1B)

| Phase / Jalon | Périmètre | Statut | Suite `pytest` |
| :--- | :--- | :--- | :--- |
| **Phase 1A — Jalon 1 (v1.2.1)** | Socle Domaine, Machine à états, 23 tables SQLite, Event Store, Silos sensibles, Vault L0, `BrainService`, Golden & Propriété | ✅ **Validé (100 %)** | 27 / 27 passés |
| **Phase 1A — Jalon 2** | Tranche verticale allégée (Sécurité, Segmentation, `import_local`, Indexation hybride, Sleep sans NLI, 3 canaux, CLI, ~50 questions) | ✅ **Validé (100 %)** | 39 / 39 passés |
| **Phase 1A — Jalon 3** | MCP minimal, NLI inter-familles, `fetch_source` (SSRF), Canal humain (`api.py`), Hook Claude Code (`content[]`), `brain backup` | 🔄 En cours (Étapes 3.1–3.3 ✅) | 48 / 48 passés |
| **Bascule Partie 2** | Super-Agent orchestrateur & premiers sous-agents branchés sur MCP | ⏳ Après Jalon 3 | — |
| **Phase 1B — Jalons 4 à 7** | Tensions `TensionBundle` ($K \le 3$), Subjective Logic $(b,d,u)$, AGM avancé, Rendu L3, FSRS, B+, Calibration 17 axes | ⏳ Guidé par l'usage réel | — |

---

## ✅ Jalon 1 — Socle Domaine, Event Store & Vault L0 (v1.2.1)

### Étapes réalisées
* **Étape 1.A + patch v1.2.1 — Config, Ontologie, Machine à états & Modèles** ✅ :
  * [src/brain/config.py](src/brain/config.py) : `DEFAULT_SOURCE_TYPE_PRIORS` (dont `book_chapter`), `VOLATILITY_HORIZON_DAYS`, `vault_sensitive_dir`, `attachments_dir`, `sensitive_db_dir`, `exposure_escalation_threshold`.
  * [src/brain/domain/ontology.py](src/brain/domain/ontology.py) : enums v1.2.1 (`UserStance` à 4 valeurs, 37 `EventType` métier sans `CLAIM_EXPOSED`), horloge UTC fixe `...Z` injectable (`utc_now` / `format_utc_iso`), dérivation stricte `derive_segment_voice` & `derive_trust_tier` (`agent_submitted`, `tool_generated`).
  * [src/brain/domain/state_machine.py](src/brain/domain/state_machine.py) : transitions orthogonales, réouverture AGM, justification obligatoire pour `refuted`, `assert_actor_may_resolve` (`human_channel` + `may_resolve=True`), règle anti-auto-citation.
  * [src/brain/domain/models.py](src/brain/domain/models.py) : modèles Pydantic v2 complets (23 tables, format canonique `author_ref`, `ClaimEmbedding`, `volatility_override`, `derived_by_*`, champs NLI).
* **Étape 1.B + patch v1.2.1 — Schéma SQLite (23 tables) & Alembic `0001`** ✅ :
  * [src/brain/storage/database.py](src/brain/storage/database.py) & [migrations/versions/0001_initial_schema.py](migrations/versions/0001_initial_schema.py) : les 23 tables exactes v1.2.1, `memory_events.seq AUTOINCREMENT` + `schema_version`, `session(immediate=True)` (`BEGIN IMMEDIATE`), fabrique de silos autonomes `for_sensitive_box`, WAL, `foreign_keys=ON`, contraintes `CHECK`.
* **Étape 1.C — Event Store déterministe, Vault L0 durci & Silos sensibles** ✅ :
  * [src/brain/storage/event_store.py](src/brain/storage/event_store.py) : écritures sous `BEGIN IMMEDIATE`, rejeu 100 % intégral depuis JSONL (`seq` + `schema_version`, incluant `actors`, `source_dependencies`, `claim_evidence`) par `seq ASC` sur base vierge, zéro `now()` en projection, `exposure_telemetry` hors `memory_events` avec escalade unique `DIGEST_ESCALATED`.
  * [src/brain/storage/vault_fs.py](src/brain/storage/vault_fs.py) : normalisation Unicode NFC + UTF-8 + LF (`\n`) avant SHA-256/offsets (lecture `newline=""`), segmentation après `---\n` (`>`, `` ```quote ``, `contains_external_paste`), immutabilité absolue du frontmatter L0, `vault/attachments/` et `vault-sensitive/<slug>/` hors Git.
* **Étape 1.D — `BrainService` complet, Propagation AGM, Test de propriété & Corpus Golden** ✅ :
  * [src/brain/core/service.py](src/brain/core/service.py) : `BrainService` complet (capture/figeage, claims, validations/rejets/réouvertures, citations, exposition, `bind_box`, `promote_claim_global` interdit sur box sensible, propagation AGM `supersedes` $\rightarrow$ `CLAIM_MARKED_RECHECK`, isolation et purge physique des boxes sensibles avec pierre tombale `BOX_PURGED`).
  * [tests/fixtures/golden_events_v1.jsonl](tests/fixtures/golden_events_v1.jsonl) & [tests/test_replay_and_golden.py](tests/test_replay_and_golden.py) : test de rejeu du corpus golden v1 sur base vierge + test de propriété sur 10 graines aléatoires (`seq ASC` depuis JSONL $\rightarrow$ état et journal strictement identiques).

### Critères de fin v1.2.1 vérifiés (§10.1)
* `pytest` : **27/27 tests passés** (`ruff check src tests migrations` : **All checks passed**).
* Rejeu intégral depuis JSONL sur DB vierge (test de propriété + golden v1) : ✅.
* Immuabilité L0 (détection d'1 octet modifié dans le frontmatter) : ✅.
* Isolation totale box sensible + purge physique sans trace dans `brain.db`/JSONL/`vault-sensitive/` : ✅.

---

## 🔄 Jalon 2 — Tranche verticale allégée (v1.2.1 §10.2)

### Étapes réalisées
* **Étape 2.1 — Sécurité, Segmentation complète & `import_local`** ✅ :
  * [src/brain/security/auth.py](src/brain/security/auth.py) : génération/hash SHA-256 des clés API (`issue_client_key`, `revoke_client_key`, `authenticate_api_key`).
  * [src/brain/security/secrets_scanner.py](src/brain/security/secrets_scanner.py) : détection de secrets avant L0 — rejet strict (`CLI` / `import` / `MCP`) vs rédaction `[REDACTED_SECRET]` + événement `SECRET_REDACTED` (hook Claude Code).
  * [src/brain/storage/segmenter.py](src/brain/storage/segmenter.py) : segmentation déterministe après `---\n` (`own`, `quoted`, `external_text`, `assistant_text`, `tool_output` pour `code_session`) + `chunk_l0_segments` pour la voie `passages`.
  * [src/brain/pipelines/ingestion.py](src/brain/pipelines/ingestion.py) : `import_local` (`.md`, `.txt`, `.pdf` via `pypdf`), archivage des binaires dans `vault/attachments/` (ou `vault-sensitive/<slug>/attachments/`), `extraction_policy = 'passages_only'` par défaut pour les livres/PDF.
  * Tests [tests/test_security_and_ingestion.py](tests/test_security_and_ingestion.py) : **31/31 tests passés**.

* **Étape 2.2 — Indexation Hybride `FTS5` + `sqlite-vec` & Embedder versionné** ✅ :
  * [src/brain/storage/database.py](src/brain/storage/database.py) : chargement automatique de `sqlite-vec` sur chaque connexion SQLite + `ensure_search_indexes(dim)` créant `claims_fts`, `chunks_fts` (`unicode61 remove_diacritics 2`) et `claims_vec`, `chunks_vec` (`vec0` cosinus).
  * [src/brain/retrieval/embedder.py](src/brain/retrieval/embedder.py) : `FastEmbedder` (ONNX local multilingue FR/EN `intfloat/multilingual-e5-small` sans clé API) + `DeterministicHashEmbedder` (sans réseau pour les tests) + suivi versionné dans `embedding_models`.
  * [src/brain/retrieval/hybrid_search.py](src/brain/retrieval/hybrid_search.py) : indexation (`index_claim`, `index_all_claims`, `index_source_chunks` + `claim_embeddings`) et `search_memory(lane='claims'|'passages')` zéro LLM avec fusion RRF ($k=60$), isolation stricte `box_local`/`global_transversal` et exclusion `garbage`/`refuted`.
  * Tests [tests/test_hybrid_search.py](tests/test_hybrid_search.py) : **33/33 tests passés**.

* **Étape 2.3 — Sleep minimal (étapes 1–5), `llm_gateway` & Qwen3/Darija** ✅ :
  * [src/brain/config.py](src/brain/config.py) & [src/brain/retrieval/embedder.py](src/brain/retrieval/embedder.py) : modèle par défaut **`Qwen/Qwen3-Embedding-0.6B-Q`** (`1024` dims), lazy-loading ONNX, méthodes asymétriques `embed_query()` (`query_embed`) / `embed_passages()` (`passage_embed`), et correctif Unicode `[^\W_]{2,}` sur `DeterministicHashEmbedder` pour l'arabe/Darija/Arabizi.
  * [src/brain/pipelines/llm_gateway.py](src/brain/pipelines/llm_gateway.py) : LiteLLM structuré, routage amont non circulaire par `sensitivity_level`/`box.is_sensitive`, suivi `llm_usage`, plafond `sleep_budget_usd` et prompt NLI explicite sur Darija/Arabizi $\leftrightarrow$ FR/EN.
  * [src/brain/pipelines/verifiers.py](src/brain/pipelines/verifiers.py) : `verify_quote_in_segment()` déterministe dans un seul segment L0.
  * [src/brain/pipelines/sleep.py](src/brain/pipelines/sleep.py) : `run_sleep()` (étapes 1–5 : `freeze_to_l0`, `segment_and_chunk`, `select_for_extraction` respectant `passages_only`, `extract_claims`, `verify_quote_deterministic` avec max 2 retries puis `garbage`) + reprise `source_pipeline`.
  * Tests [tests/test_sleep_pipeline.py](tests/test_sleep_pipeline.py) (incluant Darija + Arabizi verbatim + `claim_text` FR) : **36/36 tests passés**.

* **Étape 2.4 — Mémoire de Travail (3 canaux), CLI & Jeu de référence** ✅ :
  * [src/brain/retrieval/working_memory.py](src/brain/retrieval/working_memory.py) : `assemble_working_memory()` (zéro LLM, 3 canaux Ancrage / Delta / Références avec redistribution, `learning_note` marquée `unestablished`, `rotation_slot`, délimiteur `<memory_data_<nonce>>` avec échappement anti-injection, `exposure_telemetry` + `DIGEST_ESCALATED`, `requires_validation_before_action`, `insufficient_evidence` calibré avec filtrage stopwords).
  * [src/brain/interfaces/cli.py](src/brain/interfaces/cli.py) : adaptateur Typer `brain capture | import | sleep | ask` (conversion en heure locale à l'affichage uniquement).
  * [evals/datasets/reference_questions_v1.jsonl](evals/datasets/reference_questions_v1.jsonl) : jeu de 50 questions réelles (FR, EN, Darija/Arabizi, `passages_only`, isolation Box, abstention hors corpus).
  * Tests [tests/test_working_memory_and_cli.py](tests/test_working_memory_and_cli.py) : **39/39 tests passés**.

---

## 🔄 Jalon 3 — MCP, NLI inter-familles, `fetch_source`, Hook & Backup (v1.2.1 §10.3)

### Étapes réalisées
* **Étape 3.1 — Juge NLI inter-familles (Sleep étape 6) & `fetch_source` anti-SSRF** ✅ :
  * [src/brain/config.py](src/brain/config.py), [src/brain/pipelines/llm_gateway.py](src/brain/pipelines/llm_gateway.py) & [src/brain/pipelines/verifiers.py](src/brain/pipelines/verifiers.py) : `verify_entailment_nli()`, contrôle strict de famille distincte (`get_model_family`), juge NLI local obligatoire sur sources/boxes `sensitive` (`ollama/llama3.1:8b`), vérification modalité + attribution et support explicite Darija/Arabizi $\leftrightarrow$ FR/EN, persistance dans `CLAIM_PROPOSED` / `EVIDENCE_VERIFIED` et suivi `llm_usage` (`sleep_nli`).
  * [src/brain/pipelines/sleep.py](src/brain/pipelines/sleep.py) : intégration de l'étape 6 (rejet des claims `neutral`/`contradicts` au Sleep + backfill des preuves en attente + stage `nli_verified`).
  * [src/brain/security/ssrf_guard.py](src/brain/security/ssrf_guard.py), [src/brain/pipelines/ingestion.py](src/brain/pipelines/ingestion.py) & [src/brain/interfaces/cli.py](src/brain/interfaces/cli.py) : `fetch_source(url)` + CLI `brain fetch` avec épinglage IP post-DNS (`Host` + SNI HTTPS), re-validation à chaque redirection, blocage IPv4 privées/CGNAT/link-local/metadata et IPv6 locales/ULA/mappées `::ffff:0:0/96`, ports `80`/`443` uniquement, limite **5 Mo** post-décompression, scanner de secrets et `trust_tier='unverified_web'` ([src/brain/domain/ontology.py](src/brain/domain/ontology.py)).
  * Tests [tests/test_nli_and_ssrf_fetch.py](tests/test_nli_and_ssrf_fetch.py) : **43/43 tests passés**.
* **Étape 3.2 — Hook Claude Code (`content[]`, zéro LLM), `box_bindings` & `brain backup`** ✅ :
  * [src/brain/hooks/claude_code.py](src/brain/hooks/claude_code.py) : parseur déterministe (**0 LLM**) des tableaux `content[]` JSONL classant `tool_result` sous `role='user'` en `tool_output`/`augmented` (extrait borné + taille + SHA-256), suppression `<system-reminder>` / balises injectées, neutralisation des marqueurs `## [USER]`, rédaction tracée `[REDACTED_SECRET]` + `SECRET_REDACTED`, enregistrement `git_commit`, déduplication par `session_buffer`.
  * [src/brain/core/service.py](src/brain/core/service.py) : normalisation `repo_path`, `resolve_box_by_binding()` (avec remontée de dossier parent) & `list_box_bindings()` (routage automatique vers silos sensibles inclus).
  * [src/brain/storage/backup.py](src/brain/storage/backup.py) & [src/brain/interfaces/cli.py](src/brain/interfaces/cli.py) : `create_backup()` / `restore_backup()` via SQLite `.backup()` ou `VACUUM INTO` (`brain.db` + `box_*.sqlite` + Vault + `manifest.json` SHA-256 + `PRAGMA integrity_check`) et commandes CLI `brain bind-box | hook-claude | backup | restore`.
  * Tests [tests/test_hook_and_backup.py](tests/test_hook_and_backup.py) : **46/46 tests passés**.
* **Étape 3.3 — Serveur `FastMCP`, `report_usage` anti-inflation & Canal humain (`api.py`)** ✅ :
  * [src/brain/storage/event_store.py](src/brain/storage/event_store.py) & [src/brain/core/service.py](src/brain/core/service.py) : projection complète de `DIGEST_ITEM_CREATED` / `DIGEST_ITEM_DECIDED` / `DIGEST_ITEM_EXPIRED`, `get_profile()` (avec sous-profils sur demande explicite), `get_concept_neighborhood()` (NetworkX), `capture_raw_by_agent()`, `report_usage()` anti-inflation (`assembly_id`, dédoublonnage, plafond session/assemblage), `flag_for_review()`, `get_daily_digest()`, `propose_box()`, et `resolve_validation()`.
  * [src/brain/interfaces/mcp_server.py](src/brain/interfaces/mcp_server.py) : serveur `FastMCP` exposant les 11 outils §7.1 (strictement sans validation humaine, schéma `capture_raw` sans `voice`/`trust_tier`).
  * [src/brain/interfaces/api.py](src/brain/interfaces/api.py) & [src/brain/interfaces/cli.py](src/brain/interfaces/cli.py) : API REST FastAPI du canal humain (`may_resolve=1` requis, clés `MCP_CLIENT` bloquées en `403`, révocation immédiate en `401`) + commandes CLI `brain mcp` et `brain serve-api`.
  * Tests [tests/test_mcp_and_human_api.py](tests/test_mcp_and_human_api.py) : **48/48 tests passés** (`46` hors boucle asyncio + `2` client MCP/FastAPI).

### Prochaine étape (Jalon 3)
* **Étape 3.4** : Tests adversariaux finaux, restauration backup & Évals Jalon 3 (`1, 2, 5, 7, 9, 13, 15, 17`).

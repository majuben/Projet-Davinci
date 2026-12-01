# Suivi d'Avancement — Second Brain Core (v1.2.1)

Ce document suit l'avancement réel de l'implémentation par rapport à la spécification [architecture.md](architecture.md) **(v1.2.1)** *(conservée intacte)*.

---

## 🧭 Vue globale (Phase 1A $\rightarrow$ Bascule Partie 2 $\rightarrow$ Phase 1B)

| Phase / Jalon | Périmètre | Statut |
| :--- | :--- | :--- |
| **Phase 1A — Jalon 1 (v1.2.1)** | Socle Domaine, Machine à états, 23 tables SQLite, Event Store, Silos sensibles, Vault L0, `BrainService`, Golden | 🔄 **En cours** (1.A + 1.B + patch v1.2.1 ✅, 1.C ✅, reste 1.D) |
| **Phase 1A — Jalon 2** | Tranche verticale allégée (Capture $\rightarrow$ Sleep minimal sans NLI $\rightarrow$ Recherche `claims` & `passages`, 3 canaux, CLI, jeu de ~50 questions) | ⏳ À venir |
| **Phase 1A — Jalon 3** | MCP minimal, NLI inter-familles, `fetch_source` (SSRF), Canal humain (`api.py`), Hook Claude Code (`content[]`), `brain backup` | ⏳ À venir |
| **Bascule Partie 2** | Super-Agent orchestrateur & premiers sous-agents branchés sur MCP | ⏳ Après Jalon 3 |
| **Phase 1B — Jalons 4 à 7** | Tensions `TensionBundle` ($K \le 3$), Subjective Logic $(b,d,u)$, AGM, Rendu L3, FSRS, B+, Calibration 17 axes | ⏳ Guidé par l'usage réel |

---

## 🔄 Jalon 1 — Mise à niveau v1.2.1 (§10.1)

### Étapes réalisées
* **Étape 1.A + micro-patch v1.2.1 — Config, Ontologie, Machine à états & Modèles** ✅ :
  * [src/brain/config.py](src/brain/config.py) : priors par type de source (`DEFAULT_SOURCE_TYPE_PRIORS` dont `book_chapter`), paliers `VOLATILITY_HORIZON_DAYS`, `vault_sensitive_dir`, `attachments_dir`, `sensitive_db_dir`, `exposure_escalation_threshold`.
  * [src/brain/domain/ontology.py](src/brain/domain/ontology.py) : enums v1.2.1 (`UserStance` sans `hypothesis`/`question`, 37 `EventType` métier dont `ACTOR_REGISTERED`, `ACTOR_KEY_REVOKED`, `SOURCE_DEPENDENCY_RECORDED`, `EVIDENCE_VERIFIED`, `SECRET_REDACTED`, sans `CLAIM_EXPOSED`), horloge UTC fixe `...Z` injectable (`utc_now` / `format_utc_iso`), dérivation stricte `derive_segment_voice` & `derive_trust_tier`.
  * [src/brain/domain/state_machine.py](src/brain/domain/state_machine.py) : transitions orthogonales, réouverture AGM, justification obligatoire pour `refuted`, `assert_actor_may_resolve`, anti-auto-citation `agent_submitted` $\implies$ `exploratory`.
  * [src/brain/domain/models.py](src/brain/domain/models.py) : modèles Pydantic v2 complets (23 tables, format canonique `author_ref`, `ClaimEmbedding`, `volatility_override`, `derived_by_prompt`/`derived_by_version`, champs NLI).
* **Étape 1.B + micro-patch v1.2.1 — Schéma SQLite (23 tables) & Alembic `0001`** ✅ :
  * [src/brain/storage/database.py](src/brain/storage/database.py) & [migrations/versions/0001_initial_schema.py](migrations/versions/0001_initial_schema.py) : les 23 tables exactes v1.2.1 (incluant `claim_embeddings`, `sources.sensitivity_level`, `sources.attachment_path`, `boxes.db_path`), `BEGIN IMMEDIATE`, fabrique de silos autonomes `for_sensitive_box`, mode WAL, `foreign_keys=ON`, contraintes `CHECK` sur `claims`.
* **Étape 1.C — Event Store déterministe, Vault L0 durci & Silos sensibles** ✅ :
  * [src/brain/storage/event_store.py](src/brain/storage/event_store.py) : écritures sous `BEGIN IMMEDIATE`, rejeu 100 % intégral depuis JSONL (avec `seq`, `schema_version`, `actors`, `source_dependencies`, `claim_evidence`) par `seq ASC` sur base vierge, zéro appel `now()` en projection, `exposure_telemetry` hors `memory_events` avec escalade unique `DIGEST_ESCALATED`.
  * [src/brain/storage/vault_fs.py](src/brain/storage/vault_fs.py) : normalisation Unicode NFC + UTF-8 + LF (`\n`) avant SHA-256/offsets (lecture `newline=""`), segmentation démarrant strictement après `---\n` (`> `, `` ```quote ``, `contains_external_paste`), immutabilité absolue du frontmatter L0, `vault/attachments/` et `vault-sensitive/<slug>/` hors Git.
  * [src/brain/core/service.py](src/brain/core/service.py) : `BrainService` orchestrant `brain.db` et les silos autonomes `box_<slug>.sqlite` (zéro `ATTACH`, zéro fuite dans `brain.db`/Git, purge physique avec pierre tombale `BOX_PURGED`).
  * Suite `pytest` actuelle : **15/15 tests passés**.

### Dernière étape du Jalon 1 (à venir)
* **Étape 1.D** :
  * Compléter `src/brain/core/service.py` (audit des méthodes Jalon 1).
  * Ajouter un **test de propriété** (séquences aléatoires d'événements valides $\rightarrow$ reconstruction d'une base SQLite vierge depuis JSONL par `seq ASC` produisant strictement le même état).
  * Ajouter la fixture `tests/fixtures/golden_events_v1.jsonl` + test de rejeu golden (comptabilité 10–15 ans).
  * Resynchroniser [README.md](README.md) et [PROGRESS.md](PROGRESS.md) pour clôturer officiellement le Jalon 1 v1.2.1.

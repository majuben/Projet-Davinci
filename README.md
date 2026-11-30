# Second Brain Core (Projet Davinci — Partie 1)

Implémentation de référence basée sur la spécification [architecture.md](architecture.md) *(conservée intacte comme document de référence)*.

---

## 📊 État d'avancement par Jalons

| Jalon | Intitulé | Statut | Détails & Critère de validation |
| :--- | :--- | :--- | :--- |
| **Jalon 1** | **Socle Domaine, Event Store & Vault L0** | ✅ **Terminé** | 17/17 tests `pytest` verts, `ruff check` propre, replay complet `memory_events` validé. |
| **Jalon 2** | Indexation Hybride (`FTS5` + `sqlite-vec` + `NetworkX`), Isolation Box, Formule $W(c)$ & Niveau 1 | ⏳ À venir | Prochaine étape après validation. |
| **Jalon 3** | Pipelines LangGraph (`Ingestion` + `Sleep`), Vérificateurs & Rendu Obsidian L3 (`[[wikilinks]]`) | ⏳ À venir | — |
| **Jalon 4** | Serveur MCP (`FastMCP`), CLI `brain digest` & Harnais d'évaluations (BEAM) | ⏳ À venir | — |

---

## 🗺️ Correspondance avec `architecture.md`

### Composants implémentés (Jalon 1)

* **Configuration & Environnement** :
  * [pyproject.toml](pyproject.toml), [.env.example](.env.example), [.gitignore](.gitignore)
  * [src/brain/config.py](src/brain/config.py) — `BrainSettings` (chemins du Vault, SQLite, budget Mémoire de Travail, plafond digest).
* **Couche Domaine & Garde-fous Épistémiques (Section 2 & 5)** :
  * [src/brain/domain/ontology.py](src/brain/domain/ontology.py) — Enums figés (`AuthorVoice`, `SourceType`, `TrustTier`, `ClaimType`, `ClaimScope`, `ReviewStatus`, `RelationType`, `TensionStatus`, `BoxStatus`, `ConceptStatus`, `MasteryLevel`, `EventType`), transitions autorisées, interdiction pour un agent de valider/rejeter/résoudre une tension ou d'usurper la voix `user`, générateur UUIDv7.
  * [src/brain/domain/models.py](src/brain/domain/models.py) — Modèles Pydantic v2 (`MemoryEvent`, `Source`, `Claim`, `Relation`, `Box`, `Concept`, `LearningState`, `LLMUsage`) avec horodatage système local (`system_now()`).
* **Stockage SQLite WAL & Event Sourcing (Section 4 & 5)** :
  * [src/brain/storage/database.py](src/brain/storage/database.py) — 9 tables SQLAlchemy 2.0 (`memory_events`, `boxes`, `sources`, `claims`, `relations`, `concepts`, `claim_concepts`, `learning_state`, `llm_usage`) + pragmas SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout=5000`).
  * [alembic.ini](alembic.ini) & [migrations/versions/0001_initial_schema.py](migrations/versions/0001_initial_schema.py) — Migration initiale du schéma.
  * [src/brain/storage/event_store.py](src/brain/storage/event_store.py) — Journal append-only, projections ACID, détection automatique d'`open_tension` sur contradiction avec un claim `user`, `rebuild_projections()` (replay complet depuis zéro), export/import JSONL.
* **Vault Obsidian & Preuves L0 Immuables (Section 2, 3 & 8)** :
  * [src/brain/storage/vault_fs.py](src/brain/storage/vault_fs.py) — Initialisation du Vault (`self/`, `inbox/`, `sources/`, `boxes/`, `concepts/`, `events_backup/`, `archive/`) avec dépôt Git séparé, capture brute en `inbox/`, figeage immuable vers `sources/YYYY/MM/` avec SHA-256 + commit Git, vérification d'intégrité, export JSONL dans `events_backup/`.

### Composants restant à implémenter (Jalons 2 à 4)

* **Jalon 2** : `domain/weighting.py` ($W(c)$), `storage/graph_engine.py` (`NetworkX`), `retrieval/embedder.py`, `retrieval/hybrid_search.py` (`FTS5` + `sqlite-vec` + RRF + isolation Box), `retrieval/working_memory.py` (Niveau 1), `interfaces/cli.py` (`brain ask`).
* **Jalon 3** : `pipelines/llm_gateway.py` (LiteLLM), `pipelines/verifiers.py` (citation déterministe + NLI cross-modèle), `pipelines/ingestion_graph.py`, `pipelines/sleep_graph.py`, `pipelines/view_renderer.py` (Markdown L3 + `[[wikilinks]]`).
* **Jalon 4** : `interfaces/mcp_server.py` (9 outils `FastMCP`), `interfaces/api.py` (FastAPI), `brain digest`, `evals/run_evals.py`.

---

## 🧪 Commandes utiles (Windows PowerShell)

```powershell
# Lancer toute la suite de tests
.\.venv\Scripts\pytest.exe

# Vérifier le lint
.\.venv\Scripts\ruff.exe check src tests migrations

# Appliquer les migrations Alembic sur la base locale
.\.venv\Scripts\alembic.exe upgrade head
```

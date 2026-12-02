# Second Brain Core — Projet Davinci (v1.2.1)

> **Un système de mémoire personnel à vie (horizon 10–15 ans), local-first, immuable, auditable et indépendant des modèles LLM.**

Second Brain Core (Partie 1) est le socle mémoire d'un assistant cognitif personnel : il stocke vos notes brutes et sources externes sous forme de preuves Markdown immuables (**Vault Obsidian + Git**, normalisées NFC + LF), maintient un état transactionnel reconstructible à 100 % par **Event Sourcing (`memory_events`, 23 tables SQLite WAL)**, isole les boxes sensibles dans des silos dédiés hors Git (`vault-sensitive/` + `box_<slug>.sqlite`), dérive automatiquement la voix (`user` vs `augmented`) et le niveau de confiance par acteur et segment, et expose une couche de service pure (`BrainService`) prête pour **FastMCP** et le canal humain hors MCP.

---

## ✨ Principes fondateurs (v1.2.1)

* **Preuves immuables (L0), tout le reste dérivé** : normalisation déterministe Unicode NFC + UTF-8 + LF (`\n`), SHA-256 couvrant l'intégralité du fichier (frontmatter YAML inclus, immuable une fois figé), binaires conservés dans `vault/attachments/`, et traçabilité `derived_by_*` sur 10–15 ans.
* **Voix dérivées et non déclarées (`user` vs `augmented`)** : la voix est dérivée du `source_segment` (démarrant après `---\n`) et des droits de l'acteur authentifié (`actors`). Blockquotes (`>`), blocs `` ```quote `` et collages externes sont toujours `augmented`.
* **Sécurité & anti-auto-citation** : validation strictement hors MCP (`human_channel` avec `may_resolve=1`), soumissions d'agents limitées à `agent_submitted` / `exploratory`, télémétrie d'exposition hors `memory_events` (`exposure_telemetry` + escalade unique `DIGEST_ESCALATED`).
* **Mémoire des échecs (No-Go) & révision AGM** : distinction `garbage` vs `refuted` (justification obligatoire, réouvrable), et propagation `needs_recheck` sur `depends_on` lors d'un `supersedes` sans écraser `review_state`.
* **Isolation des boxes sensibles (Option 4A durcie)** : silos autonomes `data/sensitive_boxes/box_<slug>.sqlite` + `vault-sensitive/<slug>/` hors Git, zéro `ATTACH`, purge physique complète avec pierre tombale sans contenu (`BOX_PURGED`).

---

## 🏗️ Stack technique & stratégie de livraison

Livraison en **Phase 1A (Core-MVP, Jalons 1 à 3)** $\rightarrow$ **Bascule vers la Partie 2 (Super-Agent & sous-agents)** $\rightarrow$ **Phase 1B (Jalons 4 à 7, durcissement épistémique guidé par l'usage réel)**.

| Composant | Technologie |
| :--- | :--- |
| **Cœur métier** | Python 3.12+ (testé sur 3.13), Pydantic v2, `BrainService` |
| **Stockage L0 & L3** | Markdown (Unicode NFC, LF) + Git (Vault Obsidian) + `vault-sensitive/` (hors Git) |
| **Stockage état (L1/L2)** | SQLite (`WAL`, `BEGIN IMMEDIATE`, `foreign_keys=ON`) + SQLAlchemy 2.0 + Alembic (23 tables) |
| **Recherche hybride *(Jalon 2)*** | SQLite `FTS5` + `sqlite-vec` + `NetworkX` (`claims` & `passages`) |
| **Pipelines Offline *(Jalon 2–3)*** | Fonctions Python + `source_pipeline` + LiteLLM |
| **Interfaces *(Jalon 3)*** | FastMCP (agents) + FastAPI / Typer / Telegram (canal humain hors MCP) |

---

## 📍 État du projet

| Phase / Jalon | Périmètre | Statut |
| :--- | :--- | :--- |
| **Phase 1A — Jalon 1** | Socle Domaine, Machine à états, 23 tables SQLite, Event Store, Silos sensibles, Vault L0, `BrainService`, Golden & Propriété | ✅ **Terminé (`27/27` tests)** |
| **Phase 1A — Jalon 2** | Tranche verticale allégée (Sécurité, Segmentation, `import_local`, Indexation hybride Qwen3/FTS5/vec, Sleep minimal, 3 canaux + CLI + ~50 questions) | ✅ **Terminé (`39/39` tests)** |
| **Phase 1A — Jalon 3** | MCP minimal, NLI inter-familles, `fetch_source` (SSRF), Canal humain (`api.py`), Hook Claude Code, `brain backup` | 🔄 En cours (Étapes 3.1–3.3 ✅ — `48/48` tests) |
| **Bascule Partie 2** | Super-Agent orchestrateur & premiers sous-agents branchés sur MCP | ⏳ Après Jalon 3 |
| **Phase 1B — Jalons 4 à 7** | Tensions `TensionBundle`, Subjective Logic $(b,d,u)$, AGM avancé, Rendu L3, FSRS, B+, Calibration 17 axes | ⏳ Piloté par l'usage |

👉 Le suivi détaillé étape par étape et la correspondance exacte avec [architecture.md](architecture.md) se trouvent dans **[PROGRESS.md](PROGRESS.md)**.

---

## 🚀 Installation & Démarrage rapide

### Prérequis
* Python **3.12+**
* Git

### Installation (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### Configuration (optionnelle)
Copier `.env.example` vers `.env` pour personnaliser les chemins (`data/`, `vault/`, `vault-sensitive/`, `brain.db`) et vos clés LLM pour `brain sleep`.
> Aucune clé API LLM n'est requise pour lancer la suite `pytest` ou utiliser `brain capture`, `brain import` et `brain ask`.

### Utilisation CLI (`brain`) & vérifications

```powershell
# Aperçu des commandes CLI disponibles (capture | import | fetch | sleep | ask | bind-box | hook-claude | backup | restore | mcp | serve-api)
.\.venv\Scripts\brain.exe --help

# Suite de tests complète (Jalon 1 + Jalon 2)
.\.venv\Scripts\pytest.exe

# Vérification du code (Ruff)
.\.venv\Scripts\ruff.exe check src tests migrations

# Migrations SQLite via Alembic (23 tables v1.2.1)
.\.venv\Scripts\alembic.exe upgrade head
```

---

## 📁 Arborescence actuelle

```text
├── architecture.md                    # Spécification d'architecture de référence (v1.2.1)
├── PROGRESS.md                        # Suivi détaillé de l'avancement par jalons
├── LICENSE                            # Licence MIT
├── pyproject.toml                     # Configuration Python, dépendances, pytest & ruff
├── alembic.ini                        # Configuration Alembic
├── migrations/versions/0001_initial_schema.py
├── src/brain/
│   ├── config.py                      # Priors sources, paliers volatilité, chemins & silos
│   ├── core/service.py                # BrainService : couche métier pure
│   ├── domain/                        # ontology.py, state_machine.py, models.py
│   ├── security/                      # auth.py (clés API), secrets_scanner.py, ssrf_guard.py (anti-SSRF)
│   ├── retrieval/                     # embedder.py (Qwen3/Hash), hybrid_search.py (FTS5 + vec + RRF), working_memory.py (3 canaux)
│   ├── pipelines/                     # ingestion.py (import/fetch), llm_gateway.py, verifiers.py (citation + NLI), sleep.py
│   ├── hooks/                         # claude_code.py (parsing content[], zéro LLM, rédaction secrets)
│   ├── interfaces/                    # cli.py, mcp_server.py (FastMCP §7.1), api.py (FastAPI humain §7.2)
│   └── storage/                       # database.py, event_store.py, vault_fs.py, segmenter.py, backup.py
└── evals/datasets/                    # Jeu de référence initial (50 questions FR/EN/Darija + abstention)
└── tests/
    ├── fixtures/golden_events_v1.jsonl
    ├── test_config.py
    ├── test_database_schema.py
    ├── test_domain.py
    ├── test_event_store.py
    ├── test_hook_and_backup.py
    ├── test_hybrid_search.py
    ├── test_mcp_and_human_api.py
    ├── test_nli_and_ssrf_fetch.py
    ├── test_replay_and_golden.py
    ├── test_security_and_ingestion.py
    ├── test_sleep_pipeline.py
    ├── test_vault_and_milestone1.py
    └── test_working_memory_and_cli.py
```

---

## 📄 Licence

Ce projet est distribué sous licence **MIT** — voir le fichier [LICENSE](LICENSE).

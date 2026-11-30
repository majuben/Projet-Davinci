# Second Brain Core — Projet Davinci

> **Un système de mémoire personnel à vie, local-first, immuable et indépendant des modèles LLM.**

Second Brain Core (Partie 1) est le socle mémoire d'un assistant cognitif personnel : il stocke vos notes brutes et sources externes sous forme de preuves Markdown immuables (**Vault Obsidian + Git**), maintient un état transactionnel reconstructible par **Event Sourcing (SQLite WAL)**, sépare strictement votre voix (`user`) des connaissances externes (`augmented`), et prépare une interface **MCP** unique pour y connecter n'importe quel agent IA (Claude Code, Antigravity, futurs sous-agents).

---

## ✨ Principes fondateurs

* **Preuves immuables (L0), tout le reste dérivé** : aucune source brute n'est jamais écrasée par un résumé LLM ; toute synthèse (L3) est régénérable depuis L0 avec citations exactes vérifiées.
* **Séparation stricte des voix (`user` vs `augmented`)** : vos mots ont une autorité maximale (`user_verbatim`). Aucun agent ne peut valider un claim, résoudre une contradiction ou écraser votre voix.
* **Alignement à l'usage (*Just-in-Time*)** : les connaissances augmentées sont utilisables immédiatement avec le statut `unvalidated`, et les contradictions avec votre voix remontent sous forme de tensions à trancher.
* **Boxes dynamiques & *Bigger Picture*** : isolation des contextes projet (`box_local`) et capitalisation des principes transversaux (`global_transversal`), sans taxonomie personnelle codée en dur (seuls 3 invariants système : `self/`, `inbox/`, `archive/`).
* **Vault Obsidian natif** : fichiers Markdown + Git avec `[[wikilinks]]` générés automatiquement pour refléter le graphe épistémique dans le *Graph View*.

---

## 🏗️ Stack technique

| Composant | Technologie |
| :--- | :--- |
| **Langage & Validation** | Python 3.12+ (testé sur 3.13), Pydantic v2, Pydantic Settings |
| **Stockage L0 & L3** | Markdown + YAML frontmatter + Git (Vault Obsidian dédié) |
| **Stockage L1/L2 & État** | SQLite (mode WAL) + SQLAlchemy 2.0 + Alembic (Event Sourcing) |
| **Recherche Hybride *(Jalon 2)*** | SQLite `FTS5` (BM25) + `sqlite-vec` + `NetworkX` |
| **Pipelines Offline *(Jalon 3)*** | LangGraph + LiteLLM (zéro LLM sur le chemin *Online*) |
| **Interface Agents *(Jalon 4)*** | FastMCP (serveur MCP) + FastAPI + CLI Typer |

---

## 📍 État du projet

| Jalon | Périmètre | Statut |
| :--- | :--- | :--- |
| **Jalon 1** | Socle Domaine, Event Store SQLite WAL & Vault L0 | ✅ Terminé (`17/17` tests) |
| **Jalon 2** | Indexation Hybride, Isolation Box, Poids $W(c)$ & Niveau 1 | ⏳ À venir |
| **Jalon 3** | Pipelines LangGraph (`Ingestion` + `Sleep`) & Rendu Obsidian L3 | ⏳ À venir |
| **Jalon 4** | Serveur MCP (`FastMCP`), CLI `brain digest` & Évaluations BEAM | ⏳ À venir |

👉 Le détail complet de l'avancement étape par étape et la correspondance avec [architecture.md](architecture.md) se trouvent dans **[PROGRESS.md](PROGRESS.md)**.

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
Copier `.env.example` vers `.env` pour personnaliser les chemins (`data/`, `vault/`, `brain.db`).
> Aucune clé API LLM n'est requise pour le Jalon 1 ni pour le chemin *Online* du Jalon 2.

### Lancer les tests & le linter

```powershell
# Suite de tests
.\.venv\Scripts\pytest.exe

# Vérification du code (Ruff)
.\.venv\Scripts\ruff.exe check src tests migrations

# Migrations SQLite via Alembic
.\.venv\Scripts\alembic.exe upgrade head
```

---

## 📁 Arborescence actuelle

```text
├── architecture.md          # Spécification d'architecture de référence
├── PROGRESS.md              # Suivi détaillé de l'avancement par jalons
├── LICENSE                  # Licence MIT
├── pyproject.toml           # Configuration Python, dépendances, pytest & ruff
├── alembic.ini              # Configuration des migrations SQLite
├── migrations/              # Scripts de migration Alembic
├── src/brain/
│   ├── config.py            # Configuration centralisée (BrainSettings)
│   ├── domain/              # Modèles Pydantic v2 & ontologie épistémique
│   └── storage/             # SQLite WAL, Event Store (replay) & Vault L0 Git
└── tests/                   # Suite de tests pytest
```

---

## 📄 Licence

Ce projet est distribué sous licence **MIT** — voir le fichier [LICENSE](LICENSE).

# Contract RAG — consignes pour Claude Code

Plateforme RAG pour ~200 contrats de construction (IAP). Monolithe modulaire FastAPI +
worker Procrastinate + PostgreSQL 18/pgvector, derrière Nginx et Open WebUI. Production
hors ligne sur Rocky Linux 10.1. Architecture : `docs/SYSTEM_ARCHITECTURE.md`.

## Règles non négociables
- Répondre et documenter en **français**.
- Demander l'accord avant de créer/modifier/supprimer des fichiers, installer, migrer,
  lancer un conteneur, commiter ou pousser.
- Ne jamais modifier le code d'Open WebUI : seulement `openwebui/functions|tools`.
- Aucun contrat réel ni secret : documents fictifs (`tests/fixtures/fake_contracts.py`).
- Ne rien inventer : ce qui n'est pas vérifié est marqué « à vérifier ».

## Invariants du code
- **Droits** : toute lecture de documents/passages passe par
  `auth.acl.document_visibility_clause` (dans le SQL, jamais après coup).
- **Calculs** : `Decimal` uniquement, montants au centime (ROUND_HALF_UP) ; jamais de
  calcul par le LLM.
- **LLM** : extraits délimités traités comme des données ; citations vérifiées.
- **Validation humaine** : une nouvelle extraction/analyse n'écrase jamais une décision
  humaine (champs, avenants).
- **Audit** : toute action métier écrit dans `audit_log` (ajout seul).
- **Migrations** : une nouvelle migration Alembic par changement de schéma ; ne jamais
  modifier une migration déjà poussée.

## Commandes
```powershell
uv sync
uv run pytest tests/unit -q
uv run --with pgserver pytest -q          # suite complète (~15 min, PostgreSQL jetable)
uv run ruff check src tests scripts openwebui services bench
uv run ruff format src tests
uv run mypy src
uv run --with pgserver python scripts/run_eval.py
```
Sous Windows : psycopg asynchrone exige une boucle « selector » (déjà géré dans les tests
et la CLI). Les fichiers sont normalisés en LF (`.gitattributes`).

## Sous-agents (`.claude/agents/`)
`implementer` (sonnet), `test-writer` (sonnet), `doc-writer` (haiku),
`security-reviewer` (opus). Au plus 3 en parallèle, contexte minimal, retour court.

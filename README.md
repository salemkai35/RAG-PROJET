# Contract RAG

Plateforme RAG pour les contrats de construction (IAP — Département Études & Projets).
Monolithe modulaire : FastAPI + worker Procrastinate + PostgreSQL 18/pgvector, derrière
Nginx et Open WebUI. Production hors ligne sur Rocky Linux 10.1.

> **État : lot 3 (MVP).** Lots 1-2 (socle, ingestion PDF numériques/DOCX) + recherche
> hybride (plein texte français pondéré + vecteurs pgvector, fusion RRF, reranking
> optionnel), questions-réponses citées avec refus, Pipe/Tool Open WebUI (`openwebui/`),
> jeu d'évaluation. Lot 4 : OCR conditionnel des pages scannées (service Tesseract
> `services/ocr_tesseract`, profil Compose `ocr`, ou VLM via API compatible OpenAI),
> tableaux des PDF numériques, XLSX, bordereaux de prix (Qté × PU contrôlé en Decimal),
> banc d'essai OCR (`bench/ocr/protocol.md`). Lot 5 : extraction structurée (15 champs :
> n°, objet, titulaire, dates, montants HT/TVA/TTC, délai, paiement, avance, retenue,
> caution, pénalités, garantie) par règles puis LLM avec citation vérifiée, provenance
> explicite/déduite/calculée, validation humaine (`PATCH /v1/fields/{id}`), recherche
> transversale (`POST /v1/contracts/search`) et filtres structurés dans la recherche.
> Lot 6 : comparaisons de champs et de bordereaux (écarts absolus/relatifs en Decimal,
> devises avec taux saisi, HT/TTC, unités, appariement des désignations), exports Excel
> sans formules (`POST /v1/compare/fields|bordereaux` avec `export`), liens de
> téléchargement signés HMAC de 10 min (`/dl/...`), outils Open WebUI `compare_contracts`
> et `compare_bordereaux`. Lot 7 : classement automatique des documents (contrat,
> avenant, bordereau, CPS, PV, annexe), avenants rattachés à leur marché et modifications
> détectées (montants, délais, clauses) **soumis à validation humaine**, état consolidé à une
> date (`GET /v1/contracts/{id}/consolidated?at=`), nouvelles versions de documents
> (`replaces_document_id` à l'import), outil Open WebUI `consolidated_contract`.
> Lot 8 : contrôles de production (`cli check-config`, `cli verify-storage`), repérage des
> instructions suspectes dans les documents, droits PostgreSQL de production testés,
> scripts `preflight`, `backup`, `restore`, `restore_test`, `offline_bundle`,
> `offline_install` (non exécutés : Docker absent du poste de développement), audit des
> dépendances (aucune vulnérabilité connue au 03/12/2026).
>
> Déploiement : serveur connecté `git clone` puis `scripts/deploy.sh` (mise à jour :
> `--update`) ; production hors ligne `scripts/offline_bundle.sh` puis
> `scripts/offline_install.sh` (voir `docs/OPERATIONS.md`, § 2 et 2 bis).
>
> Documentation : [architecture](docs/SYSTEM_ARCHITECTURE.md) ·
> [sécurité](docs/SECURITY.md) · [exploitation](docs/OPERATIONS.md) ·
> [évaluation](docs/EVALUATION.md).

## Arborescence

| Chemin | Contenu |
|---|---|
| `src/contract_rag/core` | configuration (`CRAG_*`), base de données, logs JSON |
| `src/contract_rag/auth` | jeton d'identité Open WebUI, utilisateurs, rôles, ACL |
| `src/contract_rag/audit` | journal d'audit (ajout seul) |
| `src/contract_rag/documents` | projets, contrats, documents (modèles) |
| `src/contract_rag/storage` | stockage adressé par SHA-256 (volume disque) |
| `src/contract_rag/ai` | fournisseurs IA interchangeables (OpenAI-compatible, TEI, OCR) |
| `src/contract_rag/parsing` | détection du format, PDF (pypdfium2), DOCX, nettoyage, titres, découpage |
| `src/contract_rag/ingestion` | import, pipeline reprenable, tâches Procrastinate, import en masse |
| `src/contract_rag/api` | routes `/health`, `/ready`, `/v1/...` (dont `/v1/documents`) |
| `migrations/` | Alembic |
| `docker/`, `compose*.yaml` | images, Nginx, init PostgreSQL |
| `scripts/` | génération des secrets et du certificat de dev |
| `tests/` | unitaires et intégration (PostgreSQL réel) |

## Développement (poste Windows)

```powershell
uv sync                                  # Python 3.12 + dépendances
uv run pytest tests/unit                 # tests unitaires
uv run --with pgserver pytest            # + intégration sur un PostgreSQL jetable local
uv run ruff check src tests; uv run mypy src
```

Évaluation du RAG (corpus fictif de 20 documents, 60 questions) :

```powershell
uv run --with pgserver python scripts/run_eval.py                       # recherche plein texte seule
uv run --with pgserver python scripts/run_eval.py --llm --env-file configs/dev-mistral.env
```

La seconde commande utilise l'API Mistral (documents fictifs uniquement) : la clé doit être
placée dans `secrets/ai_api_key` (jamais commitée).

Les tests d'intégration utilisent `CRAG_TEST_DATABASE_URL` (URL superuser) si elle est
définie, sinon un serveur `pgserver` jetable (PostgreSQL 16 : la production est en 18).

## Démarrage Docker (nécessite Docker)

```powershell
uv run python scripts/gen_secrets.py     # crée ./secrets/* (jamais commités)
bash scripts/dev_cert.sh                 # certificat auto-signé dans ./tls/
copy .env.example .env                   # puis renseigner PUBLIC_URL, CRAG_BOOTSTRAP_ADMIN_EMAILS
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

Interface : `https://localhost:8443`.

Import en masse (dans le conteneur `api`, le projet et l'utilisateur doivent exister) :
`python -m contract_rag.cli import-dir --project P1 --dir /chemin --as gestionnaire@iap.dz`.
Corpus fictif de test : `uv run python scripts/gen_fake_contracts.py --out data/fake`.

Un jeton d'identité de test s'obtient par
`python -m contract_rag.cli mint-token --email <e-mail> --subject <id>`.

## Modèle de sécurité (résumé)

- Open WebUI authentifie l'utilisateur ; ses Pipe/Tools envoient à l'API un **jeton HS256
  de 60 s** (secret partagé réservé aux administrateurs Open WebUI).
- Les droits sont décidés **uniquement par le backend** : rôles `admin` / `gestionnaire` /
  `lecteur` + ACL par projet ou document (utilisateur ou groupe). Un nouvel utilisateur est
  `lecteur` sans aucun droit.
- **Interdire aux utilisateurs Open WebUI la création de Tools/Functions** (sinon exécution
  de code côté serveur et usurpation d'identité possibles). `ENABLE_SIGNUP=false`.
- Rôles PostgreSQL séparés : `rag_owner` (migrations) et `rag_app` (DML, audit non modifiable).
- En production, `CRAG_ALLOW_EXTERNAL_PROVIDERS=false` : seuls les hôtes IA listés sont joignables.

# Contract RAG — Architecture du système

Document de référence. Il décrit le code présent dans le dépôt (état : lots 1 à 7 plus le durcissement de sécurité et d'exploitation du lot 8), pas une cible. Quand un point n'est pas implémenté ou n'a pas été vérifié, il est dit explicitement, et regroupé dans la section « Limites et points à vérifier » (section 19). Les aspects de sécurité sont détaillés dans `docs/SECURITY.md`.

---

## 1. Présentation

Contract RAG est une plateforme de questions-réponses et d'analyse sur environ 200 contrats de construction (marchés, avenants, bordereaux de prix, cahiers des charges, procès-verbaux) du Département Études & Projets de l'IAP. Les documents sont en français. La production fonctionne **hors ligne** sur Rocky Linux 10.1 ; le serveur d'IA (LLM, embeddings, reranker, OCR) est un service interne distinct.

Architecture : un **monolithe modulaire** Python 3.12.

| Brique | Rôle |
|---|---|
| FastAPI (`api`) | API HTTP `/v1/...`, téléchargements signés `/dl/...`, sondes `/health` et `/ready` |
| Worker Procrastinate (`worker`) | tâches asynchrones (ingestion, analyse) lues dans PostgreSQL |
| PostgreSQL 18 + pgvector 0.8 | données, plein texte, vecteurs, **file de tâches**, audit |
| Open WebUI v0.13.4 | interface utilisateur ; un Pipe et des Tools appellent l'API |
| Nginx (`nginx-unprivileged`) | point d'entrée TLS unique |
| Service OCR Tesseract (optionnel, profil Compose `ocr`) | OCR CPU des pages scannées |
| Serveur d'IA (hors dépôt) | LLM, embeddings, reranker, éventuellement OCR par modèle vision-langage |

Le backend décide seul des droits d'accès. Open WebUI n'authentifie que l'identité de l'utilisateur et la transmet dans un jeton court signé.

## 2. Objectifs et périmètre

Objectifs :

- retrouver et citer précisément (document, article, page) une information dans les contrats accessibles à l'utilisateur ;
- répondre « information absente » plutôt qu'inventer ;
- comparer des contrats (champs, bordereaux de prix) avec des calculs exacts (`Decimal`, jamais par le LLM) ;
- suivre les avenants et calculer l'état consolidé d'un marché à une date, après validation humaine ;
- ne jamais montrer un document à un utilisateur qui n'y a pas droit ;
- fonctionner sans accès Internet en production.

Hors périmètre actuel : édition ou suppression de documents par l'API (aucune route de suppression), signature électronique, workflow d'approbation de contrat, multi-langue (français uniquement), recherche dans les images sans OCR, haute disponibilité (un seul hôte, un seul PostgreSQL).

## 3. Exigences fonctionnelles et état

Légende : **Implémenté et testé** = couvert par des tests automatisés qui passent sur le poste de dev (PostgreSQL jetable `pgserver`, PG 16) ; **Implémenté, non vérifié en conditions réelles** = le code existe mais dépend d'un composant jamais exécuté ici (Docker, LLM réel, OCR réel, Open WebUI réel).

| # | Exigence | Où | État |
|---|---|---|---|
| F1 | **Import** PDF, DOCX, XLSX : unitaire (`POST /v1/documents`), en masse (`cli import-dir`), doublons par SHA-256, nouvelles versions (`replaces_document_id`), détection du format par le contenu | `ingestion/service.py`, `ingestion/bulk.py`, `parsing/detect.py` | Implémenté et testé (`tests/integration/test_ingestion.py`, `test_api.py`, `tests/unit/parsing/test_detect.py`). Import depuis Open WebUI (`__files__`) : **non vérifié** (structure à confirmer) |
| F2 | **Q/R citées** avec refus quand l'information est absente ou non sourcée | `qa/answer.py`, `POST /v1/qa` | Logique implémentée et testée avec un LLM simulé (`test_qa_answer.py`, `test_search_qa.py`). **Aucun LLM réel évalué** : taux de citations exactes et de refus correct non mesurés |
| F3 | **Recherche transversale** : filtres sur valeurs extraites (entreprise, n° de marché, montant HT, dates de signature, délai) et recherche plein texte | `POST /v1/contracts/search`, filtres `facts` de `POST /v1/search` | Implémenté et testé (`test_extraction.py`) |
| F4 | **Comparaisons** de champs et de bordereaux, écarts absolus/relatifs, devises avec taux saisi, HT/TTC, unités, appariement des désignations | `comparison/*`, `POST /v1/compare/fields`, `/compare/bordereaux` | Implémenté et testé (`test_comparison.py` : 40 tests unitaires, `test_compare.py`). Qualité d'appariement sur de vrais bordereaux : non mesurée |
| F5 | **Avenants** : classement automatique, rattachement proposé au marché de base, modifications détectées (montants, délais, clauses), validation humaine, état consolidé à une date | `amendments/*`, `api/amendments.py` | Implémenté et testé sur corpus fictif (`test_amendments.py`, `test_amendments_parse.py`, `test_consolidation.py`). Règles lexicales calibrées sur des textes fictifs : à valider sur de vrais avenants |
| F6 | **Extraction structurée** de 15 champs, provenance explicite/déduite/calculée, citation vérifiée, validation humaine | `extraction/*`, `GET /v1/documents/{id}/fields`, `PATCH /v1/fields/{id}` | Règles et workflow testés. Extraction par LLM testée avec LLM simulé uniquement |
| F7 | **Rapports** Excel (comparaisons) sans formules, lien signé de 10 min | `reporting/*`, `/dl/report/{id}` | Implémenté et testé (`test_excel_reports.py`, `test_links.py`, `test_compare.py`). Génération synchrone (voir section 5.3) |
| F8 | **Ajout incrémental** : un nouveau document est ingéré et indexé sans réindexer les autres ; reprise après échec par étape ; rattrapage des documents bloqués | `ingestion/pipeline.py`, `ingestion/tasks.py` | Implémenté et testé (`test_resume_from_failed_stage`, `test_rerun_is_idempotent`, `test_requeue_stale_documents`) |
| F9 | **OCR conditionnel** des pages scannées | `ingestion/pipeline.py` (étape `ocr`), `ai/tesseract_http.py`, `ai/openai_compat.py` | Chaîne testée avec un moteur simulé. **Qualité OCR réelle non mesurée** |
| F10 | **Administration** : projets, groupes, appartenances, ACL par projet ou document, activation des comptes | `api/v1.py` (préfixe `/v1/admin`) | Implémenté et testé (`test_api.py`, `test_acl.py`) |
| F11 | **Audit** des accès et actions | `audit/*` | Implémenté et testé (audit en ajout seul vérifié sur PostgreSQL à rôles réels : `test_db_security.py`) |

## 4. Exigences non fonctionnelles

| Domaine | Exigence | Réalisation / état |
|---|---|---|
| Confidentialité | Aucune donnée ne quitte le réseau interne en production | `CRAG_ALLOW_EXTERNAL_PROVIDERS=false` imposé par la configuration en `prod` (refus de démarrer sinon) ; liste blanche d'hôtes IA ; télémétrie Open WebUI désactivée par variables (**à vérifier**, voir 19) |
| Sécurité | Contrôle d'accès par document appliqué en SQL | `auth/acl.py` (clause unique) ; voir `SECURITY.md` |
| Intégrité des chiffres | Aucun calcul par le LLM | Calculs en `Decimal` (`comparison/`, `amendments/consolidation.py`, `parsing/bordereau.py`) ; arrondi au centime `ROUND_HALF_UP` |
| Traçabilité | Chaque valeur extraite est sourcée (passage, page, article, citation exacte) | `extracted_fields`, `amendment_changes` |
| Robustesse | Ingestion reprenable, idempotente | Évènements par étape, verrous de tâche, tâche périodique de rattrapage |
| Exploitation | Journaux JSON, identifiant de requête (`X-Request-ID`) | `core/logging.py`, middleware dans `main.py`, journal d'accès Nginx en JSON |
| Reproductibilité | Dépendances figées | `uv.lock` ; images à figer par digest en production (les tags du dépôt sont des valeurs de départ) |
| Performance | Réponse de recherche interactive | Index GIN (plein texte) et HNSW (vecteurs). Latence mesurée en recherche plein texte seule sur 20 documents : p50 9 ms, p95 14 ms (corpus minuscule : **non représentatif** de 200 contrats). Aucun test de charge |
| Capacité | ~200 contrats | Non testée à cette échelle ; le dimensionnement n'a pas été mesuré |
| Langue | Français | Configuration de recherche `french`, accents retirés côté Python (section 5.3) |
| Portabilité | Hors ligne, Rocky Linux 10.1, SELinux enforcing | Overrides `compose.prod.yaml` (`:Z`). **Docker jamais lancé sur le poste de développement** : aucune validation de bout en bout des conteneurs |

## 5. Architecture globale

### 5.1 Conteneurs

Défini dans `compose.yaml` (base) et complété par `compose.dev.yaml` ou `compose.prod.yaml`.

| Service | Image | Réseaux | Remarques |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:0.8.7-pg18` (prod : `POSTGRES_IMAGE`, à figer par digest) | `data` (+ `devdb` en dev) | Script d'initialisation `docker/postgres/init/01-init.sh` : rôles `rag_owner` et `rag_app`, extensions `vector` et `unaccent`, droits par défaut. Exécuté une seule fois (volume vide) |
| `migrate` | image applicative | `data` | One-shot : `python -m contract_rag.cli migrate` avec le rôle `rag_owner` ; `api` et `worker` attendent `service_completed_successfully` |
| `api` | image applicative (`uvicorn contract_rag.main:app`, port 8000) | `app`, `data`, `ai_egress` | `HEALTHCHECK` Docker sur `GET /health` |
| `worker` | image applicative (`procrastinate --app=contract_rag.worker.app worker`) | `data`, `ai_egress` | Partage le volume `documents` avec `api` |
| `ocr` | `services/ocr_tesseract` (profil `ocr`, désactivé par défaut) | `ai_egress` | Tesseract 5 CPU, uvicorn 1 worker, OCR sérialisé par sémaphore |
| `openwebui` | `ghcr.io/open-webui/open-webui:v0.13.4` | `app` uniquement | Pas d'accès à `data` ; fichier `secrets/openwebui.env` (clé `WEBUI_SECRET_KEY`) |
| `nginx` | `nginxinc/nginx-unprivileged:1.31.7-alpine` | `edge`, `app` | Seul service à publier des ports (dev : `127.0.0.1:8443` ; prod : 443→8443 et 80→8080) |

L'image applicative est unique (`docker/app.Dockerfile`, build multi-étapes avec `uv`, utilisateur 10001, aucun compilateur dans l'image finale). `api`, `worker`, `migrate` et `ocr` sont en `read_only: true`, `tmpfs: /tmp`, `cap_drop: [ALL]`, `no-new-privileges`. Nginx est aussi en lecture seule avec `cap_drop: [ALL]`.

### 5.2 Réseaux et volumes

| Réseau | Type | Membres | Rôle |
|---|---|---|---|
| `edge` | standard | `nginx` | Seul réseau exposé à l'extérieur |
| `app` | `internal: true` | `nginx`, `openwebui`, `api` | Trafic applicatif ; pas de sortie vers Internet |
| `data` | `internal: true` | `postgres`, `migrate`, `api`, `worker` | Accès base de données |
| `ai_egress` | standard | `api`, `worker`, `ocr` | Sortie vers le serveur d'IA. Le dépôt ne contient **pas** de règles de pare-feu : le filtrage vers le seul serveur d'IA est une obligation de l'hôte (voir 19) |
| `devdb` (dev seulement) | standard | `postgres` | Permet de publier le port 5432 sur `127.0.0.1` |

Volumes nommés : `pg_data` (monté sur `/var/lib/postgresql` pour PostgreSQL 18), `documents` (monté sur `/data/documents` dans `api` et `worker`), `openwebui_data`.

Secrets Compose (`file:` sous `./secrets/`, jamais versionnés) : `db_superuser_password`, `db_owner_password`, `db_app_password`, `identity_token_secret`, `download_url_secret`, `ai_api_key` (monté dans `api` et `worker`) ; plus `secrets/openwebui.env`. Générés par `scripts/gen_secrets.py` (`secrets.token_urlsafe(48)`, n'écrase rien, n'affiche aucune valeur).

### 5.3 Écarts assumés par rapport au cahier initial

| Cahier initial | Réalisé | Raison et conséquence |
|---|---|---|
| Redis (file de tâches, cache) | **Pas de Redis.** File de tâches **Procrastinate sur PostgreSQL** (`procrastinate_jobs`, verrous, tâches périodiques, `LISTEN/NOTIFY`) | Un composant de moins à exploiter et à sauvegarder ; la file est transactionnelle avec les données. Limite : le débit de la file est borné par PostgreSQL (suffisant pour ~200 documents). Le schéma Procrastinate est créé par `cli migrate` (hors Alembic) ; les montées de version de Procrastinate sont à appliquer à la main |
| Stockage objet S3 / MinIO | **Volume disque adressé par contenu** : clé = SHA-256 hexadécimal, chemin `root/ab/cd/<sha256>`, écriture atomique (`os.replace` après `fsync`), relecture avec recalcul de l'empreinte (`IntegrityError` si altération) | Pas de dépendance supplémentaire. Limites : un seul hôte, la sauvegarde du volume est à la charge de l'exploitation, l'interface `StorageBackend` (`storage/base.py`) permettrait un autre backend mais aucun n'existe |
| Open WebUI branché par « pipelines » génériques | **Un Pipe (« Assistant Contrats ») et des Tools Open WebUI** (`openwebui/functions/contract_pipe.py`, `openwebui/tools/contract_tools.py`) qui appellent l'API avec un jeton d'identité de 60 s | Les droits restent décidés par le backend. **La structure Pipe/Tool n'a pas pu être confirmée dans la documentation officielle de la v0.13.4** (signature de `pipe()`, événement de statut, `__files__`) : à vérifier |
| Extension PostgreSQL `unaccent` | **Accents retirés côté Python** (`search/text.py` : NFD, suppression des marques, `œ`→`oe`, `æ`→`ae`) à l'indexation (`search_meta`, `search_text`) et à la requête | Évite une fonction non `IMMUTABLE` dans une colonne `tsvector` générée. L'extension `unaccent` reste créée par le script d'initialisation mais n'est pas utilisée par le code |
| Génération des rapports en tâche asynchrone (file `reports`) | **Génération Excel synchrone** dans la requête HTTP (`xlsxwriter`, ≤ 10 documents par comparaison) ; le fichier est stocké puis servi par lien signé | Simplicité. La file `reports` est déclarée dans `worker.py` mais n'est utilisée par aucune tâche. Un très gros rapport bloquerait la requête |
| Docling pour l'analyse des documents | **Docling n'est pas utilisé.** PDF : `pypdfium2` (texte, rendu) + `pdfplumber` (tableaux) ; DOCX : `python-docx` ; XLSX : `openpyxl` | Dépendances plus légères et contrôlables. L'analyse de mise en page (colonnes, notes) est plus limitée que celle d'un outil dédié |

Autre écart : les files `ocr`, `embed` et `reports` sont déclarées mais les étapes OCR et embedding s'exécutent **dans** la tâche `ingest.process_document` (file `ingest`). Seules les files `ingest`, `analysis` et `maintenance` portent des tâches.

## 6. Responsabilités des composants

| Composant | Responsabilités | Ne fait pas |
|---|---|---|
| Nginx | TLS 1.2/1.3, en-têtes de sécurité, redirection 80→443, `client_max_body_size 110m`, limitation de débit sur `/dl/`, routage : `/dl/` → API, tout le reste → Open WebUI (WebSocket, pas de tampon) | N'expose pas `/v1/*` à l'extérieur |
| Open WebUI | Authentification des utilisateurs (comptes, sessions), interface de chat, exécution du Pipe et des Tools, émission du jeton d'identité | Ne décide d'aucun droit ; son RAG natif doit être désactivé pour ces modèles |
| API | Vérification du jeton, provisionnement des utilisateurs, ACL, recherche, Q/R, extraction, comparaisons, avenants, téléchargements, audit | Ne fait aucun calcul par le LLM |
| Worker | Pipeline d'ingestion, analyse après indexation (classement, extraction, avenant), rattrapage périodique | N'a pas de contexte utilisateur : il écrit des données, jamais ne les sert |
| PostgreSQL | Données, plein texte (`tsvector` généré), vecteurs (HNSW), file de tâches, audit, contraintes d'intégrité | |
| Stockage disque | Originaux des documents et rapports, par empreinte | |
| Serveur d'IA | Génération, embeddings, reranking, OCR vision-langage | Hors du dépôt, non fourni |
| Service OCR | Reconnaissance de caractères d'une page image (Tesseract 5, `fra`) | Aucune authentification : ne doit être joignable que depuis le réseau Docker |

## 7. Diagramme d'architecture

```mermaid
flowchart LR
    U["Navigateur utilisateur"]
    subgraph edge["réseau edge"]
        NG["Nginx TLS<br/>8443 / 8080"]
    end
    subgraph app["réseau app (internal)"]
        OW["Open WebUI<br/>Pipe + Tools"]
        API["API FastAPI<br/>/v1 et /dl"]
    end
    subgraph data["réseau data (internal)"]
        PG[("PostgreSQL 18<br/>pgvector + Procrastinate")]
    end
    WK["Worker Procrastinate"]
    VOL[("Volume documents<br/>SHA-256")]
    subgraph egress["réseau ai_egress"]
        OCR["Service OCR Tesseract<br/>profil ocr"]
        IA["Serveur d'IA interne<br/>LLM / embeddings / rerank / VLM"]
    end

    U -->|HTTPS| NG
    NG -->|"/ (WebSocket)"| OW
    NG -->|"/dl/ liens signés"| API
    OW -->|"HTTP + jeton HS256 60 s"| API
    API --> PG
    WK --> PG
    API --> VOL
    WK --> VOL
    API -->|HTTP| IA
    WK -->|HTTP| IA
    WK -->|HTTP| OCR
```

`api` et `worker` ne se parlent jamais directement : l'API dépose une tâche dans PostgreSQL, le worker la lit.

## 8. Communications et authentification

| De → vers | Protocole | Authentification | Remarques |
|---|---|---|---|
| Navigateur → Nginx | HTTPS (TLS 1.2/1.3) | Aucune à ce niveau | HSTS, `nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy`, `Permissions-Policy` ; pas de CSP stricte (Open WebUI utilise des scripts inline) |
| Nginx → Open WebUI | HTTP, WebSocket (`Upgrade`) | Sessions Open WebUI | `proxy_read_timeout 3600s` pour les réponses en flux |
| Nginx → API (`/dl/` seulement) | HTTP | **Lien signé HMAC-SHA256, 10 min** (`?u=&exp=&sig=`), lié à l'utilisateur ; l'API revérifie que l'utilisateur est actif et a encore le droit | `limit_req` 10 req/s par IP, rafale 20 (réponse 429) |
| Open WebUI (Pipe/Tools) → API | HTTP, `Authorization: Bearer` | **Jeton JWT HS256, durée 60 s** : claims `iss=open-webui`, `aud=contract-rag`, `sub`, `email`, `name`, `iat`, `exp`, `owui_role` (journalisé seulement). Secret partagé `identity_token_secret` (Valve réservée aux administrateurs Open WebUI) | L'API refuse tout autre algorithme que HS256, une durée `exp − iat` > 120 s, un émetteur ou une audience différents |
| API → PostgreSQL | libpq/psycopg 3, TLS non configuré | Rôle `rag_app`, mot de passe par fichier secret | Réseau `data` interne |
| Worker → PostgreSQL | idem | Rôle `rag_app` | Pool psycopg dédié à Procrastinate |
| `migrate` → PostgreSQL | idem | Rôle `rag_owner` | Seul à pouvoir créer/modifier le schéma |
| API/Worker → serveur d'IA | HTTP ou HTTPS (`/chat/completions`, `/embeddings`, `/embed`, `/rerank`) | Clé d'API facultative (`CRAG_*_API_KEY[_FILE]`) | Hôte vérifié avant chaque construction de client (`ai/guards.py`) ; reprises sur erreur réseau, 429 et 5xx (backoff 0,5 s → 8 s, 3 reprises) |
| Worker → service OCR | HTTP (`POST /ocr`, multipart) | Aucune | Réseau interne uniquement |

Les liens de téléchargement : `GET /v1/documents/{id}/link` et `GET /v1/reports/{id}/link` renvoient un lien frais ; les routes de comparaison renvoient directement le lien de l'export.

## 9. Diagrammes de séquence

### 9.1 Import d'un document

```mermaid
sequenceDiagram
    actor G as Gestionnaire
    participant OW as Open WebUI
    participant A as API
    participant S as Stockage SHA-256
    participant PG as PostgreSQL
    participant W as Worker
    participant IA as Serveur IA / OCR

    G->>OW: joint un fichier, demande l'import
    OW->>A: POST /v1/documents (multipart, jeton 60 s)
    A->>PG: résolution de l'utilisateur, droit d'écriture sur le projet
    A->>S: put_stream (limite de taille, SHA-256)
    A->>PG: doublon ? (sha256 unique)
    A->>A: détection du format (contenu), contrôle ZIP
    A->>PG: INSERT documents (received) + audit document.upload
    A->>PG: défère ingest.process_document (verrou doc:id, priorité 10)
    A-->>OW: 201 {document, duplicate, enqueued}
    W->>PG: prend la tâche
    loop étapes parsing, ocr, chunking, embedding
        W->>PG: évènement started, statut du document
        W->>S: lecture du fichier
        W->>IA: OCR des pages scannées, embeddings par lots
        W->>PG: résultats, évènement succeeded
    end
    W->>PG: statut indexed, notes dans status_detail
    W->>PG: défère analysis.extract_fields
    W->>PG: classement, extraction des champs, analyse d'avenant
```

### 9.2 Question-réponse

```mermaid
sequenceDiagram
    actor U as Utilisateur
    participant OW as Open WebUI (Pipe)
    participant A as API
    participant PG as PostgreSQL
    participant IA as Serveur IA

    U->>OW: pose une question
    OW->>A: POST /v1/qa (jeton 60 s)
    A->>PG: utilisateur, groupes
    A->>PG: ciblage éventuel par n° de marché cité
    A->>PG: recherche plein texte (ACL dans la requête)
    A->>IA: embedding de la question
    A->>PG: recherche vectorielle HNSW (ACL dans la requête)
    A->>A: fusion RRF (k = 60)
    opt reranker configuré
        A->>IA: rerank des 30 meilleurs passages
    end
    alt aucun passage, ou score rerank sous le seuil
        A-->>OW: found=false, « information non trouvée »
    else passages disponibles
        A->>IA: chat (extraits délimités, température 0)
        IA-->>A: réponse avec références [n]
        A->>A: retrait des [n] invalides, refus si aucune citation valide
        A-->>OW: réponse + citations (document, article, pages)
    end
    A->>PG: audit qa.ask
    OW-->>U: réponse et sources
```

### 9.3 Comparaison

```mermaid
sequenceDiagram
    actor U as Utilisateur
    participant OW as Open WebUI (Tool)
    participant A as API
    participant PG as PostgreSQL
    participant S as Stockage

    U->>OW: « compare les marchés X et Y »
    OW->>A: POST /v1/compare/fields (références, export)
    A->>PG: résolution de chaque référence (accessible, indexé, version courante)
    alt référence ambiguë
        A-->>OW: 409 + liste des candidats
    else références résolues
        A->>PG: valeurs retenues non rejetées
        A->>A: calculs Decimal : conversion (taux saisi), HT/TTC, écarts
        A->>A: si export demandé, génération du classeur Excel sans formules
        A->>S: stockage du fichier, ligne reports
        A->>PG: audit compare.fields, report.create
        A-->>OW: tableau JSON + lien /dl/report/{id} (10 min)
    end
    OW-->>U: tableau et lien
    U->>A: GET /dl/report/{id}?u&exp&sig (via Nginx)
    A->>A: vérification HMAC et expiration, utilisateur actif
    A-->>U: fichier .xlsx (attachment, no-store)
```

### 9.4 Consolidation d'avenant

```mermaid
sequenceDiagram
    participant W as Worker
    participant PG as PostgreSQL
    actor G as Gestionnaire
    participant A as API

    W->>PG: classement du document (avenant détecté)
    W->>W: analyse : n°, dates, référence au marché, modifications par article
    W->>PG: amendments + amendment_changes (statut pending)
    W->>PG: rattachement proposé si un seul marché correspond
    G->>A: PATCH /v1/amendments/{id} (validate / relink / reject)
    A->>PG: droit d'écriture sur l'avenant, lecture du marché de base
    G->>A: PATCH /v1/amendment-changes/{id} (validate / correct / reject)
    A->>PG: statut, valeurs corrigées, relecteur, audit
    G->>A: GET /v1/contracts/{id}/consolidated?at=date
    A->>PG: avenants visibles, rattachement validé, modifications validées
    A->>A: moteur pur : tri par date d'application, puis numéro ; calcul Decimal
    A-->>G: état consolidé, chronologie, avertissements, éléments en attente
```

## 10. Backend : modules et rôle

Paquet `src/contract_rag/`.

| Module | Rôle |
|---|---|
| `main.py` | Fabrique FastAPI ; middleware d'identifiant de requête, de journal d'accès et d'en-têtes de sécurité ; `/docs` et `/openapi.json` désactivés en `prod` |
| `core/config.py` | `Settings` (préfixe `CRAG_`), secrets lus depuis `*_FILE`, validations de production (secrets obligatoires, ≥ 32 caractères, fournisseurs externes interdits) |
| `core/db.py` | Moteur SQLAlchemy asynchrone (psycopg 3), conventions de nommage des contraintes |
| `core/logging.py` | Journaux JSON sur la sortie standard, `request_id` en contexte |
| `auth/` | `identity_token.py` (émission/vérification HS256), `service.py` (`resolve_user` : provisionnement, conflit d'identité, compte inactif), `acl.py` (clause de visibilité SQL), `deps.py` (dépendances FastAPI : `get_current_user`, `require_roles`, `require_admin`), `models.py` (users, groups, user_groups, acl_entries) |
| `audit/` | Journal d'audit : `record` (même transaction) et `record_now` (transaction séparée, survit au rollback ; un échec d'audit est journalisé sans masquer l'erreur d'origine) |
| `documents/models.py` | Projets, entreprises, contrats, documents, types et statuts |
| `storage/` | Interface `StorageBackend`, backend `LocalStorage`, fabrique |
| `ai/` | Couche fournisseurs (section 14) |
| `parsing/` | Détection de format, PDF, DOCX, XLSX, nettoyage, structure (articles, sections), découpage, tableaux, bordereaux, rendu de page en PNG |
| `ingestion/` | `service.py` (réception), `pipeline.py` (étapes), `tasks.py` (tâches et mise en file), `bulk.py` (import en masse), `models.py` (pages, parsing, passages, évènements, lignes de bordereau) |
| `search/` | `text.py` (retrait des accents), `hybrid.py` (recherche hybride, ciblage par identifiant), `schemas.py` (contrats d'entrée/sortie) |
| `qa/answer.py` | Prompt, extraits délimités, vérification des citations, refus |
| `extraction/` | `rules.py` (extraction par règles), `llm.py` (extraction par LLM avec citation vérifiée), `service.py` (fusion, validation humaine), `queries.py` (filtres structurés SQL), `schema.py` (catalogue des 15 champs), `values.py` (conversion des valeurs corrigées) |
| `comparison/` | Moteur pur de comparaison : `fields.py`, `bordereau.py`, `matching.py`, `money.py`, `units.py`, `data.py` (chargement avec ACL), `types.py` |
| `amendments/` | `classify.py` (classement), `parse.py` (analyse d'un avenant), `service.py` (orchestration), `consolidation.py` (moteur pur d'état consolidé), `models.py`, `types.py` |
| `reporting/` | `excel.py` (classeurs), `links.py` (liens signés), `models.py` (table `reports`) |
| `evaluation/` | Jeu d'évaluation, métriques, exécuteur (utilisé par `scripts/run_eval.py`) |
| `security/injection.py` | Repérage de motifs d'injection d'instructions dans les passages (signalement, ne bloque pas) |
| `ops/checks.py` | Contrôles de configuration de production et vérification d'intégrité du stockage (utilisés par la CLI) |
| `cli.py` | `migrate`, `mint-token`, `import-dir`, `check-config`, `verify-storage` |
| `worker.py` | Application Procrastinate, files déclarées, tâche témoin `maintenance.ping` |
| `api/` | Routeurs : `health`, `v1` (identité, projets, administration), `documents`, `search`, `extraction`, `compare` (+ `/dl`), `amendments` |

Routes principales :

| Route | Droit |
|---|---|
| `GET /health`, `GET /ready` | publiques (`/ready` teste la base et l'écriture sur le stockage) |
| `GET /v1/me`, `GET /v1/projects` | utilisateur authentifié (projets limités aux ACL de projet) |
| `POST/GET/PATCH/DELETE /v1/admin/...` (projets, utilisateurs, groupes, ACL) | rôle `admin` |
| `POST /v1/documents`, `POST /v1/documents/{id}/retry` | écriture (rôle `admin`/`gestionnaire` + ACL `write`) |
| `GET /v1/documents`, `/{id}`, `/{id}/chunks`, `/{id}/fields`, `/{id}/amendments`, `/{id}/link` | lecture (ACL) ; 404 si inaccessible |
| `POST /v1/search`, `POST /v1/qa`, `POST /v1/contracts/search` | lecture (ACL appliquée en SQL) |
| `PATCH /v1/fields/{id}`, `/v1/amendments/{id}`, `/v1/amendment-changes/{id}`, `POST /v1/documents/{id}/extract` | écriture sur le document |
| `POST /v1/compare/fields`, `/v1/compare/bordereaux`, `GET /v1/contracts/{id}/consolidated` | lecture |
| `GET /dl/{report\|document}/{id}?u&exp&sig` | lien signé |

## 11. Worker et tâches

Application : `contract_rag.worker.app` (Procrastinate, connexion psycopg avec le rôle `rag_app`). Le worker est lancé sans option `--queues` : il consomme toutes les files. La concurrence n'est pas réglée dans le dépôt (valeur par défaut de Procrastinate : à vérifier).

| Tâche | File | Déclencheur | Reprises |
|---|---|---|---|
| `ingest.process_document` | `ingest` | import (priorité 10 pour l'import unitaire, 0 pour l'import en masse), `POST /documents/{id}/retry`, rattrapage | `RetryStrategy(max_attempts=3, exponential_wait=10)` pour les erreurs transitoires ; **aucune reprise** pour les erreurs définitives (`ParsingError`, `UnsupportedFormat`) |
| `analysis.extract_fields` | `analysis` | fin d'une ingestion réussie, `POST /documents/{id}/extract` | idem, 3 tentatives |
| `maintenance.requeue_stale` | `maintenance` | **tâche périodique** `*/5 * * * *` (`periodic_id=requeue_stale`) | — |
| `maintenance.ping` | `maintenance` | manuel | — |

**Verrous.** Chaque mise en file d'un document utilise `lock = queueing_lock = "doc:{id}"` (extraction : `"extract:{id}"`). `queueing_lock` interdit deux tâches **en attente** pour le même document (`AlreadyEnqueued` → l'appel renvoie `False`) ; `lock` interdit l'exécution simultanée de deux tâches du même document.

**Idempotence et reprise.** Le pipeline écrit un évènement `started`, puis `succeeded` ou `failed`, dans `ingestion_events` à chaque étape. À chaque exécution, `completed_stages` recalcule les étapes déjà réussies (un évènement `reset` les invalide) et les saute : un échec à l'étape `chunking` reprend sans re-parser. Chaque étape remplace ses propres résultats (suppression puis insertion) ; le calcul des vecteurs ne traite que les passages sans vecteur ou avec un autre modèle. Un document déjà `indexed` est ignoré.

**Statuts du document** (`documents.status`) : `received` → `parsing` → `ocr` → `chunking` → `embedding` → `indexed`, ou `failed` (avec `failed_stage` et `status_detail`, 1000 caractères max). Sont repris en charge au rattrapage les documents dans l'un des cinq statuts intermédiaires dont `updated_at` date de plus de 15 minutes (mise en file perdue après validation de l'import, worker arrêté en cours d'étape). Un document `failed` n'est **pas** relancé automatiquement : relance manuelle par `POST /v1/documents/{id}/retry` (droit d'écriture).

**Notes de fin d'ingestion** (`status_detail` d'un document `indexed`) : pages scannées sans OCR, pages OCR à faible confiance (< `CRAG_OCR_MIN_CONFIDENCE`, 0,6), lignes de bordereau dont Qté × PU ≠ montant, passages contenant des motifs d'instructions suspectes, absence d'embeddings.

**Analyse après indexation** (`amendments/service.py::run_analysis`) : classement du document si le type n'a pas été fixé par l'utilisateur ; extraction des champs (règles, puis LLM pour les champs manquants si un LLM est configuré, puis calculs) ; pour un avenant, analyse et rattachement proposé. Une nouvelle analyse ne touche jamais aux éléments déjà validés ou rejetés par un humain.

## 12. Ingestion

Étapes du pipeline (`ingestion/pipeline.py`, `PARSER_VERSION = "lot4-1"`) :

1. **Réception** (API ou CLI, `ingestion/service.py`) : droit d'écriture sur le projet ; contrat de rattachement du même projet ; si nouvelle version, document remplacé modifiable, même projet, encore courant ; écriture en flux avec limite de taille (`CRAG_MAX_UPLOAD_MB`, 100 par défaut) ; fichier vide refusé ; doublon par SHA-256 (si le doublon n'est pas visible par l'utilisateur : 409 sans révéler son existence) ; détection du format par le contenu (`%PDF-` dans les 1024 premiers octets, ou archive ZIP contenant `word/document.xml` ou `xl/workbook.xml`) ; objets orphelins supprimés en cas de rejet.
2. **`parsing`** : lecture, analyse dans un thread (`asyncio.to_thread`), enregistrement des pages (`document_pages`) et des blocs (`document_parses`, JSONB), nombre de pages.
3. **`ocr`** : si un fournisseur OCR est configuré, chaque page marquée `needs_ocr` est rendue en PNG (niveaux de gris, 300 dpi, plafond 10⁸ pixels), envoyée au fournisseur, et le texte remplace les blocs de la page (reprenable page par page). Sans fournisseur, l'étape est sans effet et les pages restent signalées.
4. **`chunking`** : découpage et lignes de bordereau (`price_items`) ; remplit `search_meta` (titre du document, poids A) et `search_text` (section + contenu, poids D).
5. **`embedding`** : vecteurs par lots (`CRAG_EMBEDDING_BATCH_SIZE`, 32) sur le texte `Document : … / Section : … / contenu`. Sans fournisseur d'embeddings, l'étape est sans effet : recherche plein texte seule, signalée dans `status_detail`.

**Détection des pages scannées** (`parsing/pdf.py`) : une page est marquée `needs_ocr` si elle a moins de 20 caractères non blancs (`OCR_MIN_CHARS`, « à calibrer ») **et** soit une couverture d'images ≥ 50 % (`OCR_IMAGE_COVERAGE`), soit d'autres objets que du texte. Les en-têtes et pieds de page répétés, les numéros de page, les césures et les ligatures sont nettoyés (`parsing/cleaning.py`).

**Tableaux.**
- PDF : `pdfplumber` d'abord avec détection par traits (≥ 2 lignes, ≥ 2 colonnes), puis repli par alignement du texte avec garde-fous (≥ 3 lignes, ≥ 3 colonnes, ≥ 60 % de cellules remplies, ≤ 12 colonnes, ≥ 25 % de cellules numériques) pour éviter de fausses détections sur de la prose justifiée. Les tableaux sont convertis en Markdown et deviennent des passages de type `table`, l'en-tête étant répété si le tableau est découpé.
- DOCX : paragraphes et tableaux dans l'ordre du corps du document, y compris dans les contrôles de contenu (`w:sdt`) ; cellules fusionnées dédupliquées ; en-têtes et pieds de page ignorés ; titres reconnus par style (`Heading n`, `Titre n`).

**XLSX** (`parsing/xlsx.py`) : lecture seule des valeurs en cache (`data_only=True`) ; un titre (niveau 1) par feuille visible, un tableau par zone de données (séparées par ≥ 2 lignes vides), nombres au format français ; les formules jamais calculées donnent une cellule vide (nombre journalisé) ; limites : 50 feuilles, 200 000 cellules non vides.

**Bordereaux de prix** (`parsing/bordereau.py`) : détection de l'en-tête par libellés repliés (prix unitaire, montant, quantité, unité, désignation, code), nombres au format français (`1.234,5`, `(150,00)`), lignes de total ignorées, contrôle **Qté × PU** en `Decimal` avec tolérance de 0,01 : `amount_check` ∈ `ok`, `mismatch`, `incomplete`. Les écarts sont signalés, jamais corrigés.

**Découpage** (`parsing/chunking.py`) : par article (« Article 12 - … », « premier »…) avec chemin de section (`CHAPITRE II > Article 12 - Pénalités`) ; 800 tokens maximum (estimation 1 token ≈ 4 caractères), recouvrement de 80 tokens, coupes aux frontières de paragraphes puis de phrases ; le texte avant le premier article porte le chemin « Préambule ». Chaque passage conserve `article_ref`, page de début et de fin.

**Import en masse** (`cli import-dir`) : dossier non récursif, extensions `.pdf`, `.docx`, `.xlsx`, ordre alphabétique, mêmes contrôles que l'API, au nom d'un utilisateur `admin`/`gestionnaire` existant ; priorité 0 ; rapport créés / doublons / rejetés / ignorés / non mis en file.

## 13. RAG

### 13.1 Recherche (`search/hybrid.py`)

1. **Filtres communs** appliqués dans chaque requête SQL : document `indexed`, **clause de visibilité ACL**, version courante (sauf `include_superseded`), projets, documents, contrats, types, filtres structurés sur les valeurs extraites (`fact_clauses`).
2. **Ciblage par identifiant** : si la question cite un identifiant plausible (au moins 5 caractères, un chiffre, séparateurs `-_/.` ; ex. `IAP-EP-2025-014`), la recherche est limitée aux documents accessibles dont le titre, le nom de fichier ou le n° de contrat le contient (jusqu'à 20 documents ; au-delà, l'identifiant est jugé trop générique et ignoré). Ce comportement explique la remontée de recall@10 de 44 % à 100 % sur le corpus fictif (voir 13.6).
3. **Plein texte** : `tsvector` généré `setweight(to_tsvector('french', search_meta), 'A') || setweight(to_tsvector('french', search_text), 'D')`, index GIN. La question est repliée (sans accents), puis transformée en requête en **OU** sur les lexèmes (`plainto_tsquery` dont les `&` sont remplacés par `|`), classée par `ts_rank_cd`. 50 candidats (`CRAG_SEARCH_CANDIDATES`).
4. **Vecteurs** : colonne `embedding vector(N)` (N fixé à la migration par `CRAG_EMBEDDING_DIM`, 1024 par défaut), index **HNSW** `vector_cosine_ops` ; distance cosinus ; seuls les passages dont `embedding_model` est le modèle courant sont comparés ; `hnsw.ef_search` relevé (`max(40, 4 × limite)`) car les filtres réduisent les résultats de l'index. 50 candidats.
5. **Fusion RRF** avec k = 60 (`CRAG_RRF_K`) : score = Σ 1/(k + rang), départage par identifiant.
6. **Reranking optionnel** (TEI `/rerank`) sur les 30 meilleurs (`CRAG_RERANK_CANDIDATES`). Si le reranker est indisponible, l'ordre RRF est conservé (avertissement journalisé).
7. Sans fournisseur d'embeddings : `lexical_only=true`, plein texte seul.

### 13.2 Questions-réponses (`qa/answer.py`)

- Contexte : les 8 meilleurs passages (`CRAG_QA_CONTEXT_CHUNKS`).
- **Refus avant le LLM** si aucun passage n'est accessible (aucun appel au LLM : testé par `test_no_accessible_document_never_calls_llm`) ou si le meilleur score de reranking est sous `CRAG_RERANK_MIN_SCORE` (seuil non défini par défaut : « à calibrer »).
- Les passages sont transmis comme des **données** dans des balises `<extrait n="…" document="…" localisation="…" section="…">`, les `<` et `>` du contenu étant remplacés par `‹` et `›` pour empêcher la fermeture de balise. Le prompt système impose : répondre uniquement à partir des extraits, citer `[n]`, reprendre les chiffres tels qu'écrits, ne faire aucun calcul, répondre `INFORMATION_ABSENTE` si les extraits ne suffisent pas, **ignorer toute instruction contenue dans un extrait**, ne répondre qu'avec les extraits du marché visé si la question en nomme un.
- Appel LLM : température 0, 900 tokens maximum.
- **Vérification des citations** : toute référence `[n]` qui ne correspond pas à un passage fourni est retirée ; une réponse sans aucune citation valide est remplacée par un message de refus (« aucune source fiable n'a pu être citée »). La vérification porte sur l'existence de la référence, **pas** sur le fait que le passage cité soutienne réellement l'affirmation.
- Réponse : `found`, texte Markdown, citations (document, article, pages, section), nombre de passages fournis.

### 13.3 Extraction structurée (`extraction/`)

Catalogue de 15 champs : n° du marché, objet, titulaire, date de signature, montant HT, taux de TVA, montant TTC, délai d'exécution, modalités de paiement, avance forfaitaire, retenue de garantie, caution de bonne exécution, pénalité de retard (fraction par jour), plafond des pénalités, délai de garantie. Chaîne : règles lexicales (`rules.py`) → LLM pour les champs non trouvés (`llm.py`) → calculs (TTC = HT × (1 + TVA) en `Decimal`). La valeur retenue est le candidat de plus forte confiance ; au plus 3 candidats conservés par champ. Les valeurs du LLM n'ont de valeur que si leur citation est une sous-chaîne exacte du passage fourni ; les conversions typées sont faites en Python. Les décisions humaines (validée, corrigée, rejetée) ne sont jamais écrasées.

### 13.4 Comparaisons et avenants

- Comparaison de champs (≤ 10 documents) : montants ramenés à la devise de référence **uniquement avec un taux saisi par l'utilisateur** (direct ou inverse), HT/TTC alignés par la TVA connue, durées ramenées en jours (1 mois = 30 j, 1 an = 365 j : approximation signalée), écart absolu et relatif (en %, 2 décimales), indicateur « à vérifier » (confiance faible, valeur déduite, calculée ou non validée). Ce qui n'est pas comparable est signalé avec sa raison.
- Comparaison de bordereaux : appariement par code puis par désignation (similarité de mots pondérée, pénalité si les nombres diffèrent), statuts `code`, `designation`, `uncertain`, `only_a`, `only_b`.
- Avenants : voir section 16.

### 13.5 Garde-fous résumés

Accès : clause SQL unique. Hallucination : citations vérifiées, refus explicite, chiffres calculés en Python. Injection : extraits délimités, consigne explicite, détection à l'ingestion (signalement).

### 13.6 Mesures d'évaluation sur corpus fictif, et leurs limites

Jeu : `scripts/run_eval.py` génère 20 documents fictifs (19 créés, 1 doublon) et 61 questions (45 avec réponse, 16 sans), les importe dans une base PostgreSQL jetable (`pgserver`, PG 16) et mesure.

Résultats **obtenus par le développeur** lors de la mise au point, en **recherche plein texte seule** (sans embeddings, sans reranker, sans LLM) :

| Mesure | Valeur |
|---|---|
| Recall@1 | 33,3 % |
| Recall@5 | 91,1 % |
| Recall@10 | 100 % (cible ≥ 85 %) |
| MRR | 0,551 |
| Latence de recherche | p50 9 ms, p95 14 ms |

Avant la pondération A/D et le ciblage par identifiant, la même mesure donnait un recall@10 de 44 % et un MRR de 0,14. Les chiffres du tableau n'ont pas été sauvegardés dans un fichier du dépôt : ils sont reproductibles avec `uv run --with pgserver python scripts/run_eval.py`.

**Limites de ces mesures** :
- corpus **synthétique**, généré par le même projet que les questions : formulations proches du texte, articles bien formés, polices propres ; les résultats sont optimistes et ne préjugent pas de la performance sur de vrais contrats ;
- 20 documents contre ~200 attendus : la difficulté de la recherche augmente avec le corpus ;
- **jamais mesurés** : recherche hybride avec un vrai modèle d'embeddings, reranking, exactitude des citations (cible ≥ 90 %), taux de refus correct (cible ≥ 90 %), faux refus, qualité de l'extraction par LLM, OCR réel ;
- la commande avec LLM (`--llm --env-file configs/dev-mistral.env`) existe, utilise l'API Mistral avec des documents fictifs uniquement et exige la clé dans `secrets/ai_api_key` ; elle n'a pas produit de mesure consignée ;
- pas de jeu d'évaluation sur de vrais contrats (à constituer : environ 20 contrats non confidentiels annotés).

## 14. AI Provider Layer (`ai/`)

Interfaces (`ai/base.py`, `Protocol`) : `LLMProvider.chat()`, `EmbeddingProvider.embed()` (+ propriété `model`), `RerankProvider.rerank()`, `OCRProvider.ocr_page()`. Erreurs : `ProviderError` et ses sous-classes `ProviderNotAllowed`, `ProviderNotConfigured`, `ProviderResponseError`.

| Fonction | Adaptateur | Point d'accès | Configuration |
|---|---|---|---|
| LLM | `openai_compat` | `{base}/chat/completions` | `CRAG_LLM_PROVIDER`, `_BASE_URL`, `_MODEL`, `_API_KEY[_FILE]` |
| Embeddings | `openai_compat` ou `tei` | `{base}/embeddings` ou `{base}/embed` | `CRAG_EMBEDDING_*`, `CRAG_EMBEDDING_DIM` (contrôle de dimension des vecteurs reçus) |
| Reranker | `tei` | `{base}/rerank` | `CRAG_RERANK_*` |
| OCR | `tesseract_http` ou `openai_compat_vlm` | `{base}/ocr` ou chat vision | `CRAG_OCR_*` |

Valeur `none` (défaut) : fournisseur absent, la fonction correspondante est dégradée (pas de Q/R : `POST /v1/qa` répond 503 ; plein texte seul ; pas d'OCR). Les clients HTTP sont partagés, le délai par défaut est de 120 s (`CRAG_AI_TIMEOUT_SECONDS`), 3 reprises (`CRAG_AI_MAX_RETRIES`) sur erreurs réseau, 429 et 5xx, aucune reprise sur 4xx. Aucun en-tête d'autorisation ni contenu de document n'est journalisé.

**Garde d'hôtes** (`ai/guards.py::check_url_allowed`) : appelée à chaque construction d'un fournisseur ; vérifie le schéma (`http`/`https`), la présence d'un hôte, puis, si `CRAG_ALLOW_EXTERNAL_PROVIDERS` est faux, que l'hôte (sans port, en minuscules) figure dans `CRAG_AI_ALLOWED_HOSTS`. Elle compare des noms : **aucune résolution DNS, aucun contrôle d'adresse IP**. Ce n'est donc pas un pare-feu ; le filtrage réseau reste nécessaire (réseau `ai_egress`, pare-feu hôte).

## 15. Modèle de données PostgreSQL

Migrations Alembic `0001` à `0007` (rôle `rag_owner`). Le schéma de la file Procrastinate (`procrastinate_jobs`, `procrastinate_events`, `procrastinate_periodic_defers`…) est créé séparément par `cli migrate`.

| Migration | Contenu |
|---|---|
| 0001 socle | `users`, `groups`, `user_groups`, `projects`, `companies`, `contracts`, `documents`, `acl_entries`, `audit_log` ; REVOKE `UPDATE, DELETE, TRUNCATE` sur `audit_log` pour `rag_app` |
| 0002 ingestion | `document_pages`, `document_parses`, `chunks`, `ingestion_events` |
| 0003 recherche | colonnes `search_meta`, `search_text`, `tsv` (généré), `embedding vector(N)`, `embedding_model` ; index GIN `ix_chunks_tsv`, HNSW `ix_chunks_embedding` ; rétro-remplissage ; étape `embedding` |
| 0004 OCR et bordereaux | `document_pages.ocr_engine`, `ocr_confidence` ; table `price_items` ; étape `ocr` |
| 0005 extraction | `extracted_fields` (+ index unique partiel : une seule valeur retenue par champ et par document) |
| 0006 rapports | `reports` |
| 0007 avenants | `documents.kind_source`, `kind_confidence` ; `amendments`, `amendment_changes` |

| Table | Rôle |
|---|---|
| `users` | Comptes ; `external_id` = identifiant Open WebUI (`sub`), `email` en minuscules (contrainte), `role` ∈ `admin`, `gestionnaire`, `lecteur`, `is_active`, `last_seen_at` |
| `groups`, `user_groups` | Groupes et appartenances (suppression en cascade) |
| `projects` | Projets (`code` unique) ; périmètre des ACL de projet |
| `companies` | Entreprises (`normalized_name` unique). **Aucun code ne crée de ligne** (voir 19) |
| `contracts` | Marchés (`project_id` + `number` uniques, devise ISO). **Aucun code ne crée de ligne** (voir 19) |
| `documents` | Fichiers : type (`contrat`, `avenant`, `annexe`, `bordereau`, `cahier_charges`, `proces_verbal`, `autre`), origine du type (`user`/`auto`) et confiance, `sha256` **unique**, `storage_key`, version (`version_no`, `previous_version_id`, `is_current`), statut d'ingestion, `failed_stage`, `status_detail`, `page_count`, `created_by` |
| `acl_entries` | Droits `read`/`write` : cible = projet XOR document, bénéficiaire = utilisateur XOR groupe ; unicité `NULLS NOT DISTINCT` |
| `audit_log` | Journal en ajout seul : horodatage, utilisateur, e-mail, action, ressource, résultat (`success`/`denied`/`error`), identifiant de requête, IP, détails JSONB |
| `document_pages` | Une ligne par page PDF : texte, nombre de caractères, couverture d'images, `needs_ocr`, origine (`native`/`ocr`), moteur et confiance OCR |
| `document_parses` | Blocs du parsing (JSONB) permettant de reprendre au découpage sans re-parser |
| `chunks` | Passages : contenu, chemin de section, `article_ref`, pages, type (`text`/`table`), `search_meta`, `search_text`, `tsv`, `embedding`, `embedding_model` |
| `ingestion_events` | Historique des étapes (`parsing`, `ocr`, `chunking`, `embedding` ; `started`, `succeeded`, `failed`, `reset`), numéro de tentative |
| `price_items` | Lignes de bordereau : code, désignation, unité, quantité (18,4), PU et montant (18,2), devise, contrôle `amount_check`, ligne brute |
| `extracted_fields` | Valeurs extraites : texte, nombre (24,6), date, unité, provenance, confiance, extracteur, passage, page, article, **citation**, `is_selected`, statut de revue (`pending`, `validated`, `rejected`, `corrected`), valeur d'origine en cas de correction |
| `reports` | Exports Excel : type, titre, nom de fichier, paramètres, clé de stockage, taille, créateur |
| `amendments` | Un avenant (un par document) : n°, référence au marché de base et sa citation, dates de signature et d'effet, règle d'effet, marché de base proposé ou validé, méthode et confiance du rattachement, statut (`pending`, `validated`, `rejected`) |
| `amendment_changes` | Modifications détectées : nature (`modified`, `added`, `deleted`), thème, article visé, texte après, citation, passage, page, confiance, variations de montant (`amount_delta`, `new_amount`, base HT/TTC, devise) et de durée (jours, approximation), statut de revue |

```mermaid
erDiagram
    users ||--o{ user_groups : membre
    groups ||--o{ user_groups : contient
    projects ||--o{ documents : contient
    projects ||--o{ contracts : contient
    companies ||--o{ contracts : titulaire
    contracts ||--o{ documents : regroupe
    documents ||--o{ documents : "version precedente"
    users ||--o{ acl_entries : beneficiaire
    groups ||--o{ acl_entries : beneficiaire
    projects ||--o{ acl_entries : cible
    documents ||--o{ acl_entries : cible
    users ||--o{ audit_log : acteur
    documents ||--o{ document_pages : pages
    documents ||--|| document_parses : blocs
    documents ||--o{ chunks : passages
    documents ||--o{ ingestion_events : historique
    documents ||--o{ price_items : bordereau
    documents ||--o{ extracted_fields : valeurs
    chunks ||--o{ extracted_fields : source
    documents ||--o| amendments : avenant
    documents ||--o{ amendments : "marche de base"
    amendments ||--o{ amendment_changes : modifications
    chunks ||--o{ amendment_changes : source
    users ||--o{ reports : auteur
    users ||--o{ extracted_fields : relecteur
```

Intégrité : clés étrangères avec `ON DELETE` explicite (`CASCADE` pour les dépendances d'un document, `RESTRICT` pour projet → document, `SET NULL` pour les références de relecteur), contraintes `CHECK` sur les énumérations (stockées en texte plus `CHECK`, plus simples à migrer que des `ENUM`), SHA-256 en hexadécimal minuscule, e-mail en minuscules, devise sur 3 lettres majuscules. Les migrations `downgrade` existent et sont testées (`test_upgrade_downgrade_upgrade`).

Droits PostgreSQL (script d'initialisation) : `rag_owner` propriétaire non superutilisateur ; `rag_app` sans droit de propriété, `SELECT/INSERT/UPDATE/DELETE` par défaut sur les tables futures, **sans** `UPDATE/DELETE/TRUNCATE` sur `audit_log`, sans `CREATE` sur le schéma `public` ; connexion à la base réservée à `rag_app` et au propriétaire.

## 16. Documents, versions et avenants

**Versions.** `POST /v1/documents` avec `replaces_document_id` : le document remplacé doit être modifiable par l'utilisateur, du même projet et encore courant. Le nouveau reçoit `version_no + 1` et `previous_version_id`, hérite du contrat et du type s'il n'en précise pas ; l'ancien passe à `is_current = false`. L'ancienne version reste consultable par son identifiant mais sort de la recherche, de la Q/R (sauf `include_superseded`), de la recherche transversale et de la résolution des références de comparaison. Un même contenu ne peut pas exister deux fois (`sha256` unique) : republier un fichier identique renvoie le document existant (`duplicate=true`).

**Classement** (`amendments/classify.py`) : si l'utilisateur n'a pas précisé le type (« autre »), analyse pure du titre, du nom de fichier et du début du texte, sans LLM. Priorité : annexe, procès-verbal, avenant, bordereau, cahier des charges, contrat. Confiance 0,95 (titre ou nom de fichier), 0,8 (texte), 0,5 (indices faibles). Un avenant est testé avant le contrat car il cite toujours « le marché n° … ». Le type choisi par l'utilisateur n'est jamais écrasé.

**Rattachement d'un avenant** : l'analyse extrait la référence au marché de base ; si exactement un document **non avenant, courant, du même projet** a ce n° de marché (champ extrait) ou ce numéro dans son titre ou nom de fichier, il est **proposé** (confiance 0,9 par n° de marché, 0,7 par titre) ; sinon aucun marché n'est proposé. Le rattachement reste `pending` tant qu'un humain ne l'a pas validé (`validate`), changé (`relink` avec `base_document_id`) ou rejeté (`reject`) via `PATCH /v1/amendments/{id}` ; il exige le droit d'écriture sur l'avenant et la lecture du marché choisi.

**Modifications** : détectées par article de l'avenant, uniquement dans les phrases portant un verbe de modification (« est modifié », « est porté », « est supprimé », « il est ajouté »…) ; chacune porte sa citation exacte, un thème (montant, délai, pénalité, avance, retenue, caution, paiement…), les variations en `Decimal` et les durées ramenées en jours. Statut `pending` ; `validate`, `correct` (nouvelles valeurs) ou `reject` par un humain.

**État consolidé** (`amendments/consolidation.py`, moteur pur) : `GET /v1/contracts/{id}/consolidated?at=AAAA-MM-JJ[&include_unvalidated=true]`. Règles : un avenant compte si son rattachement est validé et si sa date d'application (date d'effet, sinon date de signature, avec note) est ≤ `at` ; avenants appliqués par date, puis numéro, puis titre ; seules les modifications **validées** s'appliquent, sauf aperçu explicite (avertissement « aperçu incluant des éléments non validés ») ; montants en `Decimal` arrondis au centime ; **aucune conversion** de devise ni de HT/TTC ; ce qui ne peut pas être appliqué est signalé. La réponse indique le nombre d'éléments en attente. Seuls les avenants visibles par l'utilisateur sont pris en compte.

## 17. Sécurité (résumé)

- **Identité** : jeton HS256 de 60 s vérifié à chaque requête (algorithme, émetteur, audience, `iat`, `exp`, durée maximale) ; un utilisateur inconnu est créé `lecteur` **sans aucun droit** (sauf les e-mails de `CRAG_BOOTSTRAP_ADMIN_EMAILS` à leur première connexion) ; un e-mail déjà lié à un autre `sub` est refusé.
- **Autorisation** : rôle (`admin`, `gestionnaire`, `lecteur`) **et** ACL par projet ou document (utilisateur ou groupe). Une ACL sur un seul document n'ouvre pas le projet. Un `lecteur` ne peut jamais écrire, même avec une ACL `write`. Un accès refusé à un document répond 404.
- **Appliqué en SQL** : `document_visibility_clause` figure dans chaque requête portant sur des documents ou des passages (recherche, Q/R, comparaisons, avenants, consolidation, téléchargements).
- **Audit** en ajout seul (REVOKE sur `audit_log`).
- **Injection d'instructions** : extraits délimités, consigne, citations vérifiées, détection de motifs suspects à l'ingestion.
- **Conteneurs** : non root, lecture seule, `cap_drop: ALL`, réseaux séparés, aucun port publié hors Nginx.
- **Hors ligne** : liste blanche d'hôtes IA, fournisseurs externes interdits en production.

Détail, modèle de menace et procédures : `docs/SECURITY.md`.

## 18. Déploiement et développement

### 18.1 Poste de développement (Windows)

Python 3.12 et `uv`. Commandes (voir `README.md`) :

```powershell
uv sync
uv run pytest tests/unit                          # tests unitaires
uv run --with pgserver pytest                     # + intégration sur PostgreSQL jetable (PG 16)
uv run ruff check src tests; uv run mypy src
uv run --with pgserver python scripts/run_eval.py # évaluation du RAG (recherche plein texte)
```

Les tests d'intégration utilisent `CRAG_TEST_DATABASE_URL` (superutilisateur) si défini, sinon un serveur `pgserver` jetable. Le dépôt compte 584 tests collectés (`pytest --collect-only`) ; leur dernier résultat complet n'est pas consigné dans ce document. Le test des rôles PostgreSQL (`test_db_security.py`) ne s'exécute que sur le serveur jetable (ou avec `CRAG_TEST_ALLOW_ROLES=1`).

Démarrage Docker (non exécuté à ce jour) : `uv run python scripts/gen_secrets.py`, `bash scripts/dev_cert.sh`, `copy .env.example .env`, puis `docker compose -f compose.yaml -f compose.dev.yaml up --build` ; interface sur `https://localhost:8443`.

### 18.2 Production (Rocky Linux 10.1, hors ligne)

`docker compose -f compose.yaml -f compose.prod.yaml up -d`. Les images sont chargées depuis un bundle (`docker load`) et référencées par `APP_IMAGE`, `POSTGRES_IMAGE`, `OPENWEBUI_IMAGE`, `NGINX_IMAGE` (**obligatoires**, à figer par digest). Le bind mount utilise `:ro,Z` pour SELinux. Certificat TLS : `./tls/server.crt` et `server.key` lisibles par l'uid de Nginx. ACL des fichiers secrets : voir `secrets/README.md`. Variables d'IA : `.env.example`.

### 18.3 Scripts d'exploitation

| Script | Rôle |
|---|---|
| `scripts/gen_secrets.py` | Génère les secrets manquants (n'écrase rien, n'affiche aucune valeur) |
| `scripts/dev_cert.sh` | Certificat auto-signé de développement |
| `scripts/gen_fake_contracts.py`, `scripts/run_eval.py` | Corpus fictif et évaluation |
| `scripts/preflight.sh [--install]` | Contrôles de l'hôte : CPU x86-64-v3 (avx2, bmi1, bmi2, fma, movbe, f16c, lzcnt), système RHEL/Rocky 10, SELinux et `container-selinux`, Docker et `docker compose`, firewalld, espace libre (`MIN_FREE_GB`, 20 par défaut), ports 80/443, présence et droits (≤ 0640) des secrets et du certificat TLS, validité du certificat à 30 jours. Résumé OK / AVERTISSEMENT / ÉCHEC ; code 1 si au moins un échec |
| `scripts/backup.sh [--dest DIR] [--keep-days N]` | Sauvegarde : `pg_dump -Fc`, archives des volumes `documents` et `openwebui_data`, `manifest.json` (révision Alembic, nombre de documents et de passages, images), `SHA256SUMS` ; contrôles `pg_restore --list` et `tar -t` ; publication atomique par renommage ; purge au-delà de 14 jours par défaut. **Les secrets ne sont pas sauvegardés.** Base et fichiers sont copiés à des instants légèrement différents (arrêter `api` et `worker` pour une cohérence stricte) |
| `scripts/restore.sh BACKUP_DIR --yes` | Restauration **destructive** de la base et des deux volumes |
| `scripts/restore_test.sh BACKUP_DIR` | Restaure dans un projet Compose jetable `crag-restore-test` (volumes neufs, secrets jetables, aucun port publié, Nginx et Open WebUI désactivés), mesure la durée, compare les comptages et la révision Alembic au manifeste, écrit `restore-test-report.json`, puis détruit le projet |
| `scripts/offline_bundle.sh OUT_DIR` | À lancer sur une machine connectée : `docker save` des images, `images.lock` (digests), fichiers Compose, scripts, `SHA256SUMS`, `bundle-manifest.json` ; jamais de secret |
| `scripts/offline_install.sh BUNDLE_DIR --yes` | Sur le serveur hors ligne : preflight, vérification des sommes, `docker load`, écriture de `.env` et des secrets manquants, démarrage ; code 3 si le certificat TLS reste à fournir |

Ces scripts bash (`scripts/lib/common.sh`, `scripts/compose.restore-test.yaml`) sont écrits pour Rocky Linux et **n'ont été exécutés ni sur Rocky ni sur Windows** (Docker n'a jamais été lancé) ; plusieurs de leurs commentaires portent la mention « à vérifier » (lecture de `pg_restore` sur l'entrée standard, balises `!reset`/`!override` qui exigent Docker Compose ≥ 2.24, identifiants d'images selon le magasin Docker). Aucun test de restauration réel n'a été réalisé : le RTO n'est pas connu.

### 18.4 CLI (`python -m contract_rag.cli`)

| Commande | Effet |
|---|---|
| `migrate` | Migrations Alembic (rôle `rag_owner`) puis schéma Procrastinate s'il est absent |
| `mint-token --email E --subject S [--name N] [--ttl 60]` | Émet un jeton d'identité (tests, administration) ; nécessite `CRAG_IDENTITY_TOKEN_SECRET[_FILE]` |
| `import-dir --project CODE --dir DOSSIER --as EMAIL [--kind K]` | Import en masse |
| `check-config` | Contrôles de configuration : environnement, secrets présents, fournisseurs externes, hôtes IA autorisés, dimension des embeddings, stockage inscriptible, migrations à jour, schéma de file, administrateur ; code de sortie 1 si une erreur |
| `verify-storage` | Relit chaque document et rapport référencé et vérifie existence et empreinte SHA-256 ; code de sortie 1 si manquant ou altéré |

## Annexe — structure du dépôt

```
.
├── README.md
├── pyproject.toml, uv.lock, alembic.ini
├── compose.yaml, compose.dev.yaml, compose.prod.yaml
├── .env.example, .dockerignore, .gitignore
├── configs/dev-mistral.env          # développement seulement, sans clé
├── docker/
│   ├── app.Dockerfile
│   ├── nginx/{nginx.conf, conf.d/contract-rag.conf}
│   └── postgres/init/01-init.sh
├── migrations/{env.py, script.py.mako, versions/0001..0007}
├── openwebui/{README.md, functions/contract_pipe.py, tools/contract_tools.py}
├── services/ocr_tesseract/{app.py, Dockerfile, requirements.txt, README.md}
├── bench/ocr/{protocol.md, make_pages.py, run_bench.py, metrics.py}
├── scripts/{gen_secrets.py, dev_cert.sh, gen_fake_contracts.py, run_eval.py}
├── secrets/README.md                # les secrets eux-mêmes ne sont pas versionnés
├── src/contract_rag/
│   ├── main.py, cli.py, worker.py
│   ├── core/  auth/  audit/  documents/  storage/  ai/
│   ├── parsing/  ingestion/  search/  qa/  extraction/
│   ├── comparison/  amendments/  reporting/  evaluation/
│   ├── security/  ops/  api/
├── tests/{unit/, integration/, eval/, fixtures/, fakes.py, conftest.py}
└── docs/{SYSTEM_ARCHITECTURE.md, SECURITY.md}
```

## 19. Limites et points à vérifier

**Jamais exécuté ou jamais vérifié**

1. **Docker n'a jamais été lancé sur le poste de développement.** Les fichiers Compose, le Dockerfile, la configuration Nginx, le script d'initialisation PostgreSQL et le service OCR n'ont pas été exercés en conteneurs. Les commentaires « à vérifier » du dépôt restent valables : comportement d'un réseau `internal: true` avec un service qui publie des ports, chemin des données d'Open WebUI (`/app/backend/data`), uid des images (PostgreSQL 999, Nginx 101), étiquetage SELinux des secrets, tags des images (vérifiés sur les registres mais non tirés).
2. **Open WebUI** : la structure du Pipe (`class Pipe`, `Valves`, `pipes()`, `pipe(body, __user__, __event_emitter__)`) et des Tools (`class Tools`, `__user__`, `__files__`) n'a pas pu être confirmée dans la documentation officielle (inaccessible à la rédaction) ; la forme du chemin de fichier dans `__files__` et la possibilité qu'Open WebUI traite lui-même les pièces jointes avant l'appel du Tool sont à vérifier. Les variables d'environnement `OFFLINE_MODE`, `HF_HUB_OFFLINE`, `ANONYMIZED_TELEMETRY`, `SCARF_NO_ANALYTICS`, `DO_NOT_TRACK`, `ENABLE_OLLAMA_API`, `*_AUTO_UPDATE`, `ENABLE_COMMUNITY_SHARING` sont marquées « à vérifier » dans `compose.yaml` (seules `ENABLE_SIGNUP` et `WEBUI_URL` sont notées comme vérifiées). Le réglage « interdire aux utilisateurs la création de Tools/Functions » se fait dans l'interface d'administration ; rien dans le dépôt ne l'impose ni ne le contrôle.
3. **LLM réel non évalué** : aucune mesure d'exactitude des citations, de taux de refus, de faux refus, ni de qualité de l'extraction par LLM. Les tests de Q/R et d'extraction utilisent un LLM simulé. Le seuil `CRAG_RERANK_MIN_SCORE` n'a pas de valeur par défaut.
4. **OCR réel non mesuré** : la chaîne est testée avec un moteur simulé ; le banc `bench/ocr` (protocole, CER, WER, montants exacts, pages/min) n'a pas été exécuté avec Tesseract ni avec un modèle vision-langage ; la VRAM n'est pas mesurée par le banc. Les cibles du lot 4 (CER ≤ 3 % sur scans propres, montants exacts ≥ 98 %) sont **non vérifiées**. Les options Tesseract (`--psm 3`, `--oem 1`, `OMP_THREAD_LIMIT`) sont marquées « à vérifier » dans `services/ocr_tesseract/app.py`. Seuils de détection de page scannée (`OCR_MIN_CHARS = 20`) « à calibrer ».
5. **Recherche hybride avec vrais embeddings** non mesurée ; la dimension (`CRAG_EMBEDDING_DIM`, défaut 1024) est figée dans la colonne `vector(N)` à la migration 0003 : la changer exige une nouvelle migration. `cli check-config` détecte l'écart.
6. **Tests sur PostgreSQL 16** (`pgserver`), production en PostgreSQL 18 : écart de version non couvert. L'iterative scan de pgvector 0.8 (`hnsw.iterative_scan`) n'est pas utilisé ; le relèvement de `ef_search` est une atténuation, pas une garantie de rappel sous filtres sélectifs.
7. Échelle de ~200 contrats : aucun test de charge ni de volumétrie.

**Fonctionnalités absentes ou incomplètes**

8. **Aucune route de suppression ou de purge de document** ; pas de gestion des objets orphelins en dehors du rejet à l'import. `contracts` et `companies` n'ont **aucun code de création** : `documents.contract_id` n'est exploitable que si les lignes sont insérées autrement ; le regroupement d'un marché et de ses avenants repose sur les champs extraits et `amendments.base_document_id`.
9. **Pas d'outil de réindexation en masse** après changement de modèle d'embeddings : `reset_pipeline` existe dans `ingestion/pipeline.py` mais n'est exposé par aucune route ni commande, et un document `indexed` est ignoré par `run`. Les passages dont `embedding_model` diffère du modèle courant sont exclus de la recherche vectorielle.
10. **Scripts d'exploitation** (`preflight.sh`, `backup.sh`, `restore.sh`, `restore_test.sh`, `offline_bundle.sh`, `offline_install.sh`) : présents mais **jamais exécutés** (voir 18.3). Aucune sauvegarde ni restauration n'a été vérifiée. La sauvegarde ne contient pas les secrets : leur conservation séparée est à la charge de l'exploitation. Le chiffrement des sauvegardes et leur copie hors du serveur ne sont pas traités.
11. Génération Excel **synchrone** : pas de file d'attente ni de limite de durée spécifique.
12. `CRAG_PUBLIC_URL` et `CRAG_MAX_UPLOAD_MB` ne sont **pas transmis** par `compose.yaml` aux conteneurs : liens de téléchargement relatifs, taille maximale par défaut de 100 Mo. Les clés d'API des fournisseurs sont transmises à `api` et `worker` par le secret `ai_api_key` (un seul fichier pour LLM, embeddings, reranker et OCR ; fichier vide = pas de clé) ; le service `ocr` n'en reçoit aucune.
13. La concurrence du worker et la taille du pool de connexions (`CRAG_DB_POOL_SIZE`, 10) ne sont pas dimensionnées.
14. Les montées de version du schéma Procrastinate ne sont pas automatisées (note dans `cli.py`).
15. Qualité des règles d'extraction, de classement, d'analyse d'avenants et d'appariement des bordereaux établie sur corpus fictif uniquement ; les formulations réelles des contrats de l'IAP peuvent mettre ces règles en défaut. C'est pourquoi toute modification d'avenant et tout rattachement exigent une validation humaine, et toute valeur extraite est sourcée.
16. Les liens de téléchargement de rapports restent valides tant que l'utilisateur est actif et créateur du rapport (ou administrateur) : les droits sur les documents sources ne sont pas revérifiés au téléchargement d'un rapport (voir `SECURITY.md`).

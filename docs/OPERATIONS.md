# Guide d'exploitation — Contract RAG

> **Statut : document de travail (lot 3 MVP), non validé sur serveur réel.**
> Docker n'a jamais été lancé sur le poste de développement : aucune commande Compose
> décrite ici n'a été exécutée. Tout ce qui est marqué **(à vérifier)** doit être confirmé
> sur le premier serveur, puis le marqueur retiré. Les éléments marqués **(à venir)** n'existent
> pas encore dans le dépôt.
>
> Rédigé le 2026-12-03. Sources : `README.md`, `compose*.yaml`, `.env.example`, `secrets/README.md`,
> `docker/`, `src/contract_rag/` (configuration `CRAG_*`, CLI, API), `openwebui/`, `services/ocr_tesseract/`,
> `bench/ocr/`.

## Sommaire

1. Prérequis serveur
2. Installation hors ligne pas à pas
3. Fournisseurs IA internes
4. Import initial des documents
5. Sauvegarde et restauration
6. Mises à jour
7. Journaux et supervision
8. Dépannage
9. Exploitation de l'OCR
10. Points à vérifier sur le premier serveur réel

---

## 1. Prérequis serveur

| Élément | Exigence | Statut |
|---|---|---|
| Processeur | x86-64-v3 (AVX2 notamment) | Exigence fournie ; vérification : `/lib64/ld-linux-x86-64.so.2 --help` doit lister `x86-64-v3` parmi les niveaux supportés (à vérifier) |
| Système | Rocky Linux 10.1 | Cible ; installation minimale, mises à jour de sécurité appliquées avant installation |
| Mémoire vive | (à confirmer après mesure) | Pas de valeur retenue dans le dépôt. Postes consommateurs : PostgreSQL, worker d'ingestion, OCR Tesseract (CPU) |
| Disque | (à confirmer) | Trois volumes à dimensionner : `pg_data` (base), `documents` (fichiers bruts adressés par SHA-256, croissance proportionnelle aux imports), `openwebui_data` |
| Docker | Docker CE depuis le dépôt RHEL | Prise en charge de Rocky Linux 10.1 par Docker CE : **à vérifier**. Version de Compose : plugin `docker compose` v2 (à vérifier) |
| SELinux | `enforcing` | Les montages de `compose.prod.yaml` portent le suffixe `:Z` (relabel privé) ; secrets et certificats peuvent nécessiter un contexte adapté (à vérifier) |
| Pare-feu | firewalld | Entrées entrantes : 443 et 80 uniquement (vers Nginx). Sortie : seul le serveur IA doit être joignable (voir ci-dessous) |
| Accès | compte d'exploitation dédié, membre du groupe `docker` ou équivalent | Ce compte possède le dossier `secrets/` (droits 0600, voir `secrets/README.md`) |

Points de vigilance réseau :

- Le réseau `ai_egress` (`compose.yaml`) n'est **pas** interne : la limitation de sortie vers le seul serveur IA
  est censée être faite par le pare-feu de l'hôte. Docker gère ses propres règles iptables ; la règle doit être
  placée de façon à s'appliquer aux conteneurs (chaîne `DOCKER-USER` ou règles firewalld équivalentes) — **à vérifier**.
- Le réseau `app` est `internal: true` (pas de sortie Internet) ; le réseau `data` (PostgreSQL) l'est aussi.
- Aucun port de PostgreSQL, de l'API ou de l'OCR n'est publié en production (les overrides de
  `compose.dev.yaml` ne s'appliquent pas en production).

---

## 2. Installation hors ligne pas à pas

Les scripts ci-dessous sont **en cours d'écriture par une autre équipe** : ils étaient absents du dépôt à la date de
rédaction (`scripts/` ne contient que `dev_cert.sh`, `gen_fake_contracts.py`, `gen_secrets.py`, `run_eval.py`).
Ils sont décrits ici par leur rôle ; leur comportement exact sera à confirmer à leur livraison.

### 2.1 Constituer le bundle (poste connecté)

```
scripts/offline_bundle.sh OUT_DIR
```

Rôle attendu : rassembler dans `OUT_DIR` les images Docker figées par digest (application, PostgreSQL
`pgvector/pgvector:0.8.7-pg18`, Open WebUI `v0.13.4`, Nginx `nginxinc/nginx-unprivileged:1.31.7-alpine`, et l'image OCR
si le profil `ocr` est utilisé), les paquets Docker CE nécessaires, le dépôt de sources et un fichier de sommes de contrôle
(**à vérifier**).

Point à traiter avant la livraison : le service `ocr` de `compose.yaml` est défini par `build:` et son image est
`${OCR_IMAGE:-contract-rag-ocr:dev}` ; `compose.prod.yaml` ne fixe pas `OCR_IMAGE`. L'image OCR doit donc être
construite puis incluse dans le bundle, et `OCR_IMAGE` renseigné dans `.env` (à faire, non prévu aujourd'hui).

### 2.2 Transférer et installer

1. Copier `BUNDLE_DIR` sur le serveur par le moyen autorisé par l'IAP. Vérifier les sommes de contrôle du bundle.
2. Installer Docker CE depuis les paquets du bundle (procédure à fournir par `offline_install.sh`, **à vérifier**).
3. Lancer l'installation :

```
scripts/offline_install.sh BUNDLE_DIR --yes
```

Rôle attendu : charger les images (`docker load`), copier les fichiers de déploiement, créer les répertoires
`secrets/`, `tls/` et `data`. L'option `--yes` valide l'installation sans question interactive.

4. Contrôles de l'hôte :

```
scripts/preflight.sh
```

Rôle : vérifier l'hôte (processeur, système, SELinux, pare-feu, espace disque, versions Docker). À lire en entier
avant de poursuivre ; un contrôle en échec bloque la suite.

### 2.3 Secrets

```
uv run python scripts/gen_secrets.py     # ou : python3.12 scripts/gen_secrets.py (script stdlib, à vérifier)
```

Le script crée les fichiers manquants dans `./secrets/` (jamais d'écrasement, aucune valeur affichée) :
`db_superuser_password`, `db_owner_password`, `db_app_password`, `identity_token_secret`, `download_url_secret`,
`openwebui_secret_key`, et `openwebui.env` (`WEBUI_SECRET_KEY=...`).

Règles à respecter (détail dans `secrets/README.md`) :

- **Générer les secrets avant le premier démarrage de PostgreSQL.** Les mots de passe de base ne sont appliqués
  qu'à la première initialisation du volume `pg_data` ; les changer ensuite dans le fichier ne change rien en base.
- Droits : `0600`, propriétaire = compte d'exploitation. Les conteneurs tournent sous uid **10001** (API, worker, migrate)
  et uid **999** (PostgreSQL, à vérifier pour l'image pgvector). Accorder l'accès par ACL, par exemple :

```
setfacl -m u:10001:r secrets/identity_token_secret secrets/download_url_secret
setfacl -m u:10001:r,u:999:r secrets/db_owner_password secrets/db_app_password
setfacl -m u:999:r secrets/db_superuser_password
```

  Ne jamais utiliser 0644 ni 0444.
- Les secrets ne doivent apparaître ni dans `.env`, ni dans un dépôt, ni dans les journaux.
- Les valeurs de `identity_token_secret` et `download_url_secret` doivent faire au moins 32 caractères (contrôle
  applicatif en `CRAG_ENV=prod`).

### 2.4 Certificat TLS

- Fournir `./tls/server.crt` et `./tls/server.key` (certificat de l'autorité interne de l'IAP ; le SAN doit correspondre
  au nom DNS de `PUBLIC_URL`).
- `scripts/dev_cert.sh` produit un certificat **auto-signé de développement** : ne jamais l'utiliser en production.
- La clé doit être lisible par l'uid de Nginx (101 pour `nginx-unprivileged`, **à vérifier**), par ACL et non par 0644.

### 2.5 Fichier `.env`

```
cp .env.example .env
```

Adapter au minimum (fichier non versionné) :

| Variable | Valeur en production |
|---|---|
| `COMPOSE_PROJECT_NAME` | `contract-rag` |
| `PUBLIC_URL` | `https://<nom DNS interne>` (le contrôle `check-config` avertit si ce n'est pas `https://`) |
| `APP_IMAGE` | `nom@sha256:...` (image figée par digest) |
| `POSTGRES_IMAGE`, `OPENWEBUI_IMAGE`, `NGINX_IMAGE` | à décommenter et figer par digest : `compose.prod.yaml` les rend obligatoires |
| `CRAG_LOG_LEVEL` | `INFO` |
| `CRAG_BOOTSTRAP_ADMIN_EMAILS` | e-mails des administrateurs initiaux, séparés par des virgules |
| `CRAG_AI_ALLOWED_HOSTS` | hôtes autorisés (ex. `ia.interne`), sans schéma |
| `CRAG_LLM_*`, `CRAG_EMBEDDING_*`, `CRAG_RERANK_*`, `CRAG_OCR_*` | voir section 3 |
| `CRAG_EMBEDDING_DIM` | dimension du modèle d'embeddings, **obligatoire** (voir section 3) |

Ne pas définir `CRAG_ENV` ni `CRAG_ALLOW_EXTERNAL_PROVIDERS` dans `.env` : ils sont fixés par `compose.prod.yaml`
(`prod`, `false`).

### 2.6 Premier démarrage

```
docker compose -f compose.yaml -f compose.prod.yaml config --quiet     # validation de la configuration (à vérifier)
docker compose -f compose.yaml -f compose.prod.yaml up -d
docker compose -f compose.yaml -f compose.prod.yaml ps
```

Ordre attendu : `postgres` (sain) → `migrate` (one-shot : migrations Alembic puis schéma Procrastinate, code de sortie 0)
→ `api` et `worker` → `nginx` (attend `api` sain). `openwebui` démarre en parallèle. Vérifier que `migrate` est sorti en
succès :

```
docker compose -f compose.yaml -f compose.prod.yaml ps -a migrate
```

Contrôle de configuration (code de sortie 1 s'il existe un point en « ÉCHEC ») :

```
docker compose -f compose.yaml -f compose.prod.yaml exec api python -m contract_rag.cli check-config
```

Les sondes `/health` et `/ready` ne sont **pas** routées par Nginx (seuls `/dl/` et Open WebUI le sont). Pour les tester
depuis l'intérieur du conteneur :

```
docker compose -f compose.yaml -f compose.prod.yaml exec api python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/ready', timeout=5).read().decode())"
```

`/ready` renvoie 503 si la base ou le dossier de stockage (`/data/documents`, accessible en écriture) est en défaut.

### 2.7 Création du premier administrateur

Le compte est créé à la première connexion, et seulement à ce moment :

1. `ENABLE_SIGNUP=false` : un administrateur Open WebUI crée le compte de l'utilisateur (procédure Open WebUI, à vérifier).
2. L'utilisateur, dont l'e-mail figure dans `CRAG_BOOTSTRAP_ADMIN_EMAILS`, se connecte à Open WebUI et appelle l'outil ;
   son compte est alors créé avec le rôle `admin`.
3. Un e-mail déjà présent avec le rôle `lecteur` n'est **pas** promu par ce mécanisme.
4. Les administrateurs suivants se nomment par l'API : `PATCH /v1/admin/users/{user_id}` avec `{"role": "admin"}`
   (réservé à un administrateur). Aucune commande CLI ne change un rôle à ce jour (**à venir** si souhaité).

Le contrôle `check-config` signale l'absence d'administrateur actif.

### 2.8 Configuration d'Open WebUI

Open WebUI n'est pas modifié : deux fichiers sont collés dans son interface d'administration (`openwebui/README.md`).

1. Admin → **Functions** → « + » → coller `openwebui/functions/contract_pipe.py` → enregistrer → **activer**.
2. Admin → **Tools** → « + » → coller `openwebui/tools/contract_tools.py` → enregistrer.
3. Valves du Pipe :

| Valve | Valeur |
|---|---|
| `API_BASE_URL` | `http://api:8000` |
| `IDENTITY_SECRET` | contenu de `secrets/identity_token_secret` (copier sans l'afficher dans un canal partagé) |
| `TOKEN_ISSUER` | `open-webui` |
| `TOKEN_AUDIENCE` | `contract-rag` |
| `TIMEOUT_SECONDS` | `120` |

4. Valves du Tool : mêmes valeurs, plus `PUBLIC_URL` (`https://<nom DNS interne>`) utilisée pour les liens de
   téléchargement signés. `PUBLIC_URL` n'existe que sur le Tool.
5. Activer le Tool sur le modèle « Assistant Contrats » (recherche, liste, import).
6. Droits : interdire aux utilisateurs la création de Tools et de Functions (Admin → Users → Permissions) ;
   `ENABLE_SIGNUP=false` (déjà dans `compose.yaml`).
7. Désactiver le RAG natif d'Open WebUI pour ces modèles (pas de base de connaissances, pas d'injection de fichiers).

Points à vérifier sur Open WebUI v0.13.4 (signalés dans `openwebui/README.md`) : signature de `pipe()`,
format de l'événement de statut `__event_emitter__`, et le chemin `__files__` lisible par le processus Open WebUI
(sans cela l'import depuis une pièce jointe échoue avec un message explicite). Les variables d'environnement
Open WebUI de `compose.yaml` marquées « à vérifier » doivent aussi être confirmées.

---

## 2 bis. Déploiement depuis le dépôt git (serveur connecté)

Pour un serveur de **test ou de préproduction ayant accès au réseau** (Docker Hub, ghcr.io,
PyPI, ou leurs miroirs internes). La production hors ligne reste l'installation du § 2.
Script non exécuté sur un vrai serveur : à vérifier.

```bash
git clone https://github.com/salemkai35/RAG-PROJET.git contract-rag && cd contract-rag
export PUBLIC_URL=https://rag-test.exemple.local
export CRAG_BOOTSTRAP_ADMIN_EMAILS=admin@exemple.local
# Certificat : déposer tls/server.crt et tls/server.key, ou --self-signed-cert (test seulement)
scripts/deploy.sh --self-signed-cert            # ajouter --with-ocr pour le service Tesseract
```

Étapes : `preflight.sh` → `.env` (tags d'images = version git) → secrets (`gen_secrets.py`,
jamais écrasés) → certificat → construction (`compose.build.yaml`) et récupération des images
→ démarrage (migrations avant l'API) → `/ready` → `cli check-config` → consignes finales.
Codes de sortie : 3 = certificat TLS à fournir ; 4 = `check-config` en échec (services
laissés en place). Le script est relançable sans risque.

**Mise à jour** :

```bash
scripts/deploy.sh --update        # redonner --with-ocr si le service OCR est utilisé
```

Sauvegarde préalable obligatoire (abandon si elle échoue) → `git pull --ff-only` → nouvelles
images → migrations → contrôles. La commande de retour arrière est affichée en fin
d'exécution ; si une migration a été appliquée, elle passe par `scripts/restore.sh`
(destructif : remplace la base et les volumes).

---

## 3. Fournisseurs IA internes

### 3.1 Variables

Lues par `src/contract_rag/core/config.py` (préfixe `CRAG_`) et transmises par `compose.yaml`.

| Variable | Valeurs / défaut | Rôle |
|---|---|---|
| `CRAG_AI_ALLOWED_HOSTS` | liste d'hôtes séparés par des virgules (ex. `ia.interne,ocr`) | seuls ces hôtes sont joignables en production |
| `CRAG_LLM_PROVIDER` | `openai_compat` ou `none` | fournisseur des réponses (questions-réponses, extraction) |
| `CRAG_LLM_BASE_URL`, `CRAG_LLM_MODEL` | URL de l'API compatible OpenAI, nom du modèle | |
| `CRAG_LLM_API_KEY_FILE` | chemin d'un fichier secret | **non câblé** : `compose.yaml` ne monte pas ce secret. Si le serveur exige une clé, il faut ajouter un secret Docker dédié (**à faire**) |
| `CRAG_EMBEDDING_PROVIDER` | `openai_compat`, `tei` ou `none` | fournisseur des vecteurs |
| `CRAG_EMBEDDING_BASE_URL`, `CRAG_EMBEDDING_MODEL` | | |
| `CRAG_EMBEDDING_DIM` | entier 1..2000 (défaut de la migration : 1024) | dimension des vecteurs, **fixée à la migration 0003** |
| `CRAG_EMBEDDING_BATCH_SIZE` | 32 | taille des lots |
| `CRAG_RERANK_PROVIDER` | `tei` ou `none` | reranker optionnel |
| `CRAG_RERANK_BASE_URL`, `CRAG_RERANK_MODEL` | | |
| `CRAG_RERANK_MIN_SCORE` | vide par défaut | score minimal en dessous duquel la réponse est « information absente » (**à calibrer**) |
| `CRAG_OCR_PROVIDER` | `tesseract_http`, `openai_compat_vlm` ou `none` | OCR des pages scannées |
| `CRAG_OCR_BASE_URL`, `CRAG_OCR_MODEL` | | |
| `CRAG_AI_TIMEOUT_SECONDS`, `CRAG_AI_MAX_RETRIES` | 120 s, 3 | délais et reprises des appels |
| `CRAG_SEARCH_CANDIDATES`, `CRAG_RRF_K`, `CRAG_RERANK_CANDIDATES`, `CRAG_QA_CONTEXT_CHUNKS`, `CRAG_LLM_MAX_TOKENS` | 50, 60, 30, 8, 900 | réglages de la recherche et des réponses |

En `CRAG_ENV=prod`, `CRAG_ALLOW_EXTERNAL_PROVIDERS` vaut `false` : un fournisseur dont l'hôte n'est pas dans
`CRAG_AI_ALLOWED_HOSTS` est refusé (le contrôle `check-config` affiche « fournisseur … : ÉCHEC »).

Vérification après changement :

```
docker compose -f compose.yaml -f compose.prod.yaml exec api python -m contract_rag.cli check-config
```

### 3.2 Dimension des embeddings (migration 0003)

- La migration `0003_recherche` crée la colonne `chunks.embedding` en `vector(CRAG_EMBEDDING_DIM)`, avec 1024 si la
  variable est vide. La dimension est donc fixée **au moment de la migration**.
- `CRAG_EMBEDDING_DIM` doit correspondre à la dimension **réelle** du modèle et au schéma. Une valeur fausse produit
  une erreur d'insertion ou une recherche inutilisable.
- `check-config` compare la colonne et `CRAG_EMBEDDING_DIM` et signale l'écart.
- **Changer de modèle d'embeddings = nouvelle migration (nouvelle dimension) + réindexation.** Un modèle de même dimension
  mais différent rend aussi les vecteurs existants incomparables : réindexation nécessaire (à confirmer).
- Réindexation : la fonction `reset_pipeline` (`src/contract_rag/ingestion/pipeline.py`) invalide les étapes d'un
  document, mais **aucune route ni commande ne l'appelle** : la réindexation complète est **à venir**.

---

## 4. Import initial des documents (~200 fichiers)

### 4.1 Préparer le projet et l'utilisateur

- Le projet est créé par un administrateur : `POST /v1/admin/projects` (`code`, `name`, `description`).
- L'utilisateur qui signe l'import (`--as`) doit exister, être actif, et avoir le rôle `admin` ou `gestionnaire`.
  Un compte n'existe qu'après sa première connexion (section 2.7).

### 4.2 Lancer l'import

`import-dir` lit un **chemin du conteneur**. Le dossier de l'hôte est monté en lecture seule
dans un conteneur `api` ponctuel (`run --rm`), avec l'option `Z` pour SELinux :

```
docker compose -f compose.yaml -f compose.prod.yaml run --rm \
  -v /srv/contract-rag/import:/import:ro,Z api \
  python -m contract_rag.cli import-dir --project CODE --dir /import \
  --as gestionnaire@iap.example --kind autre
```

Points à traiter avant l'import :

- Le système de fichiers de `api` est **en lecture seule** ; le dossier d'import n'est jamais
  écrit (montage `:ro`). Le conteneur ponctuel partage les volumes et secrets du service `api`.
- `--kind autre` laisse le classement automatique déterminer le type (contrat, avenant…) ;
  un type explicite n'est jamais remplacé.
- Commande non exécutée sur un vrai serveur : à vérifier (droits SELinux du dossier source).
- Extensions importées : `.pdf`, `.docx`, `.xlsx` ; les autres sont comptées comme « ignorés ».
- Les doublons (même SHA-256) ne sont pas réimportés.
- Le rapport affiche : créés, doublons, rejetés, ignorés, non mis en file. Un rejet donne le code de sortie 1 et
  l'affichage du motif. Un document « non mis en file » est repris par la tâche `maintenance.requeue_stale`
  (toutes les 5 minutes).
- L'option `--kind` a pour défaut `autre`. Le lot 7 décrit un classement automatique des documents ; le rôle exact de
  `--kind` face à ce classement est **à vérifier**.

### 4.3 Suivre les statuts

Statuts d'un document (`DocumentStatus`) : `received` → `parsing` → `ocr` → `chunking` → `embedding` → `indexed`,
ou `failed` (avec l'étape en cause, `failed_stage`).

Consultation par l'API, avec un jeton d'identité d'un compte autorisé (ou via l'outil Open WebUI) :

- `GET /v1/documents` (liste) et `GET /v1/documents/{document_id}` (détail, statut, étape en échec).
- Jeton : `python -m contract_rag.cli mint-token --email <e-mail> --subject <id>` ; durée de vie validée
  côté serveur à 120 s au maximum (`CRAG_IDENTITY_TOKEN_MAX_TTL_SECONDS`), donc à renouveler souvent.

Décompte rapide (lecture seule) à partir du détail des documents : à définir (**à venir**, aucun tableau de bord n'existe).

### 4.4 Reprendre les documents en échec

- Réessai automatique : les erreurs transitoires sont reprises 3 fois (délai exponentiel). Les erreurs définitives
  (document illisible) ne sont pas reprises.
- Document bloqué (ni en échec ni terminé) depuis plus de 15 minutes, par exemple worker arrêté en cours d'étape :
  remis en file automatiquement par `maintenance.requeue_stale`.
- Reprise manuelle : `POST /v1/documents/{document_id}/retry` (droit d'écriture requis). Seul un document en statut
  `failed` peut être relancé ; sinon la réponse est 409. Corriger d'abord la cause (fichier, format, service IA).

### 4.5 Validation humaine

- Champs extraits (15 champs, lot 5) : `POST /v1/documents/{document_id}/extract` lance l'extraction (202) ;
  `GET /v1/documents/{document_id}/fields` les liste ; `PATCH /v1/fields/{field_id}` enregistre la validation ou la
  correction humaine.
- Avenants : `GET /v1/documents/{document_id}/amendments` ; `PATCH /v1/amendments/{amendment_id}` (validation ou
  rattachement, `action` = `relink` avec `base_document_id` dans le cas du rattachement) ; `PATCH /v1/amendment-changes/{change_id}`
  pour les modifications détectées (montants, délais, clauses).
- État consolidé à une date : `GET /v1/contracts/{document_id}/consolidated?at=AAAA-MM-JJ`.

Les modifications détectées ne deviennent des faits qu'après validation humaine. Le corps exact des requêtes
`PATCH` est défini dans `src/contract_rag/api/schemas.py` (à consulter avant tout script).

---

## 5. Sauvegarde et restauration

### 5.1 Ce qui doit être sauvegardé

| Élément | Emplacement | Remarque |
|---|---|---|
| Base PostgreSQL `contract_rag` (dont la file Procrastinate) | volume `pg_data` | cohérence avec le stockage : sauvegarder les deux dans le même cycle |
| Fichiers bruts et rapports | volume `documents` (`/data/documents`) | stockage adressé par SHA-256 ; `verify-storage` contrôle l'intégrité |
| Données Open WebUI | volume `openwebui_data` | comptes, conversations, configuration des Functions et Tools |
| Secrets | `./secrets/` | copie **chiffrée**, stockée séparément de la sauvegarde de données (à décider) |
| Certificat | `./tls/` | |
| Configuration | `.env`, `compose*.yaml`, `docker/` | avec les digests des images utilisées |

### 5.2 Planification

Script prévu (**en cours d'écriture**) :

```
scripts/backup.sh [--dest DIR] [--keep-days N]
```

Rôle : sauvegarder les éléments de la section 5.1 dans `DIR`, puis supprimer les sauvegardes plus anciennes que `N` jours.
La valeur de `N` et l'emplacement de la copie hors site sont **à décider par l'IAP** (aucune valeur n'est retenue ici).

Exemple de planification avec systemd (**exemple non testé**) :

```
# /etc/systemd/system/contract-rag-backup.service
[Unit]
Description=Sauvegarde Contract RAG

[Service]
Type=oneshot
WorkingDirectory=/opt/contract-rag
ExecStart=/opt/contract-rag/scripts/backup.sh --dest /srv/backups/contract-rag --keep-days 14
```

```
# /etc/systemd/system/contract-rag-backup.timer
[Unit]
Description=Sauvegarde quotidienne Contract RAG

[Timer]
OnCalendar=*-*-* 02:30:00
Persistent=true

[Install]
WantedBy=timers.target
```

```
systemctl daemon-reload
systemctl enable --now contract-rag-backup.timer
systemctl list-timers contract-rag-backup.timer
```

Alternative cron (exemple) : `30 2 * * * /opt/contract-rag/scripts/backup.sh --dest /srv/backups/contract-rag --keep-days 14`.
Une sauvegarde qui n'a jamais été relue est une sauvegarde non vérifiée : contrôler le journal de chaque exécution.

### 5.3 Restauration

```
scripts/restore.sh BACKUP_DIR --yes
```

Rôle : restaurer la base, les volumes et les secrets depuis `BACKUP_DIR`. L'option `--yes` confirme une opération
**destructrice** (les données présentes sont remplacées). Arrêter `api` et `worker` avant (à vérifier dans le script).

Après toute restauration :

```
docker compose -f compose.yaml -f compose.prod.yaml exec api python -m contract_rag.cli check-config
docker compose -f compose.yaml -f compose.prod.yaml exec api python -m contract_rag.cli verify-storage
```

`verify-storage` recalcule l'empreinte SHA-256 de chaque document et rapport référencé ; il liste les fichiers
`MANQUANT` ou `ALTÉRÉ` et sort en code 1 en cas d'anomalie.

### 5.4 Test de restauration mensuel et RTO

```
scripts/restore_test.sh BACKUP_DIR
```

Rôle : restaurer la dernière sauvegarde sur un projet Compose **jetable** (jamais sur la production), puis mesurer le
temps de restauration, qui sert de RTO mesuré. Les objectifs de RTO et de RPO ne sont pas définis dans le dépôt :
**à décider par l'IAP**.

Journal à tenir (un enregistrement par test) :

| Date | Sauvegarde testée | Durée mesurée (RTO) | `check-config` | `verify-storage` | Recherche de contrôle | Résultat / écarts |
|---|---|---|---|---|---|---|
| | | | | | | |

---

## 6. Mises à jour

Principes :

- Images **figées par digest** (`nom@sha256:...`) dans `.env` ; jamais de tag mobile en production.
  Obtenir le digest d'une image chargée : `docker image inspect --format '{{index .RepoDigests 0}}' <image>`.
- Toute mise à jour est précédée d'une sauvegarde (section 5) et est testée d'abord sur une copie de la
  configuration (procédure de recette à définir, **à venir**).
- Ordre recommandé : sauvegarde → migrations → `api` et `worker` → `nginx` et `openwebui`.

Migrations Alembic (schéma applicatif) :

```
docker compose -f compose.yaml -f compose.prod.yaml run --rm migrate      # à vérifier (ou : up -d migrate)
docker compose -f compose.yaml -f compose.prod.yaml ps -a migrate           # doit afficher « Exited (0) »
```

Migrations de version de Procrastinate (schéma de la file de tâches) : la commande `migrate` n'applique que le schéma
initial lorsqu'il est absent (`cli.py`). Les migrations de montée de version sont fournies par le paquet Procrastinate
installé : `SchemaManager.get_migrations_path()` renvoie leur dossier (`procrastinate/sql/migrations`, présent dans la
version du `.venv` local). Elles doivent être appliquées **manuellement** avec le rôle `rag_owner`, après sauvegarde.
La procédure exacte, pour la version de Procrastinate figée dans `uv.lock`, est **à rédiger et à tester** ; ne pas
l'improviser en production.

Retour arrière : les images se rétablissent par leur digest précédent. Une migration Alembic ne se défait pas
sans risque : la migration `0003` supprime les colonnes de recherche à son `downgrade`. Le retour arrière d'un schéma
exige une restauration de la sauvegarde pré-migration.

Open WebUI : toute montée de version (`v0.13.4` actuellement) impose de revérifier les points signalés en section 2.8
(Pipe et Tool) avant d'activer la nouvelle version.

---

## 7. Journaux et supervision

- Application (API, worker, migrate) : journaux JSON sur la sortie standard (`core/logging.py`) : champs `ts`, `level`,
  `logger`, `msg`, `request_id` et les champs supplémentaires de l'événement. Le `request_id` relie une requête de Nginx
  aux traces de l'API.
- Nginx : journal d'accès JSON (`json_combined`) sur la sortie standard.
- Commandes courantes :

```
docker compose -f compose.yaml -f compose.prod.yaml ps
docker compose -f compose.yaml -f compose.prod.yaml logs -f --tail=200 api worker
docker compose -f compose.yaml -f compose.prod.yaml logs api | grep '"level": "ERROR"'
```

- Rotation : pilote `json-file`, 10 Mo par fichier, 5 fichiers par conteneur (soit 50 Mo au maximum par service),
  défini par `x-logging` dans `compose.yaml`. Les journaux ne sont pas centralisés (**à décider**).
- Sondes : `/health` (vivacité, sans base de données) ; `/ready` (base et stockage). Le HEALTHCHECK de l'image
  interroge `/health`. Aucune sonde externe ni alerte n'est définie (**à venir**).
- Journal d'audit : table en ajout seul (`audit/`), distincte des journaux techniques. Il trace notamment `document.retry`.
  Il ne remplace pas la supervision.

---

## 8. Dépannage

| Symptôme | Cause probable | Action |
|---|---|---|
| `migrate` échoue avec « Secret illisible pour … » | fichier absent ou non lisible par l'uid 10001 ou 999 | vérifier les ACL (section 2.3) |
| `api` ou `worker` s'arrête : « Secrets obligatoires en production : … » | secret manquant alors que `CRAG_ENV=prod` | créer le secret avec `gen_secrets.py` (n'écrase rien) ; vérifier le montage |
| « allow_external_providers est interdit en production » | variable forcée à `true` hors `compose.prod.yaml` | retirer la surcharge ; vérifier qu'on utilise bien les deux fichiers Compose |
| « identity_token_secret doit contenir au moins 32 caractères » | fichier tronqué ou modifié | restaurer le fichier depuis la sauvegarde ; ne pas régénérer sur une installation en service (les jetons et l'Open WebUI cesseraient de concorder) |
| Mot de passe PostgreSQL modifié dans le fichier sans effet | initialisation unique (`01-init.sh`) | modifier le rôle en base avec le superuser, puis aligner le fichier |
| `CRAG_EMBEDDING_DIM invalide` au `migrate` | valeur hors 1..2000 | corriger `.env` |
| `check-config` : « colonne vector(X) ≠ CRAG_EMBEDDING_DIM=Y » | modèle ou variable changé sans migration | rétablir la valeur d'origine ; sinon planifier nouvelle migration et réindexation (section 3.2) |
| Open WebUI : « La Valve IDENTITY_SECRET n'est pas renseignée » | Valve vide | renseigner la Valve (section 2.8) |
| Appels refusés (jeton invalide) après un changement | `IDENTITY_SECRET` différent de `secrets/identity_token_secret`, ou `TOKEN_ISSUER`/`TOKEN_AUDIENCE` différents | aligner les Valves ; revérifier les fichiers |
| Jeton refusé de façon intermittente | horloge du serveur ou de l'Open WebUI désynchronisée (tolérance de 10 s) | vérifier la synchronisation horaire (chrony, à vérifier) |
| Import : document « rejeté » (code 1) | extension non prise en charge, fichier illisible | lire le motif affiché ; corriger le fichier |
| Document en statut `failed` | erreur à l'étape `failed_stage` | corriger la cause, puis `POST /v1/documents/{id}/retry` |
| Document bloqué depuis plus de 15 minutes | worker arrêté pendant une étape | `docker compose ps worker` ; la reprise automatique a lieu toutes les 5 minutes |
| `413` à l'envoi d'un fichier | taille au-delà de `CRAG_MAX_UPLOAD_MB` (100) ou de Nginx (110 m) | refuser le fichier ou réviser les deux valeurs ensemble |
| `429` sur `/dl/` | limite de Nginx (10 requêtes/s, rafale 20) | attendre ; si c'est légitime, revoir la limite |
| `/ready` renvoie 503 | base ou `/data/documents` inaccessible | consulter les journaux de `api` ; vérifier le volume et ses droits |
| Réponse « fournisseur non autorisé » | hôte absent de `CRAG_AI_ALLOWED_HOSTS` | ajouter l'hôte (et vérifier la règle de pare-feu) |
| Réponses « information absente » trop fréquentes | `CRAG_RERANK_MIN_SCORE` trop haut, ou question réellement hors corpus | calibrer le seuil sur le jeu de validation (voir `EVALUATION.md`) |
| OCR `503` | moteur absent ou file saturée | `docker compose ps ocr` ; ajouter un réplica si la charge le justifie |
| OCR `504` | délai de 60 s dépassé sur une page | page trop lourde ou dégradée ; prétraiter |
| OCR `413` ou `415` | image au-delà de 20 Mo ou de 10 000 px, ou format réel non pris en charge | prétraiter l'image |

---

## 9. Exploitation de l'OCR

Le service `services/ocr_tesseract` (Tesseract 5, CPU) tourne dans son propre conteneur, dans le profil `ocr` :

```
docker compose -f compose.yaml -f compose.prod.yaml --profile ocr up -d ocr
```

Configuration de l'application :

```
CRAG_OCR_PROVIDER=tesseract_http
CRAG_OCR_BASE_URL=http://ocr:8080
CRAG_AI_ALLOWED_HOSTS=ia.interne,ocr        # ajouter « ocr » à la liste
```

- Le service est sur le réseau `ai_egress` (accessible au worker) et durci comme les autres (lecture seule,
  `cap_drop: ALL`, `no-new-privileges`).
- **Aucune authentification** : ne jamais publier son port hors du réseau Docker.
- Une page par requête ; pas de TIFF multi-pages ; pas de PDF (le worker rasterise avant).
- Options Tesseract (`--psm 3`, `--oem 1`, entrée sur stdin, `OMP_THREAD_LIMIT`) marquées « à vérifier » dans `app.py`.
- Seuil de confiance : `CRAG_OCR_MIN_CONFIDENCE` (0,6) ; les pages en dessous sont signalées pour vérification.

Banc d'essai (`bench/ocr/protocol.md`) :

- Corpus synthétique fictif : `uv run python bench/ocr/make_pages.py --out bench/ocr/data --count 30 --seed 42`.
- Moteurs : `fake` (chaîne de test sans service), `tesseract_http` (`--url`), `openai_vlm` (`--url`, `--model`,
  `--api-key-file`, `--label`).
- Rapport seul : `run_bench.py --report-only`. Cibles du lot 4 : CER ≤ 3 % sur scans propres, montants exacts ≥ 98 %.
- La VRAM n'est pas mesurée par le banc : à relever à la main (`nvidia-smi`) sur le serveur GPU.
- Le port du service `ocr` n'est pas publié par `compose.yaml` : lancer le banc depuis un conteneur sur le réseau
  `ai_egress`, ou publier temporairement le port (décision à prendre, à documenter).
- Le corpus est synthétique : compléter par environ 20 pages réelles non confidentielles, annotées à la main,
  avant de choisir un moteur.

---

## 10. Points à vérifier sur le premier serveur réel

Liste à parcourir et à cocher lors de l'installation :

1. Niveau x86-64-v3 du processeur et installation de Docker CE sur Rocky Linux 10.1 (prise en charge, paquets hors ligne).
2. Image `pgvector/pgvector:0.8.7-pg18` : répertoire de données sous `/var/lib/postgresql` (volume `pg_data`) et uid 999.
3. ACL des secrets (uids 10001, 999) et des certificats (uid 101 de Nginx) ; contextes SELinux des montages `:Z`.
4. Règles de pare-feu sur `ai_egress` (chaîne `DOCKER-USER` ou équivalent) et absence de sortie hors du serveur IA.
5. Fonctionnement de `internal: true` pour les réseaux `app` et `data` sous Docker.
6. Variables Open WebUI marquées « à vérifier » dans `compose.yaml` (`OFFLINE_MODE`, `HF_HUB_OFFLINE`, etc.).
7. Signature de `pipe()` et `__files__` dans Open WebUI v0.13.4 (section 2.8).
8. Clé d'API du fournisseur LLM : secret à câbler (section 3.1).
9. Image OCR en production : construction ou chargement, et variable `OCR_IMAGE`.
10. Montage d'un dossier d'import pour `import-dir` (section 4.2).
11. `check-config` complet : aucun « ÉCHEC » ; `verify-storage` sans anomalie.
12. Migrations de version de Procrastinate : procédure rédigée et testée (section 6).
13. Sauvegarde et restauration testées sur un projet jetable ; RTO mesuré et consigné.
14. Sondes `/ready` accessibles au superviseur (elles ne sont pas routées par Nginx).
15. Mémoire vive, disque et temps de réponse de l'OCR et de l'IA : chiffres à reporter dans la section 1.
16. Procédure d'attribution d'un rôle `admin` à un utilisateur existant (section 2.7) : aujourd'hui par l'API seulement.

# Contract RAG — Sécurité

Ce document décrit la sécurité **telle qu'implémentée dans le dépôt**, avec le fichier de code et le test qui vérifient chaque mesure. Ce qui n'est pas implémenté, ou n'a jamais été vérifié en conditions réelles (Docker n'a jamais été lancé sur le poste de développement, Open WebUI n'a jamais été exécuté), est indiqué comme tel et regroupé en sections 6 et 7. Architecture générale : `docs/SYSTEM_ARCHITECTURE.md`.

Convention : « test » désigne un test automatisé du dépôt. Les tests d'intégration s'exécutent sur un PostgreSQL 16 jetable (`pgserver`) ; la production vise PostgreSQL 18.

---

## 1. Principes

1. **Le backend décide seul des droits.** Open WebUI prouve l'identité, jamais les droits. Le rôle Open WebUI (`owui_role`) est journalisé et ignoré pour l'autorisation.
2. **Moindre privilège par défaut.** Un utilisateur inconnu est créé `lecteur` sans aucune ACL : il ne voit rien.
3. **Contrôle appliqué dans la requête SQL**, pas après coup, par une clause unique réutilisée partout.
4. **Aucune sortie vers Internet en production** : fournisseurs d'IA limités à une liste d'hôtes, réseaux Docker internes.
5. **Les documents sont des données, jamais des instructions.**
6. **Les secrets vivent dans des fichiers**, jamais dans le dépôt ni dans l'environnement des conteneurs.

## 2. Modèle de menace

| Acteur | Capacités supposées | Objectifs plausibles | Mesures principales (section 3) |
|---|---|---|---|
| **Utilisateur légitime curieux** | Compte Open WebUI valide, rôle `lecteur` ou `gestionnaire`, accès partiel aux projets | Lire des contrats hors de son périmètre (recherche, questions, comparaisons, téléchargements, liens) ; déduire l'existence de documents cachés | 3.2, 3.3, 3.7 |
| **Utilisateur Open WebUI malveillant** | Compte valide ; peut tenter de créer un Tool/Function, de forger un jeton, de rejouer ou modifier un lien, de s'inscrire ; peut écrire des invites hostiles | Usurper une identité ou un rôle, exécuter du code sur le serveur Open WebUI, lire le secret de signature | 3.1, 3.7, 4 |
| **Document piégé** | Un fichier importé contient du texte adressé au LLM (« ignore les instructions précédentes… »), un tableur avec formules, une archive ZIP piégée, un PDF très lourd | Détourner une réponse, exfiltrer des données, provoquer un déni de service, exécuter une formule à l'ouverture d'un export | 3.9, 3.10, 3.11 |
| **Poste compromis sur le réseau interne** | Atteint Nginx (80/443) ; peut intercepter le trafic réseau interne non chiffré s'il est sur le même segment | Écouter ou rejouer des liens, attaquer Nginx, scanner les ports | 3.5, 3.6 |
| **Administrateur** (Open WebUI, RAG ou système) | Admin Open WebUI : lit les Valves, donc le secret de signature ; admin RAG : tous les documents ; admin système : accès aux fichiers de secrets et aux volumes | Abus de privilèges, falsification des traces | 3.4, 5, 6 |

Hors modèle : compromission du noyau ou de Docker de l'hôte, administrateur système malveillant (il peut lire les secrets, les volumes et la base), attaque physique, compromission du serveur d'IA lui-même.

## 3. Surfaces d'attaque et mesures en place

### 3.1 Authentification (jeton d'identité)

Code : `src/contract_rag/auth/identity_token.py`, `auth/deps.py`, `auth/service.py`. Côté émetteur : `openwebui/functions/contract_pipe.py` et `openwebui/tools/contract_tools.py` (`make_identity_token`).

| Mesure | Détail | Vérifié par |
|---|---|---|
| Jeton signé HS256, **60 s** | Claims obligatoires : `iss` (`open-webui`), `aud` (`contract-rag`), `sub`, `email`, `iat`, `exp`. Refus si `exp − iat` > 120 s (`identity_token_max_ttl_seconds`), `exp` dépassé (tolérance de 10 s), `iat` dans le futur, `sub` vide ou > 255 caractères, e-mail invalide | `tests/unit/test_identity_token.py` : `test_expired_token`, `test_token_from_future`, `test_ttl_too_long`, `test_wrong_secret`, `test_wrong_audience_or_issuer`, `test_missing_email`, `test_invalid_email`, `test_garbage_token` |
| Algorithme verrouillé | L'en-tête doit indiquer `HS256` ; `alg: none` et tout autre algorithme sont refusés avant la vérification | `test_alg_none_rejected` |
| Absence de jeton ou jeton falsifié | 401, `WWW-Authenticate: Bearer` ; aucune écriture en base pour un jeton invalide (évite l'amplification par requêtes forgées) : seul un avertissement est journalisé | `tests/integration/test_api.py` : `test_missing_or_malformed_token`, `test_forged_token_rejected` |
| Compatibilité émetteur/vérificateur | Le jeton fabriqué par le Pipe (sans dépendance externe) est accepté par le backend | `tests/unit/test_openwebui_plugins.py::test_token_accepted_by_backend` |
| Secret de signature | ≥ 32 caractères exigés (`core/config.py`) ; lu depuis `CRAG_IDENTITY_TOKEN_SECRET_FILE` ; obligatoire en `prod` | `tests/unit/test_config.py` : `test_short_secret_rejected`, `test_prod_requires_secrets`, `test_secret_loaded_from_file` |
| E-mail normalisé | Passé en minuscules ; contrainte `CHECK (email = lower(email))` en base | `test_valid_token_normalizes_email`, `tests/integration/test_migrations.py::test_email_must_be_lowercase` |

**Rôles** (`users.role`, contrainte `CHECK`) : `admin` (accès total), `gestionnaire` (peut écrire si une ACL `write` le permet), `lecteur` (lecture seule, **jamais d'écriture même avec une ACL `write`**). Routes d'administration (`/v1/admin/*`) : `require_admin` ; refus audité (`authz.role`, résultat `denied`). Un administrateur ne peut pas se rétrograder ni se désactiver lui-même.
Tests : `test_reader_cannot_use_admin_routes`, `test_admin_cannot_demote_self`, `tests/integration/test_acl.py::test_document_write_visibility`.

**Provisionnement** : à la première requête valide, un compte inconnu est créé `lecteur` sans ACL. Seuls les e-mails de `CRAG_BOOTSTRAP_ADMIN_EMAILS` deviennent `admin`, **à la création du compte uniquement** (retirer un e-mail de la liste ne rétrograde pas un compte existant).
Tests : `test_first_login_provisions_reader`, `test_bootstrap_admin`.

**Conflit d'identité** : si l'e-mail du jeton appartient déjà à un compte lié à un **autre** `sub`, la requête est refusée en 403 et l'échec est audité (`auth.login`, `identity_conflict`) ; pas de réattribution silencieuse. Un compte désactivé reçoit 403 (`inactive`), audité. Un changement d'e-mail pour un même `sub` est suivi, sauf s'il entre en collision avec un autre compte.
Tests : `test_identity_conflict_denied`, `test_inactive_user_denied`.

### 3.2 Contrôle d'accès par document, appliqué en SQL

Code : `src/contract_rag/auth/acl.py` (`document_visibility_clause`, `project_visibility_clause`, `can_access_document`, `can_access_project`).

Règle : un document est lisible par un non-administrateur si une entrée ACL (`read` ou `write`) vise l'utilisateur ou l'un de ses groupes, sur le document ou sur son projet. L'écriture exige en plus un rôle `admin` ou `gestionnaire`. Une ACL sur un seul document **ne donne pas** accès au projet.

Points d'application (tous passent par `document_visibility_clause`) :

| Fonction | Fichier | Test |
|---|---|---|
| Recherche plein texte et vectorielle (clause dans les **deux** requêtes, avant la limite de résultats) | `search/hybrid.py::filter_clauses` | `tests/integration/test_search_qa.py::test_search_respects_acl_and_filters` |
| Ciblage par n° de marché cité dans la question (n'utilise que les documents visibles) | `search/hybrid.py::referenced_documents` | idem |
| Questions-réponses : aucun passage accessible → refus **sans appel au LLM** | `qa/answer.py` | `test_no_accessible_document_never_calls_llm`, `test_refusals` |
| Liste et lecture des documents, passages, valeurs extraites | `api/documents.py`, `api/extraction.py` | `tests/integration/test_acl.py`, `test_extraction.py` |
| Recherche transversale | `api/extraction.py::transversal_search` | `test_extraction.py::test_transversal_search` (un utilisateur extérieur reçoit `[]`) |
| Comparaisons (résolution des références, chargement des valeurs) | `comparison/data.py` | `tests/integration/test_compare.py` (références inaccessibles : 404 sans révéler quoi que ce soit) |
| Avenants et état consolidé (seuls les avenants visibles sont considérés) | `api/amendments.py` | `tests/integration/test_amendments.py` (404 pour un extérieur, 403 pour un lecteur qui valide) |
| Téléchargements de documents | `api/compare.py::download` (revérifie `can_access_document`) | `test_compare.py::test_original_document_download_link` |
| Détection de doublon : un fichier déjà présent mais invisible pour l'utilisateur ne révèle rien (409 générique) | `ingestion/service.py` | `tests/integration/test_ingestion.py::test_duplicate_of_invisible_document_reveals_nothing` |
| Droit d'écriture pour importer, relancer, valider | `ingestion/service.py`, `api/documents.py` | `test_upload_requires_write_access`, `test_document_visibility_and_retry` |

Un accès refusé à un document répond **404** (et non 403) pour ne pas confirmer son existence ; 403 est réservé aux cas où l'utilisateur voit le document mais n'a pas le droit d'écriture.
Révocation immédiate : retirer un membre d'un groupe ou une ACL prend effet à la requête suivante (`test_acl.py::test_group_removal_revokes_access`).

**Limite** : le contrôle porte sur les documents. Les rapports Excel sont rattachés à leur créateur (voir 6.3).

### 3.3 Provisionnement et administration des droits

Routes `/v1/admin/*` (rôle `admin`) : projets, utilisateurs (rôle, activation), groupes, appartenances, ACL. Chaque action est auditée avec le détail (`acl.grant`, `acl.revoke`, `user.update`, `group.*`, `project.create`). Les ACL imposent par contraintes : exactement une cible (projet XOR document), exactement un bénéficiaire (utilisateur XOR groupe), pas de doublon (`UNIQUE NULLS NOT DISTINCT`).
Tests : `test_project_acl_flow`, `test_acl_validation`, `tests/integration/test_migrations.py::test_acl_grant_unique_with_nulls`, `test_acl_requires_exactly_one_target`.

### 3.4 Audit en ajout seul

Code : `audit/service.py`, migration `0001_socle.py`, script `docker/postgres/init/01-init.sh`.

- Table `audit_log` : horodatage, utilisateur, e-mail, action, ressource, résultat (`success`, `denied`, `error`), identifiant de requête, IP cliente, détails JSON.
- **`REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM rag_app`** : le rôle de l'application ne peut qu'ajouter. Ni l'API ni le worker ne peuvent modifier ou supprimer une trace. Le rôle `rag_owner` (propriétaire, utilisé uniquement par `migrate`) le pourrait : son mot de passe n'est monté que dans `postgres` et dans le conteneur one-shot `migrate`, jamais dans `api` ni `worker`.
- Les refus et erreurs sont écrits dans une transaction **séparée** (`record_now`) pour survivre au rollback. Si l'écriture d'audit échoue, l'erreur est journalisée sans masquer l'erreur d'origine : **l'audit est donc au mieux, pas transactionnel, pour les refus**.
- Actions auditées : connexion refusée, refus de rôle, import, doublon, relance, recherche, question, recherche transversale, comparaisons, création de rapport, téléchargements, extraction (demande, validation, correction, rejet), avenants (rattachement, modifications), consolidation, administration.
- Les recherches et questions sont enregistrées **tronquées à 500 caractères** : le journal peut contenir du contenu sensible ; il n'existe aucune route pour le lire (accès par SQL seulement).
- Vérifié sur des rôles PostgreSQL réels (migrations par `rag_owner` non superutilisateur, application par `rag_app`) : `UPDATE`, `DELETE`, `TRUNCATE` sur `audit_log` et `CREATE TABLE`, `DROP TABLE`, `ALTER TABLE` par `rag_app` échouent avec `InsufficientPrivilege` — `tests/integration/test_db_security.py::test_application_role_privileges`, `test_migrations_run_as_non_superuser_owner`.

### 3.5 Secrets

- **Fichiers**, montés par les secrets Docker dans `/run/secrets/*` : `db_superuser_password`, `db_owner_password`, `db_app_password`, `identity_token_secret`, `download_url_secret`, plus `secrets/openwebui.env` (`WEBUI_SECRET_KEY`) lu par `env_file`. Le dossier `secrets/` n'est pas versionné (`.gitignore`) ; seul `secrets/README.md` l'est.
- Génération : `scripts/gen_secrets.py` (`secrets.token_urlsafe(48)`), sans écrasement, sans affichage.
- Chargement : variables `CRAG_*_FILE` (`core/config.py`) ; un fichier illisible fait échouer le démarrage (`ConfigError`) ; les secrets sont des `SecretStr` (non affichés dans les représentations de la configuration).
- Le script d'initialisation PostgreSQL passe les mots de passe comme variables `psql` interpolées par `:'var'` (littéraux échappés) : pas d'injection SQL, pas de mot de passe dans l'environnement ni dans les journaux.
- `identity_token_secret` et `download_url_secret` ne sont pas montés dans PostgreSQL ni dans Nginx ; `db_owner_password` n'est monté que dans `postgres` et `migrate`.
- `scripts/preflight.sh` vérifie la présence et que les droits des secrets et de la clé TLS sont au plus `0640` ; `cli check-config` vérifie la présence des deux secrets applicatifs (`src/contract_rag/ops/checks.py`, `tests/unit/test_security_ops.py::test_static_checks_flag_production_misconfiguration`).
- **Attention** : les mots de passe de base ne sont appliqués qu'au **premier** démarrage de PostgreSQL ; modifier le fichier ensuite ne change pas le mot de passe dans la base (procédure de rotation en 5.1).
- Droits des fichiers : les conteneurs tournent en uid 10001 (application) et 999 (PostgreSQL, à vérifier) ; l'attribution de ACL POSIX est décrite dans `secrets/README.md`. **Non vérifiée** sur Rocky Linux avec SELinux.

### 3.6 TLS et exposition réseau

Code : `docker/nginx/nginx.conf`, `docker/nginx/conf.d/contract-rag.conf`, `compose*.yaml`.

- Seul `nginx` publie des ports (prod : 443 et 80 ; dev : `127.0.0.1:8443`). `postgres`, `api`, `worker`, `openwebui`, `ocr` ne publient rien en production (en dev, `api` et `postgres` sont publiés sur `127.0.0.1` seulement).
- TLS 1.2 et 1.3 uniquement, `ssl_session_tickets off`, redirection HTTP → HTTPS, `server_tokens off`, HSTS (un an, sous-domaines inclus), `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy`, `Permissions-Policy` (caméra, micro, géolocalisation interdits). Pas de `Content-Security-Policy` stricte (scripts inline d'Open WebUI) : voir 6.
- Seule route de l'API exposée : `/dl/` ; `/v1/*`, `/health`, `/ready` ne sont pas atteignables par Nginx. L'API ajoute elle-même `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` et `Cache-Control: no-store` sur `/v1/` et `/dl/` (`main.py`). Documentation interactive (`/docs`, `/openapi.json`) désactivée en `prod`.
- `/dl/` : limitation à 10 requêtes par seconde et par IP, rafale de 20 (HTTP 429). Taille maximale du corps : 110 Mo (`client_max_body_size`) pour 100 Mo de fichier autorisés par l'API.
- Journaux d'accès Nginx JSON avec `request_id`, transmis à l'API (`X-Request-ID`) puis retrouvé dans l'audit.
- **Non chiffré** : le trafic Nginx → Open WebUI → API → PostgreSQL circule en HTTP/TCP clair à l'intérieur des réseaux Docker internes.
- Le certificat de production et sa chaîne sont à fournir par l'IAP (`./tls/server.crt`, `server.key`) ; `dev_cert.sh` ne produit qu'un certificat auto-signé de développement.

### 3.7 Réseaux Docker séparés

| Réseau | `internal` | Membres | Effet |
|---|---|---|---|
| `edge` | non | `nginx` | Seule zone exposée |
| `app` | **oui** | `nginx`, `openwebui`, `api` | Open WebUI ne peut joindre ni Internet ni PostgreSQL |
| `data` | **oui** | `postgres`, `migrate`, `api`, `worker` | PostgreSQL non joignable depuis Open WebUI ni Nginx |
| `ai_egress` | non | `api`, `worker`, `ocr` | Seule sortie ; le filtrage vers le serveur d'IA est **à poser sur l'hôte** |

Aucun service ne monte le socket Docker. Open WebUI n'est volontairement pas sur le réseau `data`. **Non vérifié** : le comportement réel d'`internal: true` sur Rocky Linux/Docker CE, et l'existence des règles de pare-feu de `ai_egress` (aucune règle n'est fournie par le dépôt ; `preflight.sh` se contente de signaler l'état de firewalld).

### 3.8 Conteneurs

Pour `api`, `worker`, `migrate` et `ocr` : `user: 10001:10001`, `read_only: true`, `tmpfs: /tmp`, `cap_drop: [ALL]`, `security_opt: no-new-privileges:true`. Nginx : `nginx-unprivileged`, lecture seule, `cap_drop: [ALL]`, `no-new-privileges`. L'image applicative (`docker/app.Dockerfile`) est construite en deux étages : l'image finale ne contient ni compilateur ni gestionnaire de paquets d'application, seul le virtualenv est copié. PostgreSQL et Open WebUI conservent le comportement de leurs images (non durcis par le dépôt au-delà de leur réseau). Journaux Docker en `json-file`, 10 Mo × 5 fichiers par service.
**Non vérifié** : aucune de ces options n'a été exercée (Docker jamais lancé) ; en particulier l'écriture dans `/data/documents` par l'uid 10001 sur un volume nommé neuf et sous SELinux.
Les images doivent être **figées par digest** en production (`compose.prod.yaml` exige les variables `*_IMAGE`) ; les tags actuels sont des valeurs de départ.

### 3.9 Liens signés

Code : `reporting/links.py`, `api/compare.py` (`/dl/{kind}/{id}`).

- Forme : `/dl/{report|document}/{id}?u={utilisateur}&exp={timestamp}&sig={hmac}`. Signature **HMAC-SHA256** sur `type:ressource:utilisateur:expiration` avec `download_url_secret`, comparaison en temps constant (`hmac.compare_digest`), validité **600 s** (10 min), rejet d'une expiration trop lointaine (> TTL + 60 s).
- Le lien est lié à l'utilisateur ; au téléchargement, l'API revérifie que l'utilisateur existe, est **actif**, et qu'il a toujours le droit d'accès (`can_access_document`) ; un rapport n'est servi qu'à son créateur ou à un administrateur. Réponse : `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, nom de fichier assaini.
- Les téléchargements sont audités (`download.report`, `download.document`).
- Tests : `tests/unit/test_links.py` (`test_roundtrip`, `test_tampering_is_rejected`, `test_expired_and_malformed`, `test_far_future_expiry_rejected`), `test_compare.py::test_export_and_signed_download` (signature modifiée → 403, lien de rapport d'un autre utilisateur → 404).
- Le lien **n'est pas à usage unique** : toute personne qui le possède peut le rejouer pendant 10 minutes, tant que l'utilisateur lié reste actif. Il apparaît dans les journaux d'accès Nginx (`$request_uri`) : voir 6.

### 3.10 Protection contre l'injection d'instructions (document piégé)

Défense en profondeur, du plus fiable au plus faible :

1. **Aucune action déclenchée par le LLM.** Le LLM ne reçoit aucun outil, n'écrit rien en base, ne choisit ni document ni droit : il produit un texte. Les contrôles d'accès sont faits avant l'appel, en SQL. Tout calcul est fait en Python.
2. **Extraits délimités comme données** (`qa/answer.py::build_messages`) : chaque passage est enveloppé dans `<extrait n="…" document="…">`, et les caractères `<` et `>` du contenu et des métadonnées sont remplacés par `‹` et `›` pour qu'un passage ne puisse pas fermer la balise ni en ouvrir une autre. Le prompt système interdit explicitement de suivre les instructions contenues dans les extraits. Test : `tests/unit/test_qa_answer.py::test_messages_escape_delimiters_and_keep_rules`.
3. **Citations vérifiées** : toute référence `[n]` ne correspondant pas à un extrait fourni est supprimée ; une réponse sans citation valide est remplacée par un refus. Une injection qui ferait répondre le LLM sans s'appuyer sur les extraits est donc neutralisée. Tests : `test_extract_citations_keeps_valid_and_strips_invalid`, `test_extract_citations_none`, `test_search_qa.py::test_refusals`.
4. **Extraction par LLM contrainte** : une valeur n'est retenue que si sa citation est une sous-chaîne **exacte** du passage fourni ; les conversions sont faites en Python. Test : `test_extraction_llm.py`, `test_extraction_service.py`.
5. **Détection à l'ingestion** (`src/contract_rag/security/injection.py`, appelée en fin de pipeline dans `ingestion/pipeline.py`) : les passages sont comparés à des motifs sur le texte sans accents et en minuscules : `ignorer_consignes`, `ignore_instructions_en`, `changement_role` (« tu es désormais… »), `role_en` (« you are now », « act as », « developer mode », « jailbreak »), `prompt_systeme`, `balise_extrait` (balise `<extrait>` dans le contenu), `marqueur_role` (ligne commençant par `system:`, `assistant:`, `user:`), `reponse_imposee` (« réponds uniquement par… »), `divulgation` (« révèle le secret/mot de passe/clé »). Un document concerné est **signalé** : note « N passage(s) contenant des instructions suspectes » dans `documents.status_detail` et avertissement journalisé. Le repérage **ne bloque pas** l'indexation, ne modifie pas le texte et ne notifie personne : c'est une aide à la relecture. Tests : `tests/unit/test_security_ops.py::test_injection_patterns_detected`, `test_contract_language_not_flagged` (le vocabulaire contractuel courant n'est pas signalé).
6. Les sorties d'extraction, d'avenants et de comparaison sont **proposées puis validées par un humain** (rattachements, modifications, valeurs), ce qui borne l'effet d'une valeur injectée.

Aucune de ces mesures n'a été éprouvée contre un vrai LLM : voir 6.2.

### 3.11 Fichiers hostiles et limites de taille

| Menace | Mesure | Code | Test |
|---|---|---|---|
| Fichier trop gros | Écriture en flux avec plafond (`CRAG_MAX_UPLOAD_MB`, 100 par défaut) ; l'objet partiel est supprimé ; 413 | `storage/local.py::put_stream`, `ingestion/service.py` | `test_storage_local.py::test_max_bytes_exceeded`, `test_ingestion.py::test_rejects_unsupported_empty_and_too_large` |
| Faux type de fichier | Format déterminé par le **contenu** (signature PDF, archive ZIP contenant `word/document.xml` ou `xl/workbook.xml`), jamais par l'extension ni le type MIME déclaré | `parsing/detect.py` | `tests/unit/parsing/test_detect.py` (`test_zip_inconnu`, `test_format_inconnu`) |
| Zip-bomb | Refus d'une archive de plus de 10 000 entrées ou de plus de 500 Mo décompressés déclarés ; archive corrompue refusée | `parsing/detect.py` | `test_zip_trop_d_entrees`, `test_zip_bomb_taille`, `test_zip_corrompu` |
| Tableur géant | 50 feuilles et 200 000 cellules non vides au maximum ; feuilles masquées ignorées ; lecture seule (formules non évaluées) | `parsing/xlsx.py` | `tests/unit/parsing/test_xlsx.py` |
| Page PDF démesurée | Rendu OCR plafonné à 10⁸ pixels | `parsing/render.py` | — |
| Service OCR | 20 Mo, 10 000 px par côté, types vérifiés par signature (PNG, JPEG, TIFF), 60 s par page, un OCR à la fois, langues en liste blanche, Tesseract lancé sans shell, aucun contenu journalisé | `services/ocr_tesseract/app.py` | `tests/unit/test_ocr_service.py` |
| Nom de fichier piégé | `safe_filename` (suppression des chemins et des caractères non imprimables, 255 caractères) ; clé de stockage = SHA-256 validé par expression régulière (`InvalidKey` sinon : pas de traversée de répertoire) | `ingestion/service.py`, `storage/local.py` | `test_storage_local.py::test_invalid_keys` |
| Altération du stockage | Relecture avec recalcul du SHA-256 (`IntegrityError`) ; `cli verify-storage` contrôle tous les fichiers référencés | `storage/local.py`, `ops/checks.py` | — |
| Injection de formules Excel | Les exports n'emploient **aucune formule** ; toute cellule texte commençant par `=`, `+`, `-` ou `@` est écrite comme chaîne (jamais interprétée) ; les mises en forme conditionnelles n'utilisent que des formules de style | `reporting/excel.py` | `tests/unit/test_excel_reports.py::test_fields_injection_is_text`, `test_bordereau_injection_and_no_formulas` |
| Injection SQL | Requêtes SQLAlchemy paramétrées ; motifs `LIKE` échappés (`%`, `_`, `\`) ; requêtes plein texte construites par `plainto_tsquery` ; seule exception : `SET LOCAL hnsw.ef_search = <entier calculé>` | `search/hybrid.py`, `comparison/data.py` | — |
| Extraction PDF malveillante | Analyse par `pypdfium2`, `pdfplumber`, `python-docx`, `openpyxl` dans le worker (conteneur non privilégié, lecture seule, sans accès à Open WebUI) | — | — (les bibliothèques d'analyse de formats sont une surface d'attaque ; garder les dépendances à jour) |

### 3.12 Garde d'hôtes IA et mode hors ligne

Code : `ai/guards.py`, `core/config.py`, `ops/checks.py`.

- `CRAG_ALLOW_EXTERNAL_PROVIDERS=false` en production : la configuration **refuse de démarrer** si `CRAG_ENV=prod` et que l'autorisation est vraie (`ConfigError`). `compose.prod.yaml` force `false` ; `compose.dev.yaml` met `true`.
- À chaque construction d'un fournisseur (LLM, embeddings, reranker, OCR), `check_url_allowed` impose un schéma `http`/`https`, un hôte présent, et — hors mode externe — un hôte figurant dans `CRAG_AI_ALLOWED_HOSTS` (insensible à la casse, port ignoré). Test : `tests/unit/test_ai_guards.py`, `tests/unit/test_config.py::test_prod_forbids_external_providers`.
- `cli check-config` signale en erreur un fournisseur dont l'hôte n'est pas autorisé.
- Aucun contenu de document ni en-tête d'autorisation n'est journalisé par la couche d'IA (`ai/http.py`).
- **Limite** : la garde compare des noms d'hôtes ; elle ne résout pas le DNS, ne contrôle pas l'adresse IP, et ne suit pas les redirections HTTP éventuelles (le client `httpx` utilise le comportement par défaut, qui ne les suit pas). Elle ne remplace pas un filtrage réseau (3.7).
- `configs/dev-mistral.env` (API externe Mistral) est réservé au développement avec des documents fictifs ; la clé doit être dans `secrets/ai_api_key`, non versionné.

### 3.13 Open WebUI : télémétrie et mode hors ligne

`compose.yaml` fixe pour Open WebUI : `ENABLE_SIGNUP=false`, `OFFLINE_MODE=true`, `HF_HUB_OFFLINE=1`, `ANONYMIZED_TELEMETRY=false`, `SCARF_NO_ANALYTICS=true`, `DO_NOT_TRACK=true`, `ENABLE_OLLAMA_API=false`, `RAG_EMBEDDING_MODEL_AUTO_UPDATE=false`, `RAG_RERANKING_MODEL_AUTO_UPDATE=false`, `WHISPER_MODEL_AUTO_UPDATE=false`, `ENABLE_COMMUNITY_SHARING=false`. **Seules `ENABLE_SIGNUP` et `WEBUI_URL` sont notées comme vérifiées dans la documentation ; les autres variables portent « à vérifier »** dans le fichier. En outre, le réseau `app` est interne : même si une de ces variables n'était pas respectée, Open WebUI ne pourrait pas joindre Internet — à confirmer en conditions réelles.

## 4. Obligations de configuration d'Open WebUI

Ces obligations s'appliquent à l'exploitation ; **le dépôt ne peut ni les imposer ni les contrôler**. Elles sont à vérifier à l'installation et après chaque mise à jour d'Open WebUI.

1. **`ENABLE_SIGNUP=false`** (fixé par `compose.yaml`) : seuls les comptes créés par un administrateur existent. Vérifier aussi l'absence de connexion OAuth/LDAP non prévue.
2. **Interdire aux utilisateurs la création de Tools et de Functions** (interface d'administration, permissions des utilisateurs ; chemin exact à confirmer sur la v0.13.4). Un Tool est du code Python exécuté **dans le processus Open WebUI** : un utilisateur capable d'en créer peut lire les Valves (donc `identity_token_secret`), fabriquer un jeton pour n'importe quel e-mail, y compris un administrateur du backend, et exécuter du code sur le serveur Open WebUI. C'est le point de sécurité le plus important de l'intégration.
3. **Seuls les administrateurs installent et modifient** le Pipe (`contract_pipe.py`) et le Tool (`contract_tools.py`), après relecture du code. Ne jamais installer un Tool ou une Function tiers.
4. **Valves** : `IDENTITY_SECRET` doit être égal au contenu de `secrets/identity_token_secret`. Les Valves du Pipe et du Tool sont modifiables par les administrateurs seulement. **Attention** : dans le code actuel, `IDENTITY_SECRET` est déclaré comme chaîne ordinaire (sans marquage de champ secret) : il est probablement affiché en clair dans l'interface d'administration et stocké dans la base d'Open WebUI (volume `openwebui_data`, donc **inclus dans les sauvegardes**) — à vérifier sur la v0.13.4. Restreindre en conséquence les comptes administrateurs d'Open WebUI et l'accès aux sauvegardes.
5. **Désactiver le RAG natif** d'Open WebUI pour le modèle « Assistant Contrats » (pas de base de connaissances, pas d'injection de fichiers en contexte) : il contournerait les ACL du backend.
6. N'ajouter **aucune connexion à un modèle externe** (OpenAI, Ollama…) dans Open WebUI : le LLM est appelé par le backend ; Open WebUI n'a pas d'accès réseau sortant.
7. Limiter le nombre de **comptes administrateurs** d'Open WebUI : un administrateur Open WebUI contrôle le secret de signature, donc peut usurper n'importe quel utilisateur du backend (6.1).
8. Garder `WEBUI_SECRET_KEY` (fichier `secrets/openwebui.env`) secret et distinct des autres secrets.

## 5. Procédures

### 5.1 Rotation des secrets

Les secrets sont lus **au démarrage** : tout changement exige le redémarrage des conteneurs concernés. Il n'existe pas de période de double validité : une rotation provoque une brève interruption, et les requêtes en cours échouent.

**`identity_token_secret`** (jeton d'identité) :
1. Générer une nouvelle valeur (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) et l'écrire dans `secrets/identity_token_secret` (droits `0600`, ACL `u:10001:r`).
2. Redémarrer `api` (et `worker`, qui monte aussi le secret) : `docker compose ... up -d --force-recreate api worker`.
3. Dans Open WebUI, mettre à jour la Valve `IDENTITY_SECRET` du **Pipe** et du **Tool** (deux endroits).
4. Contrôler : une question dans l'interface ; l'audit ne doit pas montrer de `401` répétés (les rejets de jeton sont dans les journaux de l'API : `jeton d'identité refusé`).
5. En cas de compromission suspectée, faire la rotation **avant** toute autre action, puis examiner l'audit (5.3). Un jeton volé vaut au plus 60 s + 10 s de tolérance après sa création ; le secret, lui, permet de forger des jetons indéfiniment.

**`download_url_secret`** : écrire le nouveau fichier, redémarrer `api` et `worker`. Tous les liens émis (≤ 10 min) deviennent invalides ; les utilisateurs en redemandent un.

**Mots de passe de base** (`db_app_password`, `db_owner_password`, `db_superuser_password`) : le fichier n'est pris en compte par le script d'initialisation qu'à la création du volume. Pour une rotation :
1. Ouvrir `psql` en interactif dans le conteneur (le mot de passe est saisi par `\password`, pas passé en argument) : `docker compose ... exec postgres psql -U postgres`, puis `\password rag_app` (ou `rag_owner`, `postgres`).
2. Écrire la même valeur dans le fichier secret correspondant (`0600`, ACL).
3. Recréer `api`, `worker`, `migrate` pour `db_app_password` et `db_owner_password`.
4. Vérifier : `curl` interne sur `/ready` (ou `docker compose ps`), et `python -m contract_rag.cli check-config`.
Ne pas mettre le mot de passe dans une ligne de commande ni dans l'historique du shell.

**`WEBUI_SECRET_KEY`** : modifier `secrets/openwebui.env` et recréer `openwebui` ; les sessions existantes sont invalidées.

**Clé des fournisseurs d'IA** : fichier `secrets/ai_api_key`, monté dans `api` et `worker` et lu par `CRAG_LLM_API_KEY_FILE`, `CRAG_EMBEDDING_API_KEY_FILE`, `CRAG_RERANK_API_KEY_FILE`, `CRAG_OCR_API_KEY_FILE` (un fichier vide signifie « pas de clé »). Remplacer le fichier puis recréer `api` et `worker`.

Après toute rotation : mettre à jour la conservation hors ligne des secrets (les sauvegardes `backup.sh` **ne contiennent pas** les secrets).

### 5.2 Révocation d'un utilisateur

1. **Désactiver dans le backend** : `PATCH /v1/admin/users/{id}` avec `{"is_active": false}` (rôle `admin`). Effet **immédiat à la requête suivante** : chaque requête résout l'utilisateur et refuse un compte inactif (403, audité `auth.login` / `inactive`) ; les liens signés qu'il détient cessent aussi de fonctionner (le téléchargement vérifie `is_active`). Un administrateur ne peut pas se désactiver lui-même.
2. **Retirer ses droits** : supprimer ses entrées ACL (`DELETE /v1/admin/acl/{id}`) et ses appartenances de groupe (`DELETE /v1/admin/groups/{gid}/members/{uid}`) ; repasser son rôle à `lecteur` si le compte doit être conservé.
3. **Désactiver ou supprimer le compte dans Open WebUI** pour qu'il ne puisse plus émettre de jeton.
4. Examiner son activité dans l'audit (5.3) ; ses rapports restent accessibles à un administrateur.
5. Si le compte avait un rôle d'administrateur Open WebUI : traiter comme une compromission du secret de signature (5.1, rotation de `identity_token_secret`).
Les valeurs extraites ou validées par l'utilisateur restent attribuées à son identifiant (`reviewed_by`), conservé pour l'audit.

### 5.3 Journalisation et réponse à incident

**Sources de traces**

| Source | Contenu | Conservation |
|---|---|---|
| Table `audit_log` | Actions applicatives (voir 3.4) | Durable, en base, **sauvegardée** ; aucune purge automatique |
| Journaux de l'API et du worker (stdout, JSON, Docker `json-file`) | Requêtes (méthode, chemin, statut, durée, `request_id`), rejets de jeton, erreurs, étapes d'ingestion | Rotation Docker : 10 Mo × 5 fichiers par service ; **perdus au-delà**, non centralisés |
| Journaux Nginx (stdout, JSON) | IP, URI complète (y compris la requête de `/dl/`), statut, `request_id` | idem |
| `ingestion_events` | Historique des étapes par document | Base |

Le même `request_id` relie les journaux Nginx, l'API et l'audit.

**Requêtes utiles** (exécutées avec `psql` en tant que `rag_owner` ou `postgres`) :

```sql
-- Refus et erreurs des dernières 24 h
SELECT ts, actor_email, action, outcome, client_ip, details
FROM audit_log WHERE outcome <> 'success' AND ts > now() - interval '24 hours' ORDER BY ts DESC;

-- Activité d'un utilisateur
SELECT ts, action, resource_type, resource_id, outcome, client_ip
FROM audit_log WHERE actor_email = 'prenom.nom@exemple' ORDER BY ts DESC LIMIT 500;

-- Qui a téléchargé ou consulté un document
SELECT ts, actor_email, action FROM audit_log
WHERE resource_id = '<uuid>' OR details->'documents' ? '<uuid>' ORDER BY ts;
```

**Démarche**

1. **Qualifier** : accès non autorisé ? fuite de secret ? document piégé ? service indisponible ?
2. **Contenir** : désactiver le compte concerné (5.2) ; en cas de doute sur la clé de signature, faire la rotation de `identity_token_secret` (5.1) ; si une machine est compromise, couper l'accès à Nginx au niveau du pare-feu ; pour un document piégé, l'exclure en retirant ses droits (aucune route de suppression n'existe).
3. **Préserver** : copier les journaux Docker avant qu'ils ne tournent (`docker compose logs --no-log-prefix > fichier`), lancer une sauvegarde (`scripts/backup.sh`) ; l'audit étant en ajout seul pour l'application, il est exploitable comme preuve **sauf compromission de `rag_owner` ou du superutilisateur**.
4. **Analyser** : requêtes ci-dessus, `request_id` dans les journaux, `cli verify-storage` pour détecter une altération des fichiers, `cli check-config` pour détecter une dérive de configuration.
5. **Éradiquer et rétablir** : rotation des secrets concernés, correction de la cause, restauration depuis une sauvegarde saine si nécessaire (`scripts/restore.sh`, destructif ; à valider d'abord par `scripts/restore_test.sh`).
6. **Documenter** : consigner l'incident, la chronologie, les comptes touchés, les documents exposés, la décision de notification.

Ces procédures sont décrites mais **n'ont jamais été exercées** (pas d'exercice d'incident, pas de test de restauration réel).

## 6. Risques résiduels

### 6.1 Confiance dans Open WebUI et dans son secret

- Le secret HS256 est **partagé** et **symétrique** : quiconque le détient (administrateur Open WebUI, administrateur système, utilisateur capable de créer un Tool, lecteur d'une sauvegarde d'`openwebui_data`) peut se faire passer pour n'importe quel utilisateur, y compris un administrateur du backend (il suffit de connaître l'e-mail d'un compte). Il n'y a ni signature asymétrique, ni liaison à une session, ni identifiant de jeton (`jti`) : un jeton intercepté peut être **rejoué pendant 60 s**.
- Le backend fait confiance à `sub` et `email` du jeton. Un e-mail modifiable côté Open WebUI par l'utilisateur lui-même pourrait provoquer un conflit d'identité (refusé) mais pas une prise de compte, car l'identité stable est `sub` ; si deux comptes Open WebUI partageaient un `sub`, ils partageraient les droits (impossible en fonctionnement normal d'Open WebUI).
- Un utilisateur du backend qui est administrateur dans Open WebUI et `admin` dans le backend cumule les privilèges ; la séparation n'est pas technique mais organisationnelle.
- L'IP cliente de l'audit provient de `X-Forwarded-For` ; `uvicorn` est lancé avec `--forwarded-allow-ips=*` : tout composant du réseau `app` (donc Open WebUI) peut fixer l'IP enregistrée. Le champ n'est pas une preuve.

### 6.2 LLM et contenu généré

- Les mesures de la section 3.10 réduisent le risque d'injection d'instructions mais **ne l'éliminent pas** : la vérification des citations contrôle qu'une référence `[n]` existe, **pas** que l'extrait cité soutienne l'affirmation ; un document piégé peut orienter une réponse dont les citations sont formellement valides. La détection de motifs est lexicale (français et anglais) et contournable (reformulation, autre langue, texte dans une image). Aucun test n'a été fait avec un LLM réel ni avec des documents piégés réels.
- La réponse du LLM est transmise **telle quelle en Markdown** à Open WebUI (le README du Pipe le note) : un contenu injecté pourrait produire un lien ou une image Markdown. En production hors ligne, une exfiltration vers Internet est bloquée par l'absence de route, mais pas vers un hôte du réseau interne joignable par le navigateur de l'utilisateur.
- Le LLM peut se tromper ou répondre à partir d'un mauvais passage : les chiffres des comparaisons, des avenants et des bordereaux viennent de calculs Python sur des valeurs extraites, elles-mêmes issues de règles lexicales ou d'un LLM et soumises à validation humaine ; **une valeur non validée peut être erronée**, c'est signalé (statut `pending`, indicateur « à vérifier »).

### 6.3 Contrôle d'accès : cas limites

- **Rapports Excel** : un rapport appartient à son créateur ; il reste téléchargeable par lui, tant que son compte est actif, **même si ses droits sur les documents sources sont retirés après la création du rapport** (les droits sur les documents ne sont pas revérifiés au téléchargement d'un rapport). Un rapport est un export figé des valeurs au moment de la génération.
- **Valeurs extraites visibles via la recherche transversale** : elles sont filtrées par la visibilité du document source (aucune fuite constatée dans les tests), mais l'existence de filtres sur les valeurs permet à un utilisateur de **déduire** des propriétés de documents **visibles** uniquement.
- Les administrateurs voient tous les documents et tous les rapports.
- **Pas de suppression** : retirer un document d'un utilisateur se fait par les ACL ; aucun mécanisme ne purge un document ou ses empreintes (droit à l'effacement non couvert).
- `contracts` et `companies` ne sont créés par aucun code : le périmètre « marché » n'est pas protégé par une ACL propre ; seules les ACL de projet et de document existent.

### 6.4 Réseau, conteneurs, hôte

- Trafic interne non chiffré (Nginx → Open WebUI → API → PostgreSQL) : un attaquant ayant accès au réseau Docker de l'hôte lirait jetons et données ; l'isolement repose sur l'hôte.
- Aucune limitation de débit sur `/v1/*` (l'API n'est atteignable que par Open WebUI) : un utilisateur authentifié peut saturer le LLM ou la base par des questions répétées ; Nginx ne limite que `/dl/` (10 req/s par IP). L'API ne limite pas le nombre de requêtes d'un même utilisateur.
- Pas de CSP stricte sur Open WebUI (XSS : dépend de la sécurité d'Open WebUI).
- Le filtrage de `ai_egress`, les ACL POSIX des secrets, l'étiquetage SELinux et l'uid des images (PostgreSQL 999, Nginx 101) **n'ont pas été vérifiés**. Le service OCR n'a pas d'authentification ; il ne doit pas être joignable hors du réseau Docker.
- Les images ne sont figées par digest que par la discipline de l'exploitation : aucun balayage de vulnérabilités ni signature d'images n'est en place. Les dépendances Python sont figées par `uv.lock`, sans audit automatique.
- Les sauvegardes (`backup.sh`) contiennent les documents et la base en clair, ainsi que le volume d'Open WebUI (probablement les Valves) ; elles ne sont ni chiffrées ni copiées hors serveur par le script. Leurs droits dépendent de l'hôte.
- Le journal Docker (10 Mo × 5) peut perdre des traces avant une enquête ; l'audit en base n'est pas purgé mais n'est pas externalisé.

### 6.5 Données

- Les recherches et questions sont conservées dans l'audit (500 premiers caractères) : données potentiellement sensibles, lisibles par SQL par les administrateurs de la base.
- Les extraits des documents envoyés au serveur d'IA transitent en clair sur le réseau interne ; la protection repose sur le serveur d'IA et son réseau.
- Pas de chiffrement au repos applicatif : le chiffrement du disque (volumes `pg_data` et `documents`) est à la charge de l'hôte.

## 7. Points à vérifier

| # | Point | Où |
|---|---|---|
| 1 | Docker jamais lancé : durcissement, réseaux `internal`, secrets, SELinux, uid des volumes, `read_only` et écriture dans `/data/documents` | `compose*.yaml`, `secrets/README.md` |
| 2 | Structure du Pipe et des Tools Open WebUI v0.13.4 (signature, `__user__`, `__files__`, événements) | `openwebui/README.md` |
| 3 | Variables d'environnement Open WebUI hors-ligne et télémétrie (hors `ENABLE_SIGNUP`, `WEBUI_URL`) | `compose.yaml` |
| 4 | Permission « création de Tools/Functions par les utilisateurs » : emplacement dans l'interface et effet réel | Open WebUI |
| 5 | Stockage et affichage de la Valve `IDENTITY_SECRET` (clair dans l'interface, présent dans `openwebui_data` et donc dans les sauvegardes) | Open WebUI |
| 6 | Règles de pare-feu pour `ai_egress` : seule destination autorisée = serveur d'IA | hôte |
| 7 | Comportement face à un LLM réel : citations, refus, résistance à l'injection ; évaluation sur de vrais contrats et documents piégés | `qa/answer.py`, `security/injection.py` |
| 8 | Mots de passe PostgreSQL : rotation réelle, effet sur `migrate`, `api`, `worker` | 5.1 |
| 9 | Scripts `backup.sh`, `restore.sh`, `restore_test.sh`, `offline_*.sh`, `preflight.sh` : jamais exécutés ; restauration jamais testée ; chiffrement des sauvegardes non traité | `scripts/` |
| 10 | Les clés d'API des fournisseurs d'IA et `CRAG_PUBLIC_URL` ne sont pas transmises par `compose.yaml` : à compléter si un fournisseur exige une clé | `compose.yaml` |
| 11 | Droit à l'effacement et purge des documents : non implémentés | — |
| 12 | Rejeu possible d'un jeton pendant 60 s et d'un lien pendant 10 min ; ajout éventuel d'un `jti` ou d'un lien à usage unique | `auth/`, `reporting/links.py` |
| 13 | Revérification des droits sur les documents sources au téléchargement d'un rapport | `api/compare.py` |
| 14 | Limitation de débit des routes `/v1/*` par utilisateur | — |
| 15 | Calibrage des seuils de détection d'injection (taux de faux positifs sur de vrais contrats) | `security/injection.py` |

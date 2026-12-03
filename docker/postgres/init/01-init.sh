#!/bin/bash
# Initialisation PostgreSQL : exécutée UNE SEULE FOIS, au premier démarrage (volume pg_data vide),
# en superuser. Image : pgvector/pgvector:0.8.7-pg18 (tag vérifié sur Docker Hub).
# Note : l'entrypoint source les .sh non exécutables ; ne pas utiliser `exit` ici.
set -euo pipefail

# Mots de passe lus dans les secrets Docker (jamais dans l'environnement ni dans les logs).
OWNER_PW="$(cat /run/secrets/db_owner_password)"
APP_PW="$(cat /run/secrets/db_app_password)"

# Les mots de passe sont passés comme variables psql et interpolés avec :'var'
# (littéral correctement échappé par psql) : aucune injection SQL possible.
# Le SQL arrive par stdin car l'interpolation de variables n'est pas faite avec -c.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v owner_pw="$OWNER_PW" -v app_pw="$APP_PW" <<'EOSQL'
-- Rôles : rag_owner (propriétaire, non superuser) et rag_app (aucun droit de propriété).
CREATE ROLE rag_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'owner_pw';
CREATE ROLE rag_app   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_pw';

-- Base possédée par rag_owner.
CREATE DATABASE contract_rag OWNER rag_owner;

-- Connexion à la nouvelle base (les variables psql sont conservées).
\connect contract_rag

-- Extensions (créées par le superuser).
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Le schéma public appartient à rag_owner ; PUBLIC ne peut plus y créer d'objets.
ALTER SCHEMA public OWNER TO rag_owner;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Durcissement : seul rag_app (et le propriétaire) peut se connecter à la base.
REVOKE CONNECT ON DATABASE contract_rag FROM PUBLIC;
GRANT CONNECT ON DATABASE contract_rag TO rag_app;
GRANT USAGE ON SCHEMA public TO rag_app;

-- Droits par défaut sur les objets futurs créés par rag_owner (migrations).
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_app;
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO rag_app;
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO rag_app;
EOSQL

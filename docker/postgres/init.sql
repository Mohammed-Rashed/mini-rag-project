-- Runs once, as the bootstrap administrator, on an empty development volume.
\set ON_ERROR_STOP on
\set app_password `cat /run/secrets/postgres_app_password`

BEGIN;
CREATE EXTENSION IF NOT EXISTS vector VERSION '1.0.0';
CREATE ROLE mini_rag LOGIN PASSWORD :'app_password';
REVOKE CREATE, TEMPORARY ON DATABASE mini_rag FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE mini_rag TO mini_rag;
GRANT USAGE ON SCHEMA public TO mini_rag;
COMMIT;

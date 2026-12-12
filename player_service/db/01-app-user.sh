#!/bin/sh
# Runs once, as the admin user, when player-db is first created.
# The admin creates and owns the schema; player_app can only read and add rows.
set -e
# The password comes from a Docker secret (a file), not from the environment.
PLAYER_DB_PASSWORD="$(cat "$PLAYER_DB_PASSWORD_FILE")"
psql -v ON_ERROR_STOP=1 --single-transaction \
     -v app_password="$PLAYER_DB_PASSWORD" -v db_name="$POSTGRES_DB" \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
CREATE ROLE player_app LOGIN PASSWORD :'app_password';
REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO player_app;

-- Keep this table aligned with the User model in db.py.
CREATE TABLE public.users (
    id              VARCHAR(36)  PRIMARY KEY,
    username        VARCHAR(64)  NOT NULL UNIQUE,
    password_hashed VARCHAR(128) NOT NULL,
    created_at      TIMESTAMPTZ  NOT NULL
);

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO player_app;
-- The service only does SELECT and INSERT.
GRANT SELECT, INSERT ON TABLE public.users TO player_app;
EOSQL

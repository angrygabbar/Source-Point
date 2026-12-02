#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE commerce_keycloak LOGIN PASSWORD '${KEYCLOAK_DB_PASSWORD}';
CREATE DATABASE commerce_keycloak OWNER commerce_keycloak;
REVOKE ALL ON DATABASE commerce_keycloak FROM PUBLIC;
SQL

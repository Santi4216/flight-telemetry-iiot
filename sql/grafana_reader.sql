-- Read-only database user for Grafana.
-- Runs by itself on a new database. On an existing one, run it once (it is safe
-- to repeat):
-- docker compose exec timescaledb psql -U flight -d flight_telemetry -f /sql/grafana_reader.sql

\set ON_ERROR_STOP on
\getenv reader_password GRAFANA_DB_PASSWORD

-- PostgreSQL has no CREATE ROLE IF NOT EXISTS; \gexec runs the generated text.
SELECT 'CREATE ROLE grafana_reader'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'grafana_reader') \gexec

ALTER ROLE grafana_reader WITH LOGIN PASSWORD :'reader_password';
-- A heavy dashboard query must not slow down ingestion for long.
ALTER ROLE grafana_reader SET statement_timeout = '15s';

GRANT USAGE ON SCHEMA public TO grafana_reader;
GRANT SELECT ON telemetry, flight_alerts TO grafana_reader;

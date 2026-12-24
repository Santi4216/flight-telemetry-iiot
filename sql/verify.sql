-- Phase 1 smoke test. Run with:
-- docker compose exec timescaledb psql -U flight -d flight_telemetry -f /sql/verify.sql
\pset pager off

\echo '1) Flights received'
SELECT flight_id, count(*) AS samples, min(time) AS first_sample, max(time) - min(time) AS duration
FROM telemetry
GROUP BY flight_id
ORDER BY first_sample DESC
LIMIT 5;

\echo '2) Phases of the latest flight'
SELECT phase,
       count(*)                            AS samples,
       round(max(altitude_ft)::numeric)    AS max_alt_ft,
       round(avg(engine_rpm)::numeric)     AS avg_n1_rpm,
       round(avg(egt_c)::numeric)          AS avg_egt_c,
       round(avg(fuel_flow_kgh)::numeric)  AS avg_fuel_kgh
FROM telemetry
WHERE flight_id = (SELECT flight_id FROM telemetry ORDER BY time DESC LIMIT 1)
GROUP BY phase
ORDER BY min(time);

\echo '3) Latest exceedance events'
SELECT rule_code, severity, phase,
       round(peak_value::numeric, 1) AS peak, threshold,
       started_at, ended_at - started_at AS lasted
FROM flight_alerts
ORDER BY started_at DESC
LIMIT 10;

\echo '4) Hypertable chunks'
SELECT chunk_name, range_start, range_end, is_compressed
FROM timescaledb_information.chunks
WHERE hypertable_name = 'telemetry'
ORDER BY range_start DESC;

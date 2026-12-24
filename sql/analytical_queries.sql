-- Analytical queries for operational decisions.
-- docker compose exec timescaledb psql -U flight -d flight_telemetry -f /sql/analytical_queries.sql
\pset pager off

-- ---------------------------------------------------------------------------
-- 1) Fuel efficiency per flight phase
-- Question: where does each flight spend its fuel, and what does it get for it?
--
-- Sources sample at different rates (1 Hz and 5 Hz), so counting rows or
-- averaging would be wrong. Each sample is weighted by the time until the next
-- one. Gaps are capped at 2 s: a paused simulator burns no fuel.
--
-- Approximations: fuel is engine 1 only, and distance uses true airspeed
-- estimated as +2 % per 1000 ft over indicated airspeed, with no wind.
-- ---------------------------------------------------------------------------
\echo '1) Fuel efficiency per flight phase'
WITH samples AS (
    SELECT flight_id, time, phase, fuel_flow_kgh,
           airspeed_kt * (1 + 0.02 * altitude_ft / 1000) AS tas_kt,
           LEAST(EXTRACT(EPOCH FROM LEAD(time) OVER (PARTITION BY flight_id ORDER BY time) - time), 2) / 3600 AS hours
    FROM telemetry
    WHERE fuel_flow_kgh IS NOT NULL
), phases AS (
    SELECT flight_id, phase,
           min(time)                  AS first_seen,
           sum(hours)                 AS hours,
           sum(fuel_flow_kgh * hours) AS fuel_kg,
           sum(tas_kt * hours)        AS distance_nm
    FROM samples
    WHERE phase IS NOT NULL
    GROUP BY flight_id, phase
)
SELECT flight_id, phase,
       round((hours * 60)::numeric, 1)                      AS minutes,
       round(fuel_kg::numeric, 1)                           AS fuel_kg,
       round((100 * fuel_kg / NULLIF(sum(fuel_kg) OVER (PARTITION BY flight_id), 0))::numeric, 1) AS pct_of_fuel,
       round(distance_nm::numeric, 1)                       AS distance_nm,
       round((fuel_kg / NULLIF(distance_nm, 0))::numeric, 2) AS kg_per_nm
FROM phases
ORDER BY flight_id DESC, first_seen;

-- ---------------------------------------------------------------------------
-- 2) Rolling averages: EGT that departs from its own recent trend
-- Question: is the engine drifting before it reaches a hard limit?
--
-- RANGE works in time, ROWS would work in number of samples. With sources at
-- different rates only RANGE means "the last 60 seconds" for all of them.
-- One row per flight: the moment of its largest deviation.
-- ---------------------------------------------------------------------------
\echo '2) Largest EGT departure from its 60-second rolling average in cruise'
WITH rolling AS (
    SELECT flight_id, time, egt_c,
           avg(egt_c) OVER last_minute AS egt_avg_60s
    FROM telemetry
    WHERE phase = 'CRUISE' AND egt_c IS NOT NULL
    WINDOW last_minute AS (
        PARTITION BY flight_id ORDER BY time
        RANGE BETWEEN INTERVAL '60 seconds' PRECEDING AND CURRENT ROW
    )
)
SELECT DISTINCT ON (flight_id)
       flight_id, time,
       round(egt_c::numeric, 1)                 AS egt_c,
       round(egt_avg_60s::numeric, 1)           AS egt_avg_60s,
       round((egt_c - egt_avg_60s)::numeric, 1) AS deviation
FROM rolling
ORDER BY flight_id DESC, abs(egt_c - egt_avg_60s) DESC;

-- ---------------------------------------------------------------------------
-- 3) Exceedance summary per aircraft type
-- Question: which limits are broken most often, once flying time is considered?
--
-- Raw counts favour whoever flies least, so events are also given per flight
-- hour. LEFT JOIN keeps aircraft that flew with no event at all.
-- An event still open when its flight ended is closed at the last sample.
-- ---------------------------------------------------------------------------
\echo '3) Exceedance summary per aircraft type'
WITH flights AS (
    SELECT flight_id, aircraft_type, max(time) AS last_sample,
           EXTRACT(EPOCH FROM max(time) - min(time)) / 3600 AS hours
    FROM telemetry
    GROUP BY flight_id, aircraft_type
), exposure AS (
    SELECT aircraft_type, count(*) AS flights, sum(hours) AS hours
    FROM flights
    GROUP BY aircraft_type
), events AS (
    SELECT f.aircraft_type, a.rule_code, a.severity, a.peak_value,
           COALESCE(a.ended_at, f.last_sample) - a.started_at AS duration
    FROM flight_alerts a
    JOIN flights f USING (flight_id)
)
SELECT x.aircraft_type, x.flights, e.rule_code,
       count(e.rule_code)                                      AS events,
       count(*) FILTER (WHERE e.severity = 'CRITICAL')         AS critical,
       round((count(e.rule_code) / NULLIF(x.hours, 0))::numeric, 1) AS per_flight_hour,
       round(EXTRACT(EPOCH FROM avg(e.duration))::numeric, 1)  AS avg_seconds,
       round(max(abs(e.peak_value))::numeric, 1)               AS worst_abs_peak
FROM exposure x
LEFT JOIN events e USING (aircraft_type)
GROUP BY x.aircraft_type, x.flights, x.hours, e.rule_code
ORDER BY x.aircraft_type, events DESC;

-- ---------------------------------------------------------------------------
-- 4) Chain of events: what happened, and how fast one led to the next
-- Question: how much time was there to react?
--
-- LAG compares each event with the previous one of the same flight.
-- Only flights with three or more events are listed.
-- ---------------------------------------------------------------------------
\echo '4) Chain of events in flights with 3 or more'
WITH chain AS (
    SELECT flight_id, started_at, rule_code, severity, peak_value,
           started_at - LAG(started_at) OVER w           AS after_previous,
           started_at - FIRST_VALUE(started_at) OVER w   AS after_first,
           count(*) OVER (PARTITION BY flight_id)        AS events
    FROM flight_alerts
    WINDOW w AS (PARTITION BY flight_id ORDER BY started_at, rule_code)
)
SELECT flight_id, to_char(started_at, 'HH24:MI:SS') AS utc, rule_code, severity,
       round(peak_value::numeric, 1)                         AS peak,
       round(EXTRACT(EPOCH FROM after_previous)::numeric, 1) AS s_after_previous,
       round(EXTRACT(EPOCH FROM after_first)::numeric, 1)    AS s_after_first
FROM chain
WHERE events >= 3
ORDER BY flight_id DESC, started_at, rule_code;

-- ---------------------------------------------------------------------------
-- 5) Data quality: gaps in the recording
-- Question: can the other four answers be trusted?
--
-- Pausing FlightGear also appears here, because the bridge skips paused data.
-- ---------------------------------------------------------------------------
\echo '5) Recording gaps longer than 2 seconds'
WITH steps AS (
    SELECT flight_id, time - LAG(time) OVER (PARTITION BY flight_id ORDER BY time) AS step
    FROM telemetry
)
SELECT flight_id,
       count(*)                                             AS samples,
       count(*) FILTER (WHERE step > INTERVAL '2 seconds')  AS gaps,
       COALESCE(max(step) FILTER (WHERE step > INTERVAL '2 seconds'), INTERVAL '0') AS longest_gap
FROM steps
GROUP BY flight_id
ORDER BY flight_id DESC;

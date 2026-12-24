-- Schema for flight-telemetry-iiot.
-- Runs once, when the database volume is created. To apply changes during
-- development: docker compose down -v && docker compose up -d --build --wait

\set ON_ERROR_STOP on

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- ---------------------------------------------------------------------------
-- telemetry: one row per aircraft sample
-- ---------------------------------------------------------------------------
CREATE TABLE telemetry (
    time                TIMESTAMPTZ      NOT NULL,  -- event time, set by the source
    flight_id           TEXT             NOT NULL,
    aircraft_id         TEXT             NOT NULL,
    aircraft_type       TEXT             NOT NULL,  -- selects the engine limits
    source              TEXT             NOT NULL,  -- simulator, flightgear, esp32
    phase               TEXT             CHECK (phase IN ('TAKEOFF', 'CLIMB', 'CRUISE', 'DESCENT', 'LANDING')),

    -- Sensors are nullable because sources differ: an ESP32 with an MPU6050
    -- reports attitude only. NULL means "not measured", which is not zero.
    altitude_ft         DOUBLE PRECISION,
    airspeed_kt         DOUBLE PRECISION,           -- indicated airspeed
    vertical_speed_fpm  DOUBLE PRECISION,
    heading_deg         DOUBLE PRECISION,
    pitch_deg           DOUBLE PRECISION,           -- positive = nose up
    roll_deg            DOUBLE PRECISION,           -- positive = right wing down
    engine_rpm          DOUBLE PRECISION,           -- engine 1; N1 (fan) on turbofans
    egt_c               DOUBLE PRECISION,           -- engine 1
    fuel_flow_kgh       DOUBLE PRECISION,           -- engine 1

    ingested_at         TIMESTAMPTZ      NOT NULL DEFAULT now(),

    -- MQTT QoS 1 can deliver a message twice. This key makes the second insert
    -- a no-op. TimescaleDB requires the partition column (time) in it.
    PRIMARY KEY (flight_id, time)
);

-- Partition by time into 1-day chunks. This also creates an index on (time DESC).
SELECT create_hypertable('telemetry', by_range('time', INTERVAL '1 day'));

-- "Latest reading / history of one aircraft", across its flights.
CREATE INDEX telemetry_aircraft_time_idx ON telemetry (aircraft_id, time DESC);

-- After 7 days a chunk is converted from rows to compressed columns.
-- 7 days matches the oldest sample the ingestor accepts, so late data does not
-- land in converted chunks.
ALTER TABLE telemetry SET (
    timescaledb.enable_columnstore = true,
    timescaledb.segmentby = 'flight_id',
    timescaledb.orderby = 'time DESC'
);
CALL add_columnstore_policy('telemetry', after => INTERVAL '7 days');

-- ---------------------------------------------------------------------------
-- flight_alerts: one row per exceedance event, not one per sample
-- ---------------------------------------------------------------------------
-- A plain table: a few rows per flight, and rows are updated while an event is
-- in progress.
CREATE TABLE flight_alerts (
    alert_id     BIGINT           GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    flight_id    TEXT             NOT NULL,
    aircraft_id  TEXT             NOT NULL,
    phase        TEXT,                               -- phase when the event began
    rule_code    TEXT             NOT NULL,
    parameter    TEXT             NOT NULL,          -- telemetry column that triggered it
    severity     TEXT             NOT NULL CHECK (severity IN ('CAUTION', 'CRITICAL')),
    threshold    DOUBLE PRECISION NOT NULL,          -- limit for the severity reached
    peak_value   DOUBLE PRECISION NOT NULL,          -- worst value during the event
    started_at   TIMESTAMPTZ      NOT NULL,
    ended_at     TIMESTAMPTZ      CHECK (ended_at >= started_at),  -- NULL = still active

    -- Lets the ingestor use INSERT ... ON CONFLICT DO UPDATE safely on replays.
    UNIQUE (flight_id, rule_code, started_at)
);

CREATE INDEX flight_alerts_started_idx ON flight_alerts (started_at DESC);

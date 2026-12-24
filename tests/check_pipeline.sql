-- Integration check: one simulated flight must arrive complete, with its three
-- injected faults. Fails with a non-zero exit code when it does not.
\set ON_ERROR_STOP on

DO $$
DECLARE
    samples INTEGER;
    rules   TEXT;
BEGIN
    SELECT count(*) INTO samples FROM telemetry WHERE source = 'simulator';
    SELECT string_agg(rule_code, ',' ORDER BY started_at) INTO rules FROM flight_alerts WHERE ended_at IS NOT NULL;

    IF samples <> 2220 THEN
        RAISE EXCEPTION 'expected 2220 samples, found %', samples;
    END IF;
    IF rules IS DISTINCT FROM 'EXCESSIVE_BANK,EGT_OVERTEMP,N1_OVERSPEED' THEN
        RAISE EXCEPTION 'unexpected alerts: %', rules;
    END IF;
END $$;

\echo 'pipeline OK: 2220 samples and 3 alerts'

# Flight Telemetry IIoT

[![CI](https://github.com/Santi4216/flight-telemetry-iiot/actions/workflows/ci.yml/badge.svg)](https://github.com/Santi4216/flight-telemetry-iiot/actions/workflows/ci.yml)

An end-to-end aviation telemetry pipeline: aircraft data goes from **FlightGear or a Python simulator** through **MQTT** into **TimescaleDB**, is checked against **FOQA-style safety limits**, and is replayed in **Grafana**. One command starts everything.

![Grafana dashboard replaying a loss of control](docs/images/07-grafana-crash.png)

*A Cessna 172P that I flew, and lost, in FlightGear. The dashed red lines are exceedances detected by the pipeline.*

## What it found

**A loss of control, reconstructed from data alone.** The first limit was broken at 15:10:19 UTC. Six more events followed within 16 seconds, and about 26 seconds after the first one the aircraft hit the ground.

| After first event | Exceedance | Peak | Limit |
|---:|---|---:|---:|
| 0.0 s | Bank angle | 50.7° left | 45° |
| 1.4 s | Nose down | 11.3° | 10° |
| 3.2 s | Engine overspeed | 3322 rpm | 2700 rpm |
| 8.2 s | Nose down | 53.1° | 10° |
| 11.6 s | Bank angle | 60.8° left | 45° |
| 13.4 s | Never-exceed speed | 194 kt | 158 kt |
| 16.2 s | Bank angle | 180° (inverted) | 45° |

**Fuel rate and fuel total tell different stories.** In the simulated A320 flight, takeoff burns fuel fastest, but climb uses 58 % of the total and takeoff only 7 %.

**The dashboard exposed a bug.** It showed an aircraft "landing" upside down at 0 rpm. The phase logic trusted the wheel sensor alone, and inverted wheels never touch the ground. Airspeed is now a second condition, with a regression test.

## Architecture

```mermaid
flowchart LR
    SIM["Python flight simulator<br/>A320 profile"] -- "MQTT QoS 1" --> MQ
    FG["FlightGear<br/>Cessna 172P"] -- UDP --> BR["Bridge<br/>units, flight phase"] -- "MQTT QoS 1" --> MQ
    ESP["ESP32 + MPU6050<br/>optional"] -. "MQTT QoS 1" .-> MQ
    MQ["Mosquitto<br/>persistent queue"] --> ING["Ingestor<br/>validation, FOQA rules"]
    ING -- "one transaction<br/>per batch" --> DB[("TimescaleDB<br/>telemetry, flight_alerts")]
    DB -- "read-only role" --> GR["Grafana"]
```

Every source publishes the same JSON to `aircraft/telemetry`, so adding one needs no change to the ingestor.

## Quick start

You need Docker with Compose. Nothing else has to be installed.

```bash
git clone https://github.com/Santi4216/flight-telemetry-iiot.git
cd flight-telemetry-iiot
cp .env.example .env
docker compose up -d --build --wait
docker compose run --rm simulator --speed 60   # a 37-minute flight in 37 seconds
```

Open <http://localhost:3000>. In the **Flights** table at the bottom, click a flight to replay it.

<details>
<summary><b>Fly it yourself with FlightGear</b></summary>

1. In the FlightGear launcher, choose the Cessna 172P and add this under *Settings → Additional Settings*, with your own path:

   ```
   --data="C:\path\to\flight-telemetry-iiot\flightgear"
   --generic=socket,out,5,127.0.0.1,5500,udp,telemetry
   ```

2. Press *Fly!*, then *Cessna C172P → Autostart*.
3. `docker compose logs bridge --tail 5` should show `receiving data from FlightGear`.

![Cessna 172P on the runway in FlightGear](docs/images/04-flightgear-cessna.png)
</details>

<details>
<summary><b>Connect an ESP32 + MPU6050 (optional, not yet tested on hardware)</b></summary>

The default broker accepts connections only from this computer. The override file adds a second, password-protected listener for the local network.

```bash
docker run --rm -it -v "${PWD}/mosquitto/config:/work" eclipse-mosquitto:2.1.2-alpine mosquitto_passwd -c /work/passwords esp32
docker compose -f docker-compose.yml -f docker-compose.esp32.yml up -d --wait
```

Then copy `firmware/esp32_mpu6050/secrets.example.h` to `secrets.h`, fill it in, and flash the sketch with the Arduino IDE. The connection is not encrypted: use it on a network you trust.
</details>

## Engineering decisions

**No data loss when a service stops.** The ingestor acknowledges an MQTT message only after its row is committed. QoS 1 may then deliver it twice, so the primary key `(flight_id, time)` turns repeats into no-ops. CI checks this on every push: it flies with the ingestor offline and expects all 2,220 samples afterwards.

| Ingestor offline: the third flight is missing | Ingestor back: all 2,220 samples arrive |
|---|---|
| ![Two flights stored](docs/images/02-ingestor-off.png) | ![Three flights stored](docs/images/03-ingestor-on.png) |

**Invalid is not the same as dangerous.** An EGT of -9999 °C is a broken sensor, so it is rejected. A 180° bank is real, so it is stored and flagged.

**Events, not samples.** Twenty seconds over a limit is one event with a start, a peak and an end. Hysteresis stops noise around a limit from creating dozens of events.

**Limits belong to the aircraft.** A320: N1 5200 rpm, EGT 915/950 °C (CFM56-5B4 type certificate). C172P: 2700 rpm, 158 KIAS. The 45° bank, 25° nose-up and 10° nose-down limits are the FAA upset values; the 30° bank caution is my own choice.

**Crash-only ingestor.** On any lost connection it exits and Docker restarts it. Recovery and normal start share one code path, and open events are reloaded from the database.

**TimescaleDB for telemetry, a plain table for alerts.** Telemetry is append-only and queried by time: one-day chunks, compressed after a week. Alerts are few and get updated while an event is in progress.

**Least privilege.** Grafana connects with a role that can only run `SELECT`, and all ports are bound to `127.0.0.1`.

## SQL analysis

[`sql/analytical_queries.sql`](sql/analytical_queries.sql) answers five questions:

| Question | Technique |
|---|---|
| Where is fuel spent, and what does it buy? | `LEAD` to weight each sample by its duration |
| Is the engine drifting from its own trend? | 60-second rolling average with a `RANGE` window |
| Which limits are broken most, per flight hour? | CTEs, `FILTER`, `LEFT JOIN` to keep clean flights |
| How long was there to react? | `LAG` and `FIRST_VALUE` over events |
| Can the other answers be trusted? | Gap detection with `LAG` |

```bash
docker compose exec timescaledb psql -U flight -d flight_telemetry -f /sql/analytical_queries.sql
```

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

The unit tests need no hardware, broker or database. On GitHub Actions a second job starts the full stack and checks it end to end, including Grafana's access to the database.

## Known limitations

- A320 data is synthetic. It is shaped to be plausible, not recorded from an aircraft.
- Engine values and fuel are for engine 1 only. Distances use estimated true airspeed and no wind.
- An event still open when recording stops is closed at the last sample, so time spent stopped after a crash inflates average event durations.
- When FlightGear stutters or is paused, samples are missing. Query 5 lists the gaps.
- Mosquitto saves its queue every 30 seconds, so a sudden broker crash can lose up to that much queued data.
- One invalid sensor value rejects the whole message.

## Project layout

```
simulator/    Python flight simulator (A320 profile with injected faults)
bridge/       FlightGear UDP to MQTT
flightgear/   FlightGear protocol definition
ingestor/     MQTT to TimescaleDB: validation, rules, database
sql/          schema, read-only role, analytical queries
grafana/      provisioned data source and dashboard
firmware/     ESP32 + MPU6050 sketch
tests/        unit tests and the CI pipeline check
```

---

Built by [Santiago](https://github.com/Santi4216), Mechatronics Engineering student. MQTT · Python · PostgreSQL/TimescaleDB · Docker · Grafana · GitHub Actions

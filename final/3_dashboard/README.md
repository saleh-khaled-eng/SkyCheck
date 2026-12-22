# SkyCheck dashboard and fog application

SkyCheck checks the motors of a drone before and after a flight. The fog application runs on the laptop: it starts
the check, joins the evidence of all sensors into one health score per motor, gives a verdict (READY, CAUTION or
NOT READY), stores the history and sends a copy to the cloud.

## IoT architecture

| Layer | Hardware | Job | Protocol out |
|---|---|---|---|
| Edge | ESP32-S3 on the drone: 4 x MPU-6050, INMP441 microphone, DHT11, Pixhawk link on TELEM2 | Samples vibration at 500 Hz, computes RMS, peak frequency and 5 frequency bands on the board, drives the motor test with safety limits, shows the verdict with LEDs and buzzer | MQTT over TLS (QoS 1 for results, Last Will) |
| Fog | Laptop | Mosquitto broker, decision, SQLite history, dashboard | HTTP on this laptop only; HTTPS to the cloud |
| Cloud | ThingsBoard Cloud | Long-term history of every check, remote view | |

Wind comes from the Open-Meteo.com API (a forecast for the area, not a measurement beside the drone).

## Run it (Windows)

1. Double-click `start_skycheck.bat` and log in at http://localhost:5000. User and password are `DASH_USER` and
   `DASH_PASS` in `.env`.
2. Follow the guide "Before you start the check" on the page. **Propellers off.**
3. Press **Run pre-flight check**. It takes about 45 s. **STOP motors** ends it at any moment.

First time on a new laptop: `pip install -r requirements.txt`, `python broker/make_passwords.py`,
`python broker/make_certs.py`, then flash `1_sensor_node/motor_node`. For the cloud copy put the ThingsBoard
device token in `.env`. Without hardware: `python simulator.py`.

## One check

Room noise, then motor 1, 2, 3, 4, one at a time at 15 % for 7 s. The ESP32 refuses more than 20 %, more than 8 s,
an armed drone or a battery under 3.4 V per cell. Motor numbers follow ArduPilot Quad-X: 1 front-right,
2 back-left, 3 front-left, 4 back-right.

**Health score per motor** (`health.py`), 0 to 100 %: Good from 70, Watch from 40, Warning from 20, else Fault.
It is an index, not a probability. The evidence:

| Evidence | What it compares |
|---|---|
| Vibration | RMS at all 4 sensors against the healthy value of the same motor at the same sensor |
| Pattern | Isolation Forest, trained on our healthy runs only |
| Sound | The motor against the other three motors of the same check |
| Current | Battery current against the healthy value of this motor |

Only vibration can give Fault alone. A rise seen by one sensor only gives at most Watch ("check that sensor").
If the drone was pushed during the test, the motor is not judged and the page asks to repeat.

| Verdict | When | Arming |
|---|---|---|
| READY | everything inside the limits; valid for 10 minutes | free |
| CAUTION | a motor at Watch, wind gusts over the limit, or no usable sound | free: a warning only, the pilot decides |
| NOT READY | a motor at Warning or Fault, low battery, a node, sensor or data missing, mean wind, temperature or humidity over the limit | blocked |
| NOT TESTED | the check could not finish; the page says why and what to do | unchanged |

The limits in `config.py` (for example wind 10 m/s) are our own settings, not legal limits.

**Arming block:** after NOT READY the ESP32 sets the Pixhawk aux function Motor Emergency Stop, so the pre-arm check
fails, and writes the reason in the Messages tab of Mission Planner. It is never sent while armed and changes no
parameter. A passed check, "Allow arming" or a Pixhawk restart removes it. Switch: `ARM_LOCK` in `.env`.

**Save baseline** averages the last 10 checks. Press it only when all motors are healthy.

## MQTT topics (all start with `skycheck/`)

| Topic | Sender | Content |
|---|---|---|
| `node/<name>/status` | each node | `online` (retained), Last Will `offline` |
| `cmd/start`, `cmd/motor`, `cmd/arm` | fog | measure now; spin one motor or stop; remove the arming block |
| `motor_node/result` | ESP32 | features of one measurement |
| `motor_node/live`, `motor_node/vib`, `motor_node/env` | ESP32 | state, live vibration and sound, temperature and humidity |
| `motor_node/raw` | ESP32 | raw samples, only in recording mode |
| `fc/power`, `fc/motor`, `fc/arm` | ESP32 | battery, motor command answer, arming block state |
| `status` | fog | latest verdict (retained) |

## Files

| File | Purpose |
|---|---|
| `fog_dashboard.py`, `config.py`, `health.py`, `decision.py` | Application, settings, health score, verdict |
| `static/index.html` | Dashboard page: guide, verdict, motor health, live graphs (one lane per sensor), history |
| `thingsboard/skycheck_dashboard.json` | Dashboard to import in ThingsBoard |
| `broker/` | Mosquitto configuration, access rules, scripts for passwords and certificates |
| `collect.py`, `capture_all.py` | Repeat checks and label the data (**motors spin**) |
| `motor_runs.jsonl`, `motor_labels.csv`, `all_together.jsonl` | Recorded measurements and their labels |
| `ml_compare.py` | Ratio rule, Isolation Forest, Random Forest, SVM, kNN; `--unseen` tests new faults and surfaces |
| `latency_test.py` | Measures the MQTT round-trip delay |
| `fc_bridge.py` | Spare USB bridge to the Pixhawk, only if TELEM2 does not work |
| `start_skycheck.bat` | Starts the broker and the fog application, opens the page |
| `simulator.py` | Made-up data for tests without hardware |
| `REFERENCES.md` | Source of each design choice |

## Security

- Port 8883: TLS with our own CA, login and access rules. Port 1883 listens on this laptop only.
- The dashboard needs a login and is served on this laptop only. Change the password before opening it to a network.
- Never share `.env`, `broker/passwords`, `broker/certs/*.key` or the `*_secrets.h` files.

## Known limits

- The healthy values belong to this drone, at 15 %, without propellers. Two checks on a second table passed.
- Real faults tested: tape on motors 1 and 4, and one wire pressing on motor 2. No worn bearing or broken propeller.
- The ESCs send no speed, so the rotation speed is estimated from the vibration.

# SkyCheck message format (v1)

All messages go through the Mosquitto broker on the laptop (TLS, port 8883).
Payloads are JSON, UTF-8. Times are Unix epoch milliseconds (`ts`).
Frequencies in Hz, acceleration in g, sound level in dBFS, wind in km/h.

Every payload has these common fields:

| Field | Type | Meaning |
|---|---|---|
| `v` | int | Format version (currently `1`) |
| `node` | string | `vib1`, `snd1`, `fog` |
| `ts` | int | Time the message was made |
| `run` | string | Test run ID, e.g. `R-20261121-0930` (set by fog when a check starts) |

## Topics

| Topic | From → To | Retained | QoS |
|---|---|---|---|
| `skycheck/cmd/start` | snd1 (button) → fog | no | 1 |
| `skycheck/cmd/run` | fog → vib1, snd1 | no | 1 |
| `skycheck/vib/features` | vib1 → fog | no | 1 |
| `skycheck/vib/raw` | vib1 → fog (data collection only) | no | 0 |
| `skycheck/snd/features` | snd1 → fog | no | 1 |
| `skycheck/weather` | fog → (dashboard, snd1) | yes | 1 |
| `skycheck/decision` | fog → snd1 (LED/buzzer), dashboard | yes | 1 |
| `skycheck/status/<node>` | each node (Last Will) | yes | 1 |

## Flow of one check

1. Operator presses the button on the ground station → `skycheck/cmd/start`.
2. Fog creates a `run` ID and sends `skycheck/cmd/run` with the test steps.
3. Drone motors spin (one at a time, then all). Nodes send features for each step.
4. Fog combines vibration + sound + weather → `skycheck/decision`.
5. Fog tells the flight controller to stay locked or allow arming (MAVLink).

## Payloads

### `skycheck/cmd/start`
```json
{"v":1,"node":"snd1","ts":1763710200000,"run":null,"source":"button"}
```

### `skycheck/cmd/run`
```json
{
  "v":1,"node":"fog","ts":1763710200500,"run":"R-20261121-0930",
  "mode":"preflight",
  "steps":[
    {"step":1,"motor":1,"throttle_pct":20,"dur_s":5},
    {"step":2,"motor":2,"throttle_pct":20,"dur_s":5},
    {"step":3,"motor":3,"throttle_pct":20,"dur_s":5},
    {"step":4,"motor":4,"throttle_pct":20,"dur_s":5},
    {"step":5,"motor":0,"throttle_pct":20,"dur_s":5}
  ]
}
```
`mode`: `preflight` or `postflight`. `motor: 0` = all motors.

### `skycheck/vib/features`
One message per step, all 4 sensors together.
```json
{
  "v":1,"node":"vib1","ts":1763710206000,"run":"R-20261121-0930","step":1,
  "fs_hz":1000,"n_fft":1024,
  "motors":[
    {"m":1,"rms_g":0.42,"peak1x_hz":118.2,"peak1x_g":0.31,"peak2x_g":0.06,"ok":true},
    {"m":2,"rms_g":0.09,"peak1x_hz":118.0,"peak1x_g":0.04,"peak2x_g":0.01,"ok":true},
    {"m":3,"rms_g":0.08,"peak1x_hz":117.9,"peak1x_g":0.03,"peak2x_g":0.01,"ok":true},
    {"m":4,"rms_g":0.10,"peak1x_hz":118.1,"peak1x_g":0.05,"peak2x_g":0.01,"ok":true}
  ]
}
```
- `m` = motor number (1–4, ArduPilot order). `ok` = sensor read without error.
- `rms_g` = overall vibration (vector magnitude, gravity removed).
- `peak1x_*` = biggest peak near the motor rotation frequency (imbalance). `peak2x_g` = at 2× (misalignment / loose mount).

### `skycheck/vib/raw` (data collection only, Task 11)
```json
{"v":1,"node":"vib1","ts":1763710206000,"run":"R-20261121-0930","step":1,"m":1,
 "fs_hz":1000,"seq":0,"ax":[...],"ay":[...],"az":[...]}
```
Chunks of 256 samples, `seq` counts up. Off by default.

### `skycheck/snd/features`
```json
{
  "v":1,"node":"snd1","ts":1763710206100,"run":"R-20261121-0930","step":1,
  "fs_hz":16000,"n_fft":2048,
  "level_dbfs":-18.4,"bpf_hz":236.5,"bpf_db":-24.1,
  "harmonics_db":[-24.1,-31.0,-38.2],"noise_floor_db":-62.0
}
```
`bpf_hz` = blade-pass frequency (rotation × number of blades, 2 blades → ≈ 2 × 1x).

### `skycheck/weather`
```json
{
  "v":1,"node":"fog","ts":1763710100000,"run":null,
  "src":"open-meteo+noaa","ok":true,
  "wind_10m_kmh":12.0,"wind_80m_kmh":19.5,"wind_120m_kmh":23.0,"gust_kmh":28.0,
  "rain_mm":0.0,"is_day":1,"kp":2.33
}
```
If the fetch fails: `"ok": false` and other fields `null` → decision is NOT READY.

### `skycheck/decision`
```json
{
  "v":1,"node":"fog","ts":1763710232000,"run":"R-20261121-0930",
  "result":"NOT_READY","method":"A",
  "reasons":[
    {"code":"VIB_IMBALANCE","motor":1,"detail":"1x peak 0.31 g, 7x the other motors"},
    {"code":"WIND_HIGH","detail":"gust 28 km/h > 25"}
  ],
  "motors":[{"m":1,"state":"FAULT"},{"m":2,"state":"OK"},{"m":3,"state":"OK"},{"m":4,"state":"OK"}],
  "fc_lock":true
}
```
- `result`: `READY` or `NOT_READY`. `method`: `A` (rules) or `B` (light AI).
- `motors[].state`: `OK`, `WARN`, `FAULT`.
- `fc_lock`: true = flight controller told to block arming.

Reason codes:

| Code | Meaning |
|---|---|
| `VIB_IMBALANCE` | High 1× peak (prop/motor imbalance) |
| `VIB_LOOSE` | High 2× / broadband (loose mount, bearing) |
| `VIB_HIGH_RMS` | Overall vibration above limit |
| `SND_MISMATCH` | Blade-pass or level differs from healthy baseline |
| `WIND_HIGH` | Wind or gust above limit |
| `RAIN` | Rain > 0 |
| `NIGHT` | `is_day` = 0 |
| `KP_HIGH` | Geomagnetic Kp ≥ 5 (GPS risk) |
| `NO_WEATHER` | Internet / weather fetch failed |
| `NODE_OFFLINE` | A node's status is `offline` |
| `SENSOR_ERROR` | A sensor reported `ok: false` |

LED/buzzer on the ground station: green = READY, red + 3 beeps = NOT READY, blinking blue = test running.

### `skycheck/status/<node>`
Sent as `online` when the node connects. The same topic is set as its **Last Will** with `offline`.
```json
{"v":1,"node":"vib1","ts":1763710000000,"state":"online","fw":"0.1.0","rssi":-58}
```

## Broker access (ACL)

| User | Can publish | Can subscribe |
|---|---|---|
| `vib1` | `skycheck/vib/#`, `skycheck/status/vib1` | `skycheck/cmd/run` |
| `snd1` | `skycheck/snd/#`, `skycheck/cmd/start`, `skycheck/status/snd1` | `skycheck/cmd/run`, `skycheck/decision`, `skycheck/weather` |
| `fog` | `skycheck/#` | `skycheck/#` |
| `cloud` | — | `skycheck/decision`, `skycheck/weather`, `skycheck/vib/features`, `skycheck/snd/features`, `skycheck/status/#` |

Example files: `fog/broker/mosquitto.conf.example`, `fog/broker/acl.example`.

# SkyCheck

Pre-flight / post-flight motor and propeller health check for a multirotor drone.
COE 550 (IoT: Applications and Implementation), KFUPM, term 261.

The drone is tied down, each motor is spun up, and SkyCheck answers one question:
**READY** or **NOT READY** to fly. If NOT READY, the flight controller keeps the motors locked.

## How it works

```
 Node 1 (on drone)                 Node 2 (ground station)
 ESP32-S3 + 4 x MPU6050            ESP32-S3 + INMP441 mic
 FFT, 1x peak, RMS per motor       sound FFT, blade-pass
 start button, LED, buzzer  <------------------+
        |  MQTT/TLS                            |  MQTT/TLS
        v                                      v
 +----------------------- Laptop (fog) -----------------------+
 | Mosquitto (TLS 8883, passwords, ACL, Last Will)            |
 | Weather: Open-Meteo + NOAA Kp over HTTPS                   |
 | Decision script: Method A (rules) / Method B (light AI)    |
 | MAVLink (pymavlink) -> flight controller arming lock       |
 +-------------------------------------------------------------+
        |  HTTPS
        v
 ThingsBoard (cloud dashboard)
```

- No internet = no weather = **NOT READY**.
- Motor lock: ArduPilot Lua arming check. Other flight controllers: fallback (status + disarm).
- Before the drone arrives: a 4-fan rig (tape on one blade = fake fault) and ArduPilot SITL.

## Repo layout

| Folder | What goes here |
|---|---|
| `edge-vibration/` | Node 1 firmware: ESP32-S3 + 4 x MPU6050 |
| `edge-sound/` | Node 2 firmware: ESP32-S3 + INMP441, button, LED, buzzer |
| `fog/` | Laptop: broker config, weather service, decision script, MAVLink link |
| `fc-lua/` | ArduPilot Lua arming-lock script |
| `cloud/` | ThingsBoard setup and dashboard export |
| `docs/` | Design notes, message format, diagrams, test results |
| `data/` | Recorded test runs (`raw/`) and features (`processed/`) |

Message format (MQTT topics + JSON): [`docs/message-format.md`](docs/message-format.md)

## Rules for the team

1. Never commit passwords, keys, certificates or Wi-Fi credentials. Use `secrets.h` / `.env` (both ignored) and commit a `*.example` copy.
2. Work in a branch, open a pull request, merge to `main` when it runs.
3. Follow `docs/message-format.md` exactly. If you need a change, update the doc in the same pull request.
4. Tasks and owners live in the team task sheet, not here.

Final demo: Saturday 5 Dec 2026.

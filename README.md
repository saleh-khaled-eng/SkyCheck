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

## Final implementation (December 2026)

The working system is in [`final/`](final/). It differs from the early plan above: one ESP32-S3 on the drone reads all sensors, and each motor is spun alone and compared with its own healthy baseline.

| Folder | Content |
|---|---|
| `final/1_sensor_node/` | ESP32-S3 firmware (PlatformIO): 4 x MPU-6050, INMP441, DHT11, MAVLink to the Pixhawk |
| `final/3_dashboard/` | Fog application, dashboard, broker setup, recorded data ([README](final/3_dashboard/README.md)) |

Measured with propellers off, 15 % throttle, on one drone: 0 false alarms in 40 healthy motor results, every tape fault detected, and arming blocked on the real Pixhawk after NOT READY. The simple baseline ratio performed as well as the machine learning score.

**Setup:** in `final/1_sensor_node/motor_node/include/` copy `wifi_secrets.example.h` to `wifi_secrets.h` and `mqtt_secrets.example.h` to `mqtt_secrets.h`. Then run `broker/make_passwords.py` and `broker/make_certs.py` in `final/3_dashboard/`; the second one creates `ca_cert.h`. Flash the board after that.

An AI assistant (Claude) helped write and debug code and documents. The team chose the design, built the hardware and ran all tests.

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

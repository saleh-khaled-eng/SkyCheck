# fog — Laptop

- `broker/` Mosquitto TLS 8883, passwords, ACL, Last Will (examples only, real certs/passwords stay local).
- `weather/` Open-Meteo (wind 10/80/120 m, gusts, rain, is_day) + NOAA Kp over HTTPS.
- `decision/` Method A (rules) and Method B (light AI) → `skycheck/decision`.
- `mavlink/` pymavlink link to the flight controller (SITL first).

Python 3.11+. Put dependencies in `requirements.txt`.

Tasks: Secure MQTT broker, Weather service, Decision script, Flight controller link, Security tests, Light AI model.

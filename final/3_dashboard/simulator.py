"""SkyCheck simulator: stands in for the real nodes until the hardware arrives.

It publishes the SAME MQTT topics and JSON as the real ESP32 nodes will, so the
fog app and dashboard do not change when you swap in real hardware.

  python simulator.py                 # 4 healthy motors
  python simulator.py --fault 3       # motor 3 has a damaged propeller
  python simulator.py --fault 2 --severity 0.4 --wind 12
  python simulator.py --motors 1,3    # only the 2 front motors (rear ESCs out)

Behaviour
- motor_node and weather_node send 'online' (retained) and set 'offline' as Last Will.
- Weather every 6 s, battery every 2 s.
- A test runs when the dashboard's Start button publishes skycheck/cmd/start,
  and also automatically every --every seconds (0 = only on button).

Signal model (simple, for demo only): RMS vibration of a healthy motor ~ N(1.0, 0.04) g.
A damaged propeller adds imbalance, which raises the 1x-rotation peak and the
overall RMS (Ghalamchi & Mueller 2019); we model it as RMS * (1 + severity).
"""
import argparse
import json
import random
import threading
import time

import paho.mqtt.client as mqtt

import config  # also loads .env

T = "skycheck"
p = argparse.ArgumentParser()
p.add_argument("--host", default="localhost")
p.add_argument("--port", type=int, default=config.MQTT_PORT)
p.add_argument("--fault", type=int, default=0, help="motor number with a damaged prop (0 = none)")
p.add_argument("--severity", type=float, default=0.8, help="extra vibration, 0.8 = +80%%")
p.add_argument("--wind", type=float, default=3.0, help="mean wind m/s")
p.add_argument("--temp", type=float, default=27.0)
p.add_argument("--volts", type=float, default=12.4)
p.add_argument("--motors", default="1,2,3,4", help="motors that send data, e.g. 1,3")
p.add_argument("--seconds", type=int, default=5, help="test length, used for raw_bytes")
p.add_argument("--every", type=int, default=20, help="auto test period s (0 = off)")
a = p.parse_args()


# broker logins from .env. The motor_node login exists only on the ESP32, so for a
# simulated motor_node the fog login is used.
LOGIN = {"weather_node": ("weather_node", "MQTT_PASS_WEATHER"), "fc_bridge": ("fc_bridge", "MQTT_PASS_FC")}


def make_client(name):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sim-{name}")
    user, key = LOGIN.get(name, ("fog", "MQTT_PASS"))
    config.secure(c, user, config.os.environ.get(key))
    c.will_set(f"{T}/node/{name}/status", "offline", qos=1, retain=True)
    c.on_connect = lambda c_, u, f, rc, pr: c_.publish(
        f"{T}/node/{name}/status", "online", qos=1, retain=True)
    c.connect(a.host, a.port, keepalive=15)
    c.loop_start()
    return c


motor = make_client("motor_node")
weather = make_client("weather_node")
fc = make_client("fc_bridge")
phase_next = ["pre"]


def run_test(phase):
    throttle_hz = 70.0  # rotation frequency at test throttle (~4200 RPM)
    motors = {}
    for m in [int(x) for x in a.motors.split(",")]:
        rms = random.gauss(1.0, 0.04)
        mic = random.gauss(62, 1.0)
        if m == a.fault:
            rms *= 1 + a.severity
            mic += 6 * a.severity
        if phase == "post":
            rms *= 1.03  # a bit warmer/looser after flight
        motors[str(m)] = {"rms": round(rms, 3),
                          "peak_hz": round(random.gauss(throttle_hz, 0.8), 1),
                          "mic_db": round(mic, 1)}
    motor.publish(f"{T}/motor_node/result",
                  json.dumps({"phase": phase, "motors": motors,
                              # raw samples the edge did NOT send: 1 kHz x 3 axes x 2 B per MPU
                              "raw_bytes": len(motors) * 1000 * 3 * 2 * a.seconds}), qos=1)
    print(time.strftime("%H:%M:%S"), phase, {k: v["rms"] for k, v in motors.items()})


def on_cmd(c, u, m):
    phase = json.loads(m.payload).get("phase", "pre")
    time.sleep(2)  # the real node spins the motors for a few seconds
    run_test(phase)


motor.message_callback_add(f"{T}/cmd/start", on_cmd)
motor.subscribe(f"{T}/cmd/start", qos=1)


def auto():
    while a.every:
        time.sleep(a.every)
        run_test(phase_next[0])
        phase_next[0] = "post" if phase_next[0] == "pre" else "pre"


threading.Thread(target=auto, daemon=True).start()
t = 0
try:
    while True:
        if t % 6 == 0:
            weather.publish(f"{T}/weather_node/data", json.dumps({
                "temp_c": round(random.gauss(a.temp, 0.3), 1),
                "humidity": round(random.gauss(45, 2), 1),
                "wind_ms": round(max(0, random.gauss(a.wind, 0.8)), 1)}))
        fc.publish(f"{T}/fc/power", json.dumps({
            "voltage": round(random.gauss(a.volts, 0.02), 2),
            "current": round(random.gauss(0.6, 0.05), 2)}))
        time.sleep(2)
        t += 2
except KeyboardInterrupt:
    pass

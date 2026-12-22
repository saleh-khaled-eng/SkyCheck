"""Measure the real Wi-Fi + MQTT round trip: laptop -> broker -> ESP32 -> broker -> laptop.

python latency_test.py [count]     (the motor_node must be online)
Saves every sample to latency_<date>.csv
"""
import csv, json, statistics as st, sys, threading, time
import paho.mqtt.client as mqtt
import config

N = int(sys.argv[1]) if len(sys.argv) > 1 else 200
got, ev, live = {}, threading.Event(), {}


def on_message(c, u, m):
    t = time.perf_counter()
    if m.topic.endswith("/live"):
        live.update(json.loads(m.payload)); return
    d = json.loads(m.payload)
    got[d["i"]] = (t - d["t"]) * 1000
    ev.set()


c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="skycheck-latency")
config.secure(c)
c.on_message = on_message
c.connect(config.MQTT_HOST, config.MQTT_PORT)
c.subscribe([("skycheck/motor_node/pong", 0), ("skycheck/motor_node/live", 0)])
c.loop_start(); time.sleep(2.5)
for i in range(N):
    ev.clear()
    c.publish("skycheck/cmd/ping", json.dumps({"i": i, "t": time.perf_counter()}))
    ev.wait(1.0); time.sleep(0.1)
time.sleep(0.5)
v = sorted(got.values())
name = time.strftime("latency_%Y-%m-%d_%H%M.csv")
with open(name, "w", newline="") as f:
    w = csv.writer(f); w.writerow(["i", "rtt_ms"]); w.writerows([k, round(x, 2)] for k, x in got.items())
print("node:", live)
print(f"sent {N}, answered {len(v)}, lost {N - len(v)}")
if v:
    print(f"round trip ms: mean {st.fmean(v):.1f}, median {st.median(v):.1f}, "
          f"p95 {v[int(.95 * len(v)) - 1]:.1f}, max {v[-1]:.1f}   -> {name}")

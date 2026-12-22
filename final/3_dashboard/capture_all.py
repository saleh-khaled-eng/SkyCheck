"""Spin all 4 motors TOGETHER (or only one), record all sensors, stop. Repeat.

    python capture_all.py healthy 10 [step]      step 0 = the same throttle for all;
                                                 1.5 = 15, 16.5, 18, 19.5 % for motors 1-4
    python capture_all.py tape_tiny_m1 3 0 1     only motor 1: saves battery when just one motor
                                                 has the fault. Goes to motor_runs.jsonl.
THE MOTORS SPIN: propellers off, nobody near. The ESP32 checks the limits (20 %, 8 s, disarmed,
battery). Any bad sensor, refused command, Ctrl+C or "STOP motors" ends the series.
Results: all_together.jsonl (motor "0" = room noise before the first run).
"""
import json, queue, statistics, sys, time

import paho.mqtt.client as mqtt

import config

label, n = sys.argv[1], int(sys.argv[2])
step = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
which = sys.argv[4] if len(sys.argv) > 4 else "all"
assert 1 <= n <= 15 and which in ("all", "1", "2", "3", "4")
FILE = "all_together.jsonl" if which == "all" else "motor_runs.jsonl"
T = config.TOPIC_ROOT
res, fc, amps, stopped = queue.Queue(), queue.Queue(), [], []


def on_message(c, u, m):
    d = json.loads(m.payload)
    if m.topic.endswith("/power"):
        amps.append((time.time(), d["current"], d["voltage"], d["cells"])); del amps[:-100]
    elif m.topic.endswith("/result"):
        res.put(d)
    elif m.topic.endswith("/fc/motor"):
        fc.put(d)
    elif d.get("stop"):
        stopped.append(1)


c = config.secure(mqtt.Client(mqtt.CallbackAPIVersion.VERSION2))
c.on_message = on_message
c.connect("localhost", 1883)
c.subscribe([(f"{T}/motor_node/result", 1), (f"{T}/fc/power", 0), (f"{T}/fc/motor", 1), (f"{T}/cmd/motor", 1)])
c.loop_start(); time.sleep(2)


def measure(name, running):
    t = time.time()
    c.publish(f"{T}/cmd/start", json.dumps({"phase": "bench"}), qos=1)
    r = res.get(timeout=8)
    w = [a for a in amps if a[0] >= t]
    mic = r["motors"].get("1", {}).get("mic_db")
    own = [r["motors"].get(s, {}).get("rms", 0) for s in "1234"]
    if len(r["motors"]) < 4 or any(v["i2c_err"] for v in r["motors"].values()) or min(own) < 0.001:
        raise RuntimeError(f"MPU problem {own}")
    if mic is None or mic > config.MIC_MAX_DB or None in r["mic_bands"]:
        raise RuntimeError(f"microphone problem, level {mic}")
    if not w or w[-1][2] < w[-1][3] * config.CELL_MIN_V:
        raise RuntimeError(f"battery low or no data {w[-1:]}")
    if running and (min(own) if which == "all" else own[int(which) - 1]) < config.MIN_RUN_RMS:
        raise RuntimeError(f"not all motors are running {own}")
    i = [a[1] for a in w]
    r.update(amps=round(statistics.fmean(i), 3), amps_n=len(i))
    with open(FILE, "a") as f:
        f.write(json.dumps({"ts": round(t, 1), "label": label, "motor": name, "solo": which != "all", "pct": config.MOTOR_TEST_PCT, "step": step,
                            "amps": round(statistics.fmean(i), 3), "battery": w[-1][2], "result": r}) + "\n")
    print(time.strftime("%T"), name, "rms", own, "Hz", [r["motors"][s]["peak_hz"] for s in "1234"], "mic", mic,
          r["mic_bands"], "A", min(i), "-", max(i), "V", w[-1][2], flush=True)


done, t0 = 0, time.time()
try:
    measure("0", False)
    for k in range(n):
        t = time.time()
        c.publish(f"{T}/cmd/motor", json.dumps({"motor": which, "pct": config.MOTOR_TEST_PCT, "step": step, "secs": 7}), qos=1)
        a = fc.get(timeout=5)
        if not a["ok"]:
            raise RuntimeError(a["error"])
        time.sleep(1.5)
        if stopped:
            raise RuntimeError("stopped by the user")
        measure(which, True); done += 1
        while time.time() < t + 11:
            if stopped:
                raise RuntimeError("stopped by the user")
            time.sleep(0.2)
except queue.Empty:
    print("STOPPED: no answer from the ESP32 or the Pixhawk")
except (RuntimeError, KeyboardInterrupt) as e:
    print("STOPPED:", e or "Ctrl+C")
finally:
    c.publish(f"{T}/cmd/motor", json.dumps({"stop": True}), qos=1).wait_for_publish(3)
    if done and which != "all":
        with open("motor_labels.csv", "a") as f:
            f.write(f"{label},{t0:.1f},{time.time():.1f},{done}\n")
    print(f"{done} good runs saved as '{label}'")

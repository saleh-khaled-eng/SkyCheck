"""Run the full one-by-one motor check several times and label it, to collect ML data.

    python collect.py healthy 10          motors clean
    python collect.py tape_small_m1 10    small tape on motor 1

THE MOTORS SPIN. Propellers off, nobody near the drone. It uses the same /api/start as the
dashboard button, so all its safety rules apply. The STOP motors button, Ctrl+C or any error
ends the whole series. Each line of motor_runs.jsonl in the time range gets its label from
motor_labels.csv (label, first time, last time).
"""
import csv, json, sys, time

import requests

import config



def sensor_problem(since, path="motor_runs.jsonl"):
    """Look at the newest measurement: every sensor must have given usable data."""
    try:
        row = json.loads(open(path).read().splitlines()[-1])
    except (OSError, IndexError, ValueError):
        return None
    if row["ts"] < since:
        return None
    r, where = row["result"], f"(motor {row['motor']})"
    for k in "1234":
        v = r["motors"].get(k)
        if not v:
            return f"MPU {k} does not answer {where}"
        if v["i2c_err"] or v["rms"] < 0.001:
            return f"MPU {k} gives bad data {where}"
    mic = r["motors"]["1"]["mic_db"]
    if mic is None or mic > config.MIC_MAX_DB or None in r["mic_bands"]:
        return f"microphone, level {mic} {where}"
    if not r.get("amps"):
        return f"no battery current {where}"


label, n = sys.argv[1], int(sys.argv[2])
assert 1 <= n <= 15, "1 to 15 runs per series, then let the motors cool"
U = f"http://127.0.0.1:{config.HTTP_PORT}"
s = requests.Session()
s.post(U + "/login", data={"user": config.DASH_USER, "password": config.DASH_PASS}).raise_for_status()
t0, done = time.time(), 0
try:
    for i in range(n):
        p = s.get(U + "/api/latest").json()["power"] or {}
        if p.get("voltage", 0) / p.get("cells", 4) < config.CELL_MIN_V or p.get("age_s", 99) > 5:
            print("battery low or no battery data:", p); break
        r = s.post(U + "/api/start", json={"phase": "pre", "confirm": True})
        if r.status_code != 200:
            print("not started:", r.json().get("error")); break
        time.sleep(2)
        bad = None
        while (st := s.get(U + "/api/latest").json())["run"]["active"]:
            bad = bad or sensor_problem(t0)
            if bad:
                s.post(U + "/api/stop")                  # do not waste battery on bad data
            time.sleep(1)
        bad = bad or sensor_problem(t0)
        if bad:
            print("STOPPED, SENSOR PROBLEM:", bad); break
        if st["run"]["error"]:
            print("stopped:", st["run"]["error"]); break
        done += 1
        print(f"{time.strftime('%T')} run {done}/{n} {st['latest']['decision']} {st['latest']['reasons']}", flush=True)
        time.sleep(5)
except KeyboardInterrupt:
    s.post(U + "/api/stop")
finally:
    if done:
        with open("motor_labels.csv", "a", newline="") as f:
            csv.writer(f).writerow([label, round(t0, 1), round(time.time(), 1), done])
    print(f"{done} good runs saved as '{label}'")

"""SkyCheck fog app: MQTT in -> decision -> SQLite -> HTTP dashboard + ThingsBoard.

Run:  python fog_dashboard.py      then open http://localhost:5000

MQTT topics (JSON payloads)
  skycheck/node/<name>/status   "online" / "offline"  (retained, Last Will)
  skycheck/motor_node/result    {"phase":"pre","motors":{"1":{"rms":..,"peak_hz":..,"mic_db":..},..}}
  skycheck/weather_node/data    {"temp_c":..,"humidity":..,"wind_ms":..}
  skycheck/fc/power             {"voltage":..,"current":..}   (Pixhawk power module via MAVLink bridge)
  skycheck/cmd/start            {"phase":"pre"|"post"}         (published by this app)
  skycheck/status               latest decision                 (published by this app, retained)

HTTP API (served to the browser)
  GET  /api/latest     live state + latest decision
  GET  /api/history    last N checks with per-motor results
  GET  /api/stats      descriptive statistics
  POST /api/start      start a test  {"phase":"pre"|"post"}
  POST /api/baseline   save the last healthy checks as each motor's baseline
"""
import hmac
import json
import logging
import os
import queue
import sqlite3
import ssl
import statistics
import threading
import time
from collections import deque

import paho.mqtt.client as mqtt
import requests
import requests.adapters
from flask import (Flask, jsonify, redirect, render_template_string, request,
                   send_from_directory, session)

import config
import decision
import health

log = logging.getLogger("skycheck")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
T = config.TOPIC_ROOT

# --------------------------------------------------------------------------- DB
SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, phase TEXT, decision TEXT,
  reasons TEXT, temp_c REAL, humidity REAL, wind_ms REAL, voltage REAL, current REAL);
CREATE TABLE IF NOT EXISTS motor_results (
  check_id INTEGER, motor TEXT, rms REAL, peak_hz REAL, mic_db REAL,
  peer_dev REAL, z REAL, level TEXT);
CREATE TABLE IF NOT EXISTS baseline (
  motor TEXT PRIMARY KEY, mean REAL, std REAL, n INTEGER, ts REAL);
CREATE TABLE IF NOT EXISTS sensor_rms (          -- one-by-one check: motor spinning, sensor read
  check_id INTEGER, motor TEXT, sensor TEXT, rms REAL);
CREATE TABLE IF NOT EXISTS sensor_baseline (     -- healthy value of each motor at each sensor
  motor TEXT, sensor TEXT, mean REAL, n INTEGER, ts REAL, PRIMARY KEY (motor, sensor));
"""
db_lock = threading.Lock()
db = sqlite3.connect(config.DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript(SCHEMA)
if "ratio" not in [r["name"] for r in db.execute("PRAGMA table_info(motor_results)")]:
    db.execute("ALTER TABLE motor_results ADD COLUMN ratio REAL")
if "health" not in [r["name"] for r in db.execute("PRAGMA table_info(motor_results)")]:
    db.execute("ALTER TABLE motor_results ADD COLUMN health REAL")
    db.execute("ALTER TABLE motor_results ADD COLUMN evidence TEXT")


def load_sensor_baseline():
    out = {}
    with db_lock:
        for r in db.execute("SELECT motor, sensor, mean FROM sensor_baseline"):
            out.setdefault(r["motor"], {})[r["sensor"]] = r["mean"]
    return out


def load_baseline():
    with db_lock:
        rows = db.execute("SELECT * FROM baseline").fetchall()
    return {r["motor"]: {"mean": r["mean"], "std": r["std"], "n": r["n"]} for r in rows}


# ------------------------------------------------------------------ live state
state_lock = threading.Lock()
state = {
    "nodes": {n: {"state": "unknown", "ts": 0} for n in config.EXPECTED_NODES},
    "weather": None, "power": None, "latest": None, "arm": None,
    "run": {"active": False, "step": "", "error": None},      # one-by-one motor check
}
# Live graphs: the last 5 minutes of every sensor, kept in memory only (not in the database)
live = deque(maxlen=6000)
live_lock = threading.Lock()


def add_live(**values):
    with state_lock:
        motor = state["run"].get("motor") if state["run"]["active"] else None
    with live_lock:
        live.append(dict(t=round(time.time(), 2), spin=motor, **values))


# Live numbers for the Edge -> Fog -> Cloud strip on the dashboard
pipe = {"mqtt_connected": False, "msgs": 0, "last_msg_ts": 0, "msg_times": [],
        "edge_payload_bytes": None, "edge_raw_bytes": None, "decision_ms": None,
        "http_requests": 0,
        "cloud": {"enabled": bool(config.TB_TOKEN), "sent": 0, "failed": 0,
                  "last_ok_ts": 0, "last_error": None}}

# ------------------------------------------------------------- ThingsBoard
tb_queue = queue.Queue(maxsize=500)


class WindowsCerts(requests.adapters.HTTPAdapter):
    """Check the HTTPS certificate with the certificates Windows trusts. Needed because
    the antivirus on this laptop scans HTTPS and signs it with its own certificate,
    which Python's built-in list does not know. Verification stays ON."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, ssl_context=ssl.create_default_context(), **kwargs)


def tb_worker():
    """Send each finished check to ThingsBoard Cloud over HTTPS.
    API: POST {host}/api/v1/{ACCESS_TOKEN}/telemetry  (ThingsBoard HTTP device API)."""
    url = f"{config.TB_HOST}/api/v1/{config.TB_TOKEN}/telemetry"
    http = requests.Session()
    http.mount("https://", WindowsCerts())
    while True:
        payload = tb_queue.get()
        for attempt in range(3):
            try:
                r = http.post(url, json=payload, timeout=5)
                r.raise_for_status()
                with state_lock:
                    pipe["cloud"]["sent"] += 1
                    pipe["cloud"]["last_ok_ts"] = time.time()
                    pipe["cloud"]["last_error"] = None
                break
            except requests.RequestException as e:
                # the error text contains the URL, i.e. the token, so log only its type
                log.warning("ThingsBoard upload failed (%s), try %d", type(e).__name__, attempt + 1)
                with state_lock:
                    pipe["cloud"]["last_error"] = type(e).__name__
                    if attempt == 2:
                        pipe["cloud"]["failed"] += 1
                time.sleep(2 ** attempt)


def to_thingsboard(check):
    if not config.TB_TOKEN:
        return
    values = {"decision": check["decision"], "ready": int(check["decision"] == "READY"),
              "phase": check["phase"], "reasons": "; ".join(check["reasons"])}
    for m, r in check["motors"].items():
        values[f"m{m}_rms"] = r["rms"]
        values[f"m{m}_peak_hz"] = r.get("peak_hz")
        values[f"m{m}_peer_dev"] = r["peer_dev"]
        values[f"m{m}_ratio"] = r.get("ratio")
        values[f"m{m}_health"] = r.get("health")
        values[f"m{m}_level"] = r["level"]
    for k in ("temp_c", "humidity", "wind_ms", "gust_ms"):
        if check["weather"].get(k) is not None:
            values[k] = check["weather"][k]
    fc = check["weather"].get("forecast")
    if fc:                                             # forecast + safe flying window (advisory)
        for h in ("h1", "h2"):
            for k in ("temp_c", "wind_ms", "gust_ms"):
                if fc.get(h) and fc[h].get(k) is not None:
                    values[f"fc_{h}_{k}"] = fc[h][k]
        values["fc_safe_now"] = int(fc["safe_now"])
        values["fc_safe_minutes"] = fc["safe_minutes"]
    for k in ("voltage", "current"):
        if check["power"].get(k) is not None:
            values[k] = check["power"][k]
    try:
        tb_queue.put_nowait({"ts": int(check["ts"] * 1000), "values": values})
    except queue.Full:
        log.warning("ThingsBoard queue full, dropping one check")


# ------------------------------------------------------------- check handling
profile = health.load_profile() if config.MOTOR_SEQUENCE else None     # learned from our healthy runs


def run_check(msg, payload_bytes=None):
    t0 = time.perf_counter()
    motors = {str(k): v for k, v in msg.get("motors", {}).items()}
    with state_lock:
        weather = dict(state["weather"] or {})
        power = dict(state["power"] or {})
        nodes = {k: dict(v) for k, v in state["nodes"].items()}
    if msg.get("sequence"):
        results = decision.sequence_health(motors, load_sensor_baseline(), profile)
    else:
        results = decision.motor_health(motors, load_baseline())
    verdict, reasons = decision.decide(results, weather, power, nodes)
    now = time.time()
    check = {"ts": now, "phase": msg.get("phase", "pre"), "decision": verdict,
             "reasons": reasons, "motors": results, "weather": weather, "power": power,
             "valid_until": now + config.READY_VALID_S if verdict != "NOT READY" else None}
    with db_lock:
        cur = db.execute(
            "INSERT INTO checks (ts,phase,decision,reasons,temp_c,humidity,wind_ms,voltage,current)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (now, check["phase"], verdict, json.dumps(reasons), weather.get("temp_c"),
             weather.get("humidity"), weather.get("wind_ms"), power.get("voltage"),
             power.get("current")))
        cid = cur.lastrowid
        db.executemany(
            "INSERT INTO motor_results (check_id,motor,rms,peak_hz,mic_db,peer_dev,z,level,ratio,health,evidence)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(cid, m, r["rms"], r.get("peak_hz"), r.get("mic_db"), r["peer_dev"], r["z"],
              r["level"], r.get("ratio"), r.get("health"),
              json.dumps(r["evidence"]) if r.get("evidence") else None) for m, r in results.items()])
        db.executemany("INSERT INTO sensor_rms VALUES (?,?,?,?)",
                       [(cid, m, s, v) for m, r in results.items()
                        for s, v in r.get("sensors", {}).items()])
        db.commit()
    check["id"] = cid
    raw = msg.get("raw_bytes") or (len(motors) * config.RAW_BYTES_PER_MOTOR_S * config.TEST_SECONDS)
    with state_lock:
        state["latest"] = check
        pipe["decision_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        pipe["edge_payload_bytes"] = payload_bytes
        pipe["edge_raw_bytes"] = raw
    client.publish(f"{T}/status", json.dumps(
        {"decision": verdict, "reasons": reasons, "ts": now,
         "valid_until": check["valid_until"], "fc_text": decision.short_text(verdict, results, reasons),
         "arm_lock": bool(config.ARM_LOCK and verdict == "NOT READY")}), qos=1, retain=True)
    to_thingsboard(check)
    log.info("Check %d (%s): %s %s", cid, check["phase"], verdict, reasons)


# --------------------------------------------------------------- weather service
def flying_window(c, hourly, now):
    """Forecast for now, +1 h and +2 h and an estimated safe flying window.
    c = Open-Meteo 'current' block, hourly = its 'hourly' block (unix times).
    Safe = wind and gusts <= WIND_MAX_MS and temperature inside TEMP_MIN_C..TEMP_MAX_C.
    Hourly gusts are the maximum of the PRECEDING hour, so the window is conservative:
    it ends at the forecast hour before the first unsafe one. Advisory only."""
    lim = config.WIND_MAX_MS

    def point(t, temp, wind, gust):
        why = []
        if wind is not None and wind > lim:
            why.append(f"wind {wind:.1f} m/s")
        if gust is not None and gust > lim:
            why.append(f"gusts {gust:.1f} m/s")
        if temp is not None and not config.TEMP_MIN_C <= temp <= config.TEMP_MAX_C:
            why.append(f"temperature {temp:.0f} °C")
        return {"t": t, "temp_c": temp, "wind_ms": wind, "gust_ms": gust, "safe": not why, "why": why}

    pts = [point(t, *v) for t, *v in zip(hourly["time"], hourly["temperature_2m"],
                                         hourly["wind_speed_10m"], hourly["wind_gusts_10m"])]
    cur = point(now, c["temperature_2m"], c["wind_speed_10m"], c["wind_gusts_10m"])

    def at(target):                                    # forecast hour closest to the target time
        return min(pts, key=lambda p: abs(p["t"] - target)) if pts else None

    future = [p for p in pts if p["t"] > now]
    f = {"now": cur, "h1": at(now + 3600), "h2": at(now + 7200), "limit_ms": lim,
         "temp_limits": [config.TEMP_MIN_C, config.TEMP_MAX_C], "horizon_h": config.FORECAST_HOURS,
         "safe_now": cur["safe"], "whole_horizon": False, "safe_until": None, "next_safe": None, "reason": None, "ts": now}
    if cur["safe"]:
        bad = next((p for p in future if not p["safe"]), None)
        if bad:
            f["safe_until"] = max(now, bad["t"] - 3600)
            f["reason"] = f"{', '.join(bad['why'])} forecast at {time.strftime('%H:%M', time.localtime(bad['t']))}"
        else:
            f["safe_until"] = future[-1]["t"] if future else now   # safe for the whole horizon
            f["whole_horizon"] = True
    else:
        f["reason"] = ", ".join(cur["why"]) + " now"
        good = next((p for p in future if p["safe"]), None)
        f["next_safe"] = good["t"] if good else None
    f["safe_minutes"] = round((f["safe_until"] - now) / 60) if f["safe_until"] else 0
    return f


def weather_worker():
    """Wind from Open-Meteo every 10 minutes, plus the hourly forecast (temperature, wind,
    gusts) for the safe flying window. Temperature and humidity come from our DHT sensor."""
    http = requests.Session()
    http.mount("https://", WindowsCerts())
    while True:
        try:
            r = http.get("https://api.open-meteo.com/v1/forecast", timeout=10, params={
                "latitude": config.WEATHER_LAT, "longitude": config.WEATHER_LON, "wind_speed_unit": "ms",
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,wind_gusts_10m",
                "hourly": "temperature_2m,wind_speed_10m,wind_gusts_10m",
                "forecast_hours": config.FORECAST_HOURS, "timeformat": "unixtime"})
            r.raise_for_status()
            j = r.json()
            c = j["current"]
            try:
                fc = flying_window(c, j["hourly"], time.time())
            except (KeyError, TypeError, ValueError) as e:     # the forecast must never stop the wind data
                log.warning("Forecast not usable (%s)", type(e).__name__)
                fc = None
            with state_lock:
                state["weather"] = dict(state["weather"] or {}, wind_ms=c["wind_speed_10m"],
                                        gust_ms=c["wind_gusts_10m"], wind_ts=time.time(),
                                        api_temp_c=c["temperature_2m"], api_humidity=c["relative_humidity_2m"],
                                        forecast=fc)
                state["nodes"]["weather_api"] = {"state": "online", "ts": time.time()}
            time.sleep(config.WEATHER_EVERY_S)
        except (requests.RequestException, KeyError, ValueError) as e:
            log.warning("Weather service failed (%s)", type(e).__name__)
            with state_lock:
                state["nodes"]["weather_api"] = {"state": "offline", "ts": time.time()}
            time.sleep(60)


# ------------------------------------------------------- one-by-one motor check
run_lock = threading.Lock()
run_stop = threading.Event()
amps = []                                              # battery current samples, 2 per second
from_fc, from_node = queue.Queue(), queue.Queue()      # answers while a check is running


def motor_sequence(phase):
    """Spin motor 1, measure, stop; then 2, 3, 4. Then decide. The ESP32 (telem2.h)
    drives the Pixhawk and enforces the throttle limit, the battery limit and "only when disarmed"."""
    def step(text, motor=None):
        with state_lock:
            state["run"].update(active=True, step=text, error=None, motor=motor)

    def wait(q, seconds, what):
        end = time.time() + seconds
        while time.time() < end:
            if run_stop.is_set():
                raise RuntimeError("stopped by the user")
            try:
                return q.get(timeout=0.2)
            except queue.Empty:
                pass
        raise RuntimeError(what)

    def pause(seconds):
        if run_stop.wait(seconds):
            raise RuntimeError("stopped by the user")

    def measure():
        with state_lock:
            amps.clear()                                 # current during this measurement only
        client.publish(f"{T}/cmd/start", json.dumps({"phase": "bench"}), qos=1)
        r = wait(from_node, 8, "no answer from the ESP32")
        with state_lock:
            r["amps"] = round(statistics.fmean(amps), 3) if amps else None
            r["amps_n"] = len(amps)
        return r

    def keep(motor, r):                                  # every measurement, for the ML comparison
        with open("motor_runs.jsonl", "a") as f:
            f.write(json.dumps({"ts": round(time.time(), 1), "motor": motor, "pct": config.MOTOR_TEST_PCT,
                                "battery": (state["power"] or {}).get("voltage"), "result": r}) + "\n")

    motors, size, raw, error = {}, 0, 0, None
    try:
        step("Room noise, motors off")                   # "motor 0": sound and vibration before the test
        while not from_node.empty():
            from_node.get_nowait()
        keep("0", measure())
        for i, m in enumerate(config.ACTIVE_MOTORS, 1):
            step(f"Motor {m} is spinning ({i} of {len(config.ACTIVE_MOTORS)})", m)
            for q in (from_fc, from_node):
                while not q.empty():
                    q.get_nowait()
            t = time.time()
            client.publish(f"{T}/cmd/motor", json.dumps(
                {"motor": m, "pct": config.MOTOR_TEST_PCT, "secs": config.MOTOR_TEST_S}), qos=1)
            answer = wait(from_fc, 4, "no answer from the Pixhawk link")
            if not answer.get("ok"):
                raise RuntimeError(answer.get("error", "motor test refused"))
            pause(1.5)                                   # let the speed settle
            r = measure()
            size += r.pop("_bytes"); raw += r.get("raw_bytes", 0)
            own = r["motors"].get(m)
            if not own:
                raise RuntimeError(f"sensor {m} does not answer")
            keep(m, r)
            motors[m] = dict(own, sensors={s: v["rms"] for s, v in r["motors"].items()},
                             all=r["motors"], amps=r["amps"])
            pause(max(0, t + config.MOTOR_TEST_S + 3 - time.time()))   # fully stopped
        run_check({"phase": phase, "motors": motors, "raw_bytes": raw, "sequence": True}, size)
    except Exception as e:                               # any problem: stop the motors first
        error = str(e) if isinstance(e, RuntimeError) else type(e).__name__
        log.warning("Motor check stopped: %s", error)
    finally:
        client.publish(f"{T}/cmd/motor", json.dumps({"stop": True}), qos=1)
        with state_lock:
            state["run"].update(active=False, step="", error=error, motor=None)
        run_lock.release()


# ----------------------------------------------------------------------- MQTT
def on_connect(c, userdata, flags, reason_code, properties):
    log.info("MQTT connected: %s", reason_code)
    pipe["mqtt_connected"] = not reason_code.is_failure
    c.publish(f"{T}/node/fog/status", "online", qos=1, retain=True)
    c.subscribe([(f"{T}/node/+/status", 1), (f"{T}/motor_node/result", 1),
                 (f"{T}/motor_node/env", 0), (f"{T}/motor_node/vib", 0), (f"{T}/motor_node/live", 0), (f"{T}/weather_node/data", 0), (f"{T}/fc/power", 0),
                 (f"{T}/fc/motor", 1), (f"{T}/fc/arm", 1), (f"{T}/cmd/start", 1)])


def on_disconnect(c, userdata, flags, reason_code, properties):
    pipe["mqtt_connected"] = False


fc_seen = [0]                            # last message from the Pixhawk
bench_until = [0]                        # skip the next result until this time


def on_message(c, userdata, m):
    now = time.time()
    with state_lock:
        pipe["msgs"] += 1
        pipe["last_msg_ts"] = now
        pipe["msg_times"] = [t for t in pipe["msg_times"] if now - t < 60] + [now]
    try:
        if m.topic.endswith("/status") and "/node/" in m.topic:
            name = m.topic.split("/")[2]
            if name != "fog" and name not in config.EXPECTED_NODES:   # fc_bridge is only a spare
                return
            with state_lock:
                state["nodes"][name] = {"state": m.payload.decode().strip(), "ts": time.time()}
            return
        data = json.loads(m.payload)
        data["ts"] = time.time()
        if m.topic in (f"{T}/motor_node/env", f"{T}/weather_node/data"):   # DHT sensor / simulator
            with state_lock:
                state["weather"] = dict(state["weather"] or {}, **data)
            add_live(temp=data.get("temp_c"), hum=data.get("humidity"))
        elif m.topic == f"{T}/motor_node/vib":       # 3 per second: RMS of motors 1-4 (g) and sound
            add_live(vib=data["v"], mic=data.get("mic"))
        elif m.topic == f"{T}/motor_node/live":
            if "vib" not in data:
                add_live(mic=data.get("mic_db"))
        elif m.topic == f"{T}/fc/power":
            add_live(volt=data.get("voltage"), amp=data.get("current"))
            with state_lock:
                if data.get("current") is not None:
                    amps.append(data["current"])
                    del amps[:-60]
                if state["power"] and now - fc_seen[0] > 4:   # the Pixhawk was off: our arming block is gone
                    state["arm"] = None
                fc_seen[0] = now
                state["power"] = data
        elif m.topic == f"{T}/motor_node/result":
            if run_lock.locked():                # one step of motor_sequence
                from_node.put(dict(data, _bytes=len(m.payload)))
            # motor_run.py (raw bench tool): not a flight check
            elif bench_until[0] > time.time():
                bench_until[0] = 0
            elif config.MOTOR_SEQUENCE:
                log.info("Late sensor result ignored (the check was stopped)")
            else:
                run_check(data, len(m.payload))
        elif m.topic == f"{T}/fc/arm":
            with state_lock:
                state["arm"] = data
        elif m.topic == f"{T}/fc/motor":
            from_fc.put(data)
        elif m.topic == f"{T}/cmd/start" and not run_lock.locked():
            bench_until[0] = time.time() + 10 if data.get("phase") == "bench" else 0
    except Exception:  # a bad message must never stop the fog app
        log.exception("Bad message on %s", m.topic)


client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="skycheck-fog")
config.secure(client)                    # login (+ TLS when the broker is on another machine)
client.will_set(f"{T}/node/fog/status", "offline", qos=1, retain=True)
client.on_connect = on_connect
client.on_message = on_message
client.on_disconnect = on_disconnect

# ----------------------------------------------------------------------- HTTP
app = Flask(__name__, static_folder="static")
if not (config.DASH_PASS and config.DASH_SECRET):
    raise SystemExit("No dashboard password. Run: python broker/make_passwords.py")
app.secret_key = config.DASH_SECRET
app.config.update(SESSION_COOKIE_HTTPONLY=True,       # page scripts cannot read the cookie
                  SESSION_COOKIE_SAMESITE="Strict",   # other sites cannot use it (CSRF)
                  PERMANENT_SESSION_LIFETIME=8 * 3600)

LOGIN_PAGE = """<!doctype html><meta charset="utf-8"><title>SkyCheck login</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font:16px system-ui;background:#111417;color:#e8eaed;display:grid;place-items:center;height:100vh;margin:0}
form{background:#1c2024;border:1px solid #343a40;border-radius:10px;padding:28px;width:280px}
h1{font-size:22px;margin:0 0 18px}label{display:block;margin:12px 0 4px;color:#a9b0b7}
input{width:100%;box-sizing:border-box;padding:9px;border-radius:6px;border:1px solid #4a5158;background:#111417;color:inherit;font:inherit}
button{margin-top:18px;width:100%;padding:10px;border:0;border-radius:6px;background:#6ea3e8;color:#0d1216;font:600 16px system-ui;cursor:pointer}
p{color:#f26d6d;margin:12px 0 0}</style>
<form method="post"><h1>SkyCheck</h1>
<label for="u">User name</label><input id="u" name="user" autocomplete="username" required autofocus>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
<button>Log in</button>{% if error %}<p role="alert">{{ error }}</p>{% endif %}</form>"""


@app.before_request
def _need_login():
    """Every page and every API call needs a login, except the login page itself."""
    if request.endpoint == "login" or session.get("user"):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "login required"}), 401
    return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "GET" and session.get("user"):
        return redirect("/")
    if request.method == "POST":
        ok_user = hmac.compare_digest(request.form.get("user", "").encode(), config.DASH_USER.encode())
        ok_pass = hmac.compare_digest(request.form.get("password", "").encode(), config.DASH_PASS.encode())
        if ok_user and ok_pass:
            session.clear()
            session.permanent = True
            session["user"] = config.DASH_USER
            return redirect("/")
        time.sleep(1)                                  # slows down password guessing
        log.warning("Failed dashboard login from %s", request.remote_addr)
        error = "Wrong user name or password."
    return render_template_string(LOGIN_PAGE, error=error), 401 if error else 200


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login")


INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")


def page_version():
    return str(int(os.path.getmtime(INDEX)))


@app.get("/")
def index():
    with open(INDEX, encoding="utf-8") as f:
        page = f.read().replace("__PAGE_VERSION__", page_version())
    return page, {"Cache-Control": "no-store"}


@app.before_request
def _count_http():
    pipe["http_requests"] += 1


@app.get("/api/live")
def api_live():
    """New samples since the time the page already has."""
    since = request.args.get("since", 0, float)
    with live_lock:
        return jsonify({"now": time.time(), "samples": [s for s in live if s["t"] > since]})


@app.get("/api/latest")
def api_latest():
    # A tab left open from before an update would miss new buttons (STOP was missing on 11 Dec).
    # 401 sends the page to /login, which sends a logged-in user straight to the new page.
    if "Sec-Fetch-Mode" in request.headers and request.args.get("v") != page_version():
        with state_lock:
            busy = state.get("run", {}).get("active")
        if not busy:
            return jsonify({"error": "page updated"}), 401
    now = time.time()
    with state_lock:
        s = json.loads(json.dumps(state))
        p = json.loads(json.dumps(pipe))
    p["msgs_per_min"] = len([t for t in p.pop("msg_times") if now - t < 60])
    s["pipeline"] = p
    s["active_motors"] = config.ACTIVE_MOTORS
    latest = s["latest"]
    # an old READY or CAUTION does not count any more (fresh / expiring status)
    if latest and latest["decision"] != "NOT READY" and latest["valid_until"] < now:
        latest["reasons"] = [f"{latest['decision']} expired, run a new check"]
        latest["decision"] = "NOT READY"
    for n in s["nodes"].values():
        n["age_s"] = round(now - n["ts"], 1) if n["ts"] else None
    if s["weather"] and "ts" not in s["weather"]:
        s["weather"]["ts"] = 0                           # wind only, the DHT has not answered yet
    for k in ("weather", "power"):
        if s[k]:
            s[k]["age_s"] = round(now - s[k]["ts"], 1)
    s["now"] = now
    s["baseline"] = load_sensor_baseline() if config.MOTOR_SEQUENCE else load_baseline()
    s["limits"] = {"temp": [config.TEMP_MIN_C, config.TEMP_MAX_C],
                   "humidity_max": config.HUMIDITY_MAX, "wind_max": config.WIND_MAX_MS,
                   "vmin": (s["power"] or {}).get("cells", config.CELLS) * config.CELL_MIN_V,
                   "max_age_s": config.MAX_DATA_AGE_S}
    s["cloud"] = bool(config.TB_TOKEN)
    return jsonify(s)


@app.get("/api/history")
def api_history():
    n = min(int(request.args.get("n", 50)), 500)
    with db_lock:
        checks = [dict(r) for r in db.execute(
            "SELECT * FROM checks ORDER BY id DESC LIMIT ?", (n,))]
        for c in checks:
            c["reasons"] = json.loads(c["reasons"])
            c["motors"] = {r["motor"]: dict(r) for r in db.execute(
                "SELECT * FROM motor_results WHERE check_id=?", (c["id"],))}
    return jsonify(checks[::-1])


def _summary(values):
    if not values:
        return None
    return {"n": len(values), "mean": round(statistics.fmean(values), 3),
            "std": round(statistics.stdev(values), 3) if len(values) > 1 else 0.0,
            "min": round(min(values), 3), "max": round(max(values), 3),
            "median": round(statistics.median(values), 3)}


@app.get("/api/stats")
def api_stats():
    with db_lock:
        checks = db.execute("SELECT decision, phase FROM checks").fetchall()
        rows = db.execute("SELECT m.motor, m.rms, m.peak_hz, c.phase FROM motor_results m"
                          " JOIN checks c ON c.id = m.check_id"
                          # checks made before the one-by-one test are not comparable
                          + (" WHERE m.check_id IN (SELECT check_id FROM sensor_rms)"
                             if config.MOTOR_SEQUENCE else "")).fetchall()
    total = len(checks)
    ready = sum(1 for c in checks if c["decision"] == "READY")
    motors = {}
    for mtr in sorted({r["motor"] for r in rows}):
        mr = [r for r in rows if r["motor"] == mtr]
        motors[mtr] = {
            "rms": _summary([r["rms"] for r in mr]),
            "peak_hz": _summary([r["peak_hz"] for r in mr if r["peak_hz"] is not None]),
            "rms_pre": _summary([r["rms"] for r in mr if r["phase"] == "pre"]),
            "rms_post": _summary([r["rms"] for r in mr if r["phase"] == "post"]),
        }
    return jsonify({"checks": total, "ready": ready,
                    "pass_rate": round(ready / total, 3) if total else None,
                    "pre": sum(1 for c in checks if c["phase"] == "pre"),
                    "post": sum(1 for c in checks if c["phase"] == "post"),
                    "motors": motors})


@app.post("/api/start")
def api_start():
    phase = (request.get_json(silent=True) or {}).get("phase", "pre")
    if phase not in ("pre", "post"):
        return jsonify({"error": "phase must be pre or post"}), 400
    if config.MOTOR_SEQUENCE:
        if not (request.get_json(silent=True) or {}).get("confirm"):
            return jsonify({"error": "motors will spin: confirm first"}), 400
        with state_lock:
            power, node = state["power"], state["nodes"].get("motor_node", {})
            problem = ("No battery data: connect the battery, and TELEM2 to the ESP32"
                       if not power or time.time() - power["ts"] > 5 else
                       "The ESP32 is offline" if node.get("state") != "online" else None)
        if problem:
            return jsonify({"error": problem}), 409
        if not run_lock.acquire(blocking=False):
            return jsonify({"error": "a check is already running"}), 409
        run_stop.clear()
        threading.Thread(target=motor_sequence, args=(phase,), daemon=True).start()
        return jsonify({"ok": True, "phase": phase})
    client.publish(f"{T}/cmd/start", json.dumps({"phase": phase, "ts": time.time()}), qos=1)
    return jsonify({"ok": True, "phase": phase})


@app.post("/api/unlock")
def api_unlock():
    """Remove our arming block (the pilot decides)."""
    client.publish(f"{T}/cmd/arm", json.dumps({"unlock": True}), qos=1)
    log.warning("Arming block removed by hand")
    return jsonify({"ok": True})


@app.post("/api/stop")
def api_stop():
    run_stop.set()
    client.publish(f"{T}/cmd/motor", json.dumps({"stop": True}), qos=1)
    return jsonify({"ok": True})


@app.post("/api/baseline")
def api_baseline():
    """Use the last N READY checks as the healthy baseline of each motor."""
    n = config.BASELINE_MIN_CHECKS
    if config.MOTOR_SEQUENCE:
        return sequence_baseline(n)
    with db_lock:
        ids = [r["id"] for r in db.execute(
            "SELECT id FROM checks WHERE decision='READY' ORDER BY id DESC LIMIT ?", (n,))]
        if len(ids) < n:
            return jsonify({"error": f"need {n} READY checks, have {len(ids)}"}), 400
        q = ",".join("?" * len(ids))
        rows = db.execute(f"SELECT motor, rms FROM motor_results WHERE check_id IN ({q})",
                          ids).fetchall()
        saved = {}
        for mtr in sorted({r["motor"] for r in rows}):
            v = [r["rms"] for r in rows if r["motor"] == mtr]
            mean, std = statistics.fmean(v), statistics.stdev(v)
            db.execute("INSERT OR REPLACE INTO baseline VALUES (?,?,?,?,?)",
                       (mtr, mean, std, len(v), time.time()))
            saved[mtr] = {"mean": round(mean, 3), "std": round(std, 3)}
        db.commit()
    return jsonify({"ok": True, "baseline": saved})


def sequence_baseline(n):
    """Mean of the last n one-by-one checks. The user confirms that all motors are healthy."""
    with db_lock:
        ids = [r[0] for r in db.execute(
            "SELECT check_id FROM sensor_rms GROUP BY check_id ORDER BY check_id DESC LIMIT ?", (n,))]
        if len(ids) < n:
            return jsonify({"error": f"need {n} checks, have {len(ids)}"}), 400
        q = ",".join("?" * n)
        if db.execute(f"SELECT COUNT(*) FROM motor_results WHERE check_id IN ({q})"
                      " AND level IN ('N','M','C','D')", ids).fetchone()[0]:
            return jsonify({"error": f"one of the last {n} checks has a bad motor"}), 400
        db.execute("INSERT OR REPLACE INTO sensor_baseline SELECT motor, sensor, AVG(rms), COUNT(*), ?"
                   f" FROM sensor_rms WHERE check_id IN ({q}) GROUP BY motor, sensor",
                   (time.time(), *ids))
        db.commit()
    return jsonify({"ok": True, "baseline": load_sensor_baseline()})


@app.delete("/api/baseline")
def api_baseline_clear():
    with db_lock:
        db.execute("DELETE FROM baseline")
        db.execute("DELETE FROM sensor_baseline")
        db.commit()
    return jsonify({"ok": True})


if __name__ == "__main__":
    logging.getLogger("werkzeug").addFilter(lambda r: "/api/live" not in r.getMessage())
    if config.TB_TOKEN:
        threading.Thread(target=tb_worker, daemon=True).start()
    if config.MOTOR_SEQUENCE:
        threading.Thread(target=weather_worker, daemon=True).start()
    client.connect_async(config.MQTT_HOST, config.MQTT_PORT, keepalive=30)
    client.loop_start()
    app.run(host=config.HTTP_HOST, port=config.HTTP_PORT, threaded=True)

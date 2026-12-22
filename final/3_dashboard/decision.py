"""SkyCheck decision logic (Method A: rules + own baseline + peer comparison).

Kept separate from the web/MQTT code so the team can swap in Method B (light ML)
later without touching the dashboard.

References
- Peer comparison of motors and vibration features: Ghalamchi & Mueller,
  "Real-time vibration-based propeller fault diagnosis for multicopters",
  UC Berkeley HiPeR Lab, 2019.
- Four severity zones (A-D): idea from ISO 20816-3 evaluation zones.
- 3-sigma limits on a baseline: NIST/SEMATECH e-Handbook of Statistical
  Methods, section 6.3 (Shewhart control charts).
- Fail-safe on missing/old data and expiring READY: SkyCheck design v2.
"""
from statistics import median
import time

import config
import health

LEVELS = "ABCD"
LEVEL_NEW = "U"        # no healthy baseline yet, so it cannot be judged
LEVEL_OFF = "N"        # not running: only sensor noise, so nothing to judge
LEVEL_MOVED = "M"      # the drone was pushed during the measurement: repeat, do not judge
LEVEL_TEXT = {"U": "No baseline", "M": "Moved, repeat", "N": "Not running", "A": "Good", "B": "Watch", "C": "Warning", "D": "Fault"}


def _level(value, cuts):
    for i, cut in enumerate(cuts):
        if value < cut:
            return LEVELS[i]
    return LEVELS[len(cuts)]


def _worse(a, b):
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def sequence_health(motors, baseline, profile=None):
    """Motors spun one at a time.
    motors:   {"4": {"rms":.., "sensors": {"1": rms, "2": rms, ...}}, ...}
    baseline: {"4": {"1": mean rms, "2": ...}, ...} from healthy runs of the same test."""
    out = {}
    for m, f in motors.items():
        r = dict(f, peer_dev=None, z=None, ratio=None, at=None)
        base = baseline.get(m)
        if f["rms"] < config.MIN_RUN_RMS:
            r["level"] = LEVEL_OFF
        elif not base or set(base) != set(f["sensors"]):
            r["level"] = LEVEL_NEW
        else:
            rise = {s: f["sensors"][s] / base[s] for s in base}
            r["at"] = max(rise, key=rise.get)
            r["ratio"] = round(rise[r["at"]], 2)
            r["ratios"] = {s: round(v, 2) for s, v in rise.items()}
            r["level"] = _level(r["ratio"], config.RATIO_LEVELS)     # replaced by the score below
            if rise[m] < config.RATIO_LOW:
                r["level"] = _worse(r["level"], "C")
                r["low"] = round(rise[m], 2)
        out[m] = r
    health.score(out, profile)                           # all the evidence together (health.py)
    for r in out.values():
        r.pop("all", None)                               # raw features are not stored again
        if r.get("low") is not None and r["level"] in LEVELS:
            r["level"] = _worse(r["level"], "C")
    return out


def motor_health(motors, baseline):
    """motors: {"1": {"rms":..,"peak_hz":..,"mic_db":..}, ...}
    baseline: {"1": {"mean":..,"std":..}, ...} (may be empty)
    returns {"1": {..features.., "peer_dev":.., "z":.., "level":"A".."D"}}"""
    motors = {m: f for m, f in motors.items() if m in config.ACTIVE_MOTORS}
    out = {}
    for m, f in motors.items():
        if f["rms"] < config.MIN_RUN_RMS:
            out[m] = dict(f, peer_dev=0.0, z=None, level=LEVEL_OFF)
            continue
        others = [o["rms"] for k, o in motors.items()
                  if k != m and o["rms"] >= config.MIN_RUN_RMS]
        ref = median(others) if others else f["rms"]
        # Only vibration ABOVE the others counts: a damaged or unbalanced prop
        # raises vibration (Ghalamchi & Mueller 2019). This also stops the healthy
        # motor being flagged when only 2 motors are tested (2 rear ESCs out).
        peer_dev = max(0.0, (f["rms"] - ref) / ref) if ref > 0 else 0.0
        level = _level(peer_dev, config.PEER_LEVELS)
        z = None
        b = baseline.get(m)
        if b and b["std"] > 0:
            z = (f["rms"] - b["mean"]) / b["std"]
            level = _worse(level, _level(abs(z), config.Z_LEVELS))
        out[m] = dict(f, peer_dev=round(peer_dev, 3),
                      z=None if z is None else round(z, 2), level=level)
    return out


def why_text(r):
    """The evidence behind a motor's level, strongest first."""
    if r.get("ratio") is None:
        return ""
    say = {"vibration": f"{r['ratio']:.1f} times its healthy vibration, at sensor {r['at']}",
           "sound": "louder than normal", "current": "unusual current", "pattern": "unusual vibration pattern"}
    ev = sorted((r.get("evidence") or {"vibration": 1}).items(), key=lambda x: -x[1])
    txt = [say[k] for k, v in ev if v >= 0.3] or [say["vibration"]]
    if r.get("lonely"):
        txt.append("only one sensor sees it, check that sensor")
    if r.get("health") is not None:
        txt.insert(0, f"health {r['health']}%")
    return " (" + "; ".join(txt) + ")"


def decide(motor_results, weather, power, nodes, now=None):
    """Return (decision, reasons). decision is 'READY', 'CAUTION' or 'NOT READY'.
    reasons: things that block the flight. cautions: the user should look before flying."""
    now = now or time.time()
    reasons, cautions = [], []

    # 1. every node must be online (MQTT Last Will turns a node 'offline')
    for node, st in nodes.items():
        if st.get("state") != "online":
            reasons.append(f"Node '{node}' is offline")

    # 2. motors
    missing = [m for m in config.ACTIVE_MOTORS if m not in (motor_results or {})]
    if not motor_results or missing:
        reasons.append("Motor data missing: " + ", ".join(missing or config.ACTIVE_MOTORS))
    else:
        bad = LEVELS.index(config.NOT_READY_LEVEL)
        off = [m for m, r in sorted(motor_results.items()) if r["level"] == LEVEL_OFF]
        if off:
            reasons.append("Motors not running during the check: " + ", ".join(off))
        for m, r in sorted(motor_results.items()):
            if r["level"] == LEVEL_NEW:
                reasons.append(f"Motor {m}: no healthy baseline saved")
            elif r["level"] == LEVEL_MOVED:
                reasons.append(f"The drone moved while motor {m} was tested: do not touch it, run the check again")
            elif r["level"] == config.CAUTION_LEVEL:
                cautions.append(f"Motor {m}: {LEVEL_TEXT[r['level']]}" + why_text(r))
            elif r["level"] != LEVEL_OFF and LEVELS.index(r["level"]) >= bad:
                if r.get("low") is not None:
                    why = f"only {r['low']} times its healthy vibration"
                elif r.get("ratio") is not None:
                    why = why_text(r)[2:-1]
                else:
                    why = f"{r['peer_dev']*100:.0f}% above the other motors"
                if r.get("z") is not None:
                    why += f", z={r['z']} vs own baseline"
                reasons.append(f"Motor {m}: {LEVEL_TEXT[r['level']]} ({why})")

    # the microphone is only supporting evidence, so a dead one is a caution, not a block
    mics = [r.get("mic_db") for r in (motor_results or {}).values()]
    if mics and any(v is None or v > config.MIC_MAX_DB for v in mics):
        cautions.append("Microphone gives no usable sound, check its wires")

    # 3. weather (fresh and inside limits)
    if not weather or now - weather.get("ts", 0) > config.MAX_DATA_AGE_S:
        reasons.append("Weather data missing or old")
    else:
        t, h = weather.get("temp_c"), weather.get("humidity")
        if t is not None and not (config.TEMP_MIN_C <= t <= config.TEMP_MAX_C):
            reasons.append(f"Temperature {t:.1f} C outside {config.TEMP_MIN_C}-{config.TEMP_MAX_C} C")
        if h is not None and h > config.HUMIDITY_MAX:
            reasons.append(f"Humidity {h:.0f}% above {config.HUMIDITY_MAX:.0f}%")
        w = weather.get("wind_ms")
        if w is None or now - weather.get("wind_ts", weather.get("ts", 0)) > config.WIND_MAX_AGE_S:
            reasons.append("Wind data missing or old")
        elif w > config.WIND_MAX_MS:
            reasons.append(f"Wind {w:.1f} m/s above {config.WIND_MAX_MS} m/s")
        elif (weather.get("gust_ms") or 0) > config.WIND_MAX_MS:
            cautions.append(f"Wind gusts {weather['gust_ms']:.1f} m/s above {config.WIND_MAX_MS} m/s (forecast for the area)")

    # 4. battery
    if not power or now - power.get("ts", 0) > config.MAX_DATA_AGE_S:
        reasons.append("Battery data missing or old")
    else:
        vmin = power.get("cells", config.CELLS) * config.CELL_MIN_V   # 3S or 4S pack
        if power.get("voltage", 0) < vmin:
            reasons.append(f"Battery {power['voltage']:.2f} V below {vmin:.1f} V")

    if reasons:
        return "NOT READY", reasons + cautions
    return ("CAUTION", cautions) if cautions else ("READY", [])


def short_text(verdict, motors, reasons):
    """At most 50 plain characters for the Mission Planner message list."""
    bad = [f"M{m} {LEVEL_TEXT[r['level']].split(',')[0]}" for m, r in sorted(motors.items()) if r["level"] != "A"]
    why = ", ".join(bad) or (reasons[0] if reasons else "")
    text = f"SkyCheck {verdict}" + (f": {why}" if why else "")
    return "".join(c for c in text if c.isascii() and c.isprintable() and c not in '"\\')[:50]

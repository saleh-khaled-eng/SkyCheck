"""One health score per motor from ALL the evidence, instead of one hard limit on one reading.

Every source gives an evidence value e between 0 (looks healthy) and 1 (clearly faulty):
  vibration   largest rise over the healthy value, over the 4 MPUs, if a second MPU agrees
  pattern     Isolation Forest, trained only on our healthy runs (RMS of 4 MPUs, 5 bands, current)
  sound       motor louder than the other three motors of the SAME check (the absolute level
              moves about 8 dB between sessions, so it is never compared with another session)
  current     battery current away from the healthy value of this motor

They are joined like independent alarms (noisy-OR):  health = 100 * product(1 - weight * e)
so two weak signs together weigh more than one. The weights are our engineering choice: how far
a source may pull the score down ALONE. Only vibration, which we tested with real faults, can
reach "Fault" alone; sound, current and pattern alone can give at most "Watch".
The score is an index, not a probability: we do not have enough faults to calibrate one.
"""
import csv, json, math, os

import numpy as np

WEIGHT = {"vibration": 1.0, "current": 0.45, "sound": 0.4, "pattern": 0.3}
LEVELS = [(70, "A"), (40, "B"), (20, "C"), (-1, "D")]       # same borders as 1.3 / 1.6 / 2.0 times
HERE = os.path.dirname(os.path.abspath(__file__))


def ramp(x, xs, ys):
    return float(np.interp(x, xs, ys))


def features(motors, motor, amps):
    own = motors[motor]
    return [math.log(max(motors[s]["rms"], 1e-4)) for s in "1234"] \
        + [math.log(max(v, 1e-4)) for v in own["bands"]] + [math.log(max(amps, 1e-3))]


class Profile:
    """What healthy looks like, learned from the series whose label starts with 'healthy'."""

    def __init__(self, rows):
        from sklearn.ensemble import IsolationForest
        self.mean, self.amps, self.sound, self.n = {}, {}, {}, 0
        X = {m: [] for m in "1234"}; mic = {m: [] for m in "1234"}
        check = {}
        for r in rows:                                           # motors "1".."4" of one check in order
            m, q = r["motor"], r["result"]
            if m == "0":
                check = {}
                continue
            if q.get("amps"):
                X[m].append(features(q["motors"], m, q["amps"]))
            check[m] = q["motors"]["1"]["mic_db"]
            if len(check) == 4 and all(v is not None and v < -25 for v in check.values()):
                for k, v in relative_sound(check).items():
                    mic[k].append(v)
        Z = []
        for m in "1234":
            x = np.array(X[m]); self.mean[m] = x.mean(axis=0); Z.append(x - self.mean[m])
            self.amps[m] = math.exp(self.mean[m][-1]); self.n += len(x)
            self.sound[m] = float(np.mean(mic[m])) if len(mic[m]) >= 5 else None
        Z = np.vstack(Z)
        self.forest = IsolationForest(n_estimators=200, random_state=0).fit(Z)
        s = self.forest.score_samples(Z)
        self.low, self.worst = float(np.quantile(s, 0.02)), -0.75     # -0.75: far outside

    def pattern(self, x, m):
        s = float(self.forest.score_samples([np.array(x) - self.mean[m]])[0])
        return ramp(-s, [-self.low, -self.worst], [0, 1])


def relative_sound(levels):
    return {m: v - np.mean([levels[k] for k in levels if k != m]) for m, v in levels.items()}


def moved(mpus):
    """Was the drone pushed or moved during the measurement? A push is slow (6-30 Hz) and all 4 MPUs
    feel it; tape or imbalance acts at the rotation speed (30-70 Hz). Smallest slow / rotation ratio of
    the 4 MPUs: 0.38 in the one check where the drone was pushed, at most 0.24 in all other runs."""
    b = [m.get("bands") for m in mpus.values()]
    return len(b) == 4 and all(b) and min(x[0] / max(x[1], 1e-4) for x in b) > 0.3


def score(motors, profile):
    """motors: {"1": {"ratio", "ratios": {"1":..}, "all": {..4 MPUs..}, "amps", "mic_db"}}.
    Adds health (0-100), level and the evidence list to each motor that can be judged."""
    levels = {m: r.get("mic_db") for m, r in motors.items()}
    loud = relative_sound(levels) if len(levels) == 4 and all(
        v is not None and v < -25 for v in levels.values()) else {}
    for m, r in motors.items():
        if not r.get("ratios"):
            continue
        a, b = sorted(r["ratios"].values(), reverse=True)[:2]
        e = {"vibration": ramp(a, [1.1, 1.3, 1.6, 2.0, 3.0], [0, .3, .6, .8, 1])}
        r["lonely"] = a >= 1.6 and b < 1.15                      # only one MPU sees it: the sensor?
        if r["lonely"]:
            e["vibration"] = min(e["vibration"], 0.5)
        if profile and r.get("amps"):
            e["current"] = ramp(abs(r["amps"] / profile.amps[m] - 1), [0.05, 0.25], [0, 1])
            if r.get("all"):
                e["pattern"] = profile.pattern(features(r["all"], m, r["amps"]), m)
        if profile and m in loud and profile.sound[m] is not None:
            e["sound"] = ramp(loud[m] - profile.sound[m], [3, 10], [0, 1])
        h = 100.0
        for k, v in e.items():
            h *= 1 - WEIGHT[k] * v
        r["health"] = round(h)
        r["evidence"] = {k: round(v, 2) for k, v in e.items()}
        r["level"] = next(l for cut, l in LEVELS if h >= cut - 1e-6)
        if e["vibration"] >= 0.3 and r.get("all") and moved(r["all"]):
            r["level"], r["health"] = "M", None                  # cannot be judged: repeat the check
    return motors


def recorded(runs=HERE + "/motor_runs.jsonl", labels=HERE + "/motor_labels.csv"):
    """All recorded measurements, each with its series label (None = not labelled)."""
    series = [(r[0], float(r[1]), float(r[2])) for r in csv.reader(open(labels))]
    out = []
    for line in open(runs):
        r = json.loads(line)
        r["series"] = next((l for l, a, b in series if a <= r["ts"] <= b), None)
        out.append(r)
    return out


def load_profile():
    rows = [r for r in recorded() if (r["series"] or "").startswith("healthy")]
    return Profile(rows) if len(rows) >= 50 else None


if __name__ == "__main__":
    # Replay: learn from the first healthy series only, then judge every later run.
    rows = recorded()
    P = Profile([r for r in rows if r["series"] == "healthy"])
    late = [r for r in rows if r["series"] == "healthy_mic"]
    sound = Profile([r for r in late])                           # the first series had no good sound
    P.sound = sound.sound
    base = {m: {s: math.exp(P.mean[m][i]) for i, s in enumerate("1234")} for m in "1234"}
    res, check = {}, {}
    for r in rows:
        if r["motor"] == "0":
            check = {}
            continue
        if r["series"] in (None, "healthy"):
            continue
        q, m = r["result"], r["motor"]
        check[m] = dict(ratios={s: q["motors"][s]["rms"] / base[m][s] for s in "1234"}, all=q["motors"],
                        amps=q["amps"], mic_db=q["motors"][m]["mic_db"])
        if r.get("solo") or len(check) == 4:
            for k, v in score(check, P).items():
                res.setdefault((r["series"], k), []).append((v["health"], v["level"], v["evidence"]))
            check = {}
    for k, v in sorted(res.items()):
        h = [x[0] for x in v]
        print(f"{k[0]:15} M{k[1]} n={len(v):2} health {min(h)}-{max(h)}  levels {''.join(x[1] for x in v)}  e.g. {v[-1][2]}")

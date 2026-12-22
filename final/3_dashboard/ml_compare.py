"""Compare fault detectors on our own recorded runs (motor_runs.jsonl + motor_labels.csv).

    python ml_compare.py                 all labelled series
    python ml_compare.py --no-sound      leave the microphone out
    python ml_compare.py --unseen        train on the morning data, test on conditions never seen:
                                         a smaller tape, a wire on another motor, another table

One sample = one motor spinning for 4 s. Features are the logarithm of (value / healthy value of
the same motor), so 0 = normal for every motor:
  4 x RMS (all four MPUs), 5 x band RMS of the motor's own MPU, 4 x sound band, 1 x current.
The healthy values come only from the training part of each split. A full run (4 motors) is
always completely in the training part or completely in the test part, so a run never helps to
recognise itself. Isolation Forest and the ratio rule see healthy samples only.
"""
import csv, json, math, re, sys
from collections import defaultdict

import numpy as np
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.neighbors import KNeighborsClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

import config


def load(runs="motor_runs.jsonl", labels="motor_labels.csv", sound=True):
    """label 'tape_..._m3' = motor 3 is faulty in that series, the other motors are healthy."""
    series = [(r[0], float(r[1]), float(r[2])) for r in csv.reader(open(labels))]
    out, run = [], 0
    for line in open(runs):
        row = json.loads(line)
        if row["motor"] == "0":
            run += 1
            continue
        run += bool(row.get("solo"))                     # one motor alone: every spin is its own run
        lab = next((l for l, a, b in series if a <= row["ts"] <= b), None)
        r, m = row["result"], row["motor"]
        own = r["motors"][m]
        mic = own["mic_db"]
        if lab is None or not r.get("amps") or len(r["motors"]) < 4:
            continue
        if sound and (mic is None or mic > config.MIC_MAX_DB or None in r["mic_bands"]):
            continue
        x = [math.log(r["motors"][s]["rms"]) for s in "1234"] + [math.log(max(v, 1e-4)) for v in own["bands"]]
        if sound:
            x += [v / 20 * math.log(10) for v in r["mic_bands"]]
        x.append(math.log(r["amps"]))
        hit = re.search(r"_m(\d)$", lab)
        out.append((x, int(bool(hit) and hit.group(1) == m), m, run, lab))
    return out


def unseen():
    """The harder and fairer question: what happens with a fault or a surface that was not in training?
    In the wire check only motor 2 is used: the wire also raised the sensors during motors 3 and 4,
    so those samples are neither healthy nor faulty."""
    S = load(sound=False)
    train = [s for s in S if s[4] in ("healthy", "healthy_mic", "tape_small_m1")]
    tests = {"tiny tape on motor 1 (smaller than trained)": [s for s in S if s[4].startswith("tape_tiny") and s[1]],
             "wire pressing on motor 2 (new fault, new motor)": [s for s in S if s[4].startswith("wire_on") and s[1]],
             "healthy motors 2-4 beside the tiny tape": [s for s in S if s[4].startswith("tape_tiny") and not s[1]],
             "healthy drone on another table": [s for s in S if s[4] == "table2_healthy"]}
    X = np.array([s[0] for s in train]); y = np.array([s[1] for s in train]); m = np.array([s[2] for s in train])
    mean = {k: X[(m == k) & (y == 0)].mean(axis=0) for k in "1234"}
    rel = lambda S: np.array([np.array(s[0]) - mean[s[2]] for s in S])
    Z = rel(train)
    print(f"training: {sum(y == 0)} healthy, {sum(y)} faulty (all small tape on motor 1)")
    rows = []
    for n, d in detectors().items():
        if d is not None:
            d.fit(Z[y == 0]) if n == "Isolation Forest" else d.fit(Z, y)
        row = [n]
        for T in tests.values():
            z = rel(T)
            p = z[:, :4].max(axis=1) >= math.log(config.RATIO_LEVELS[0]) if d is None else \
                d.predict(z) == (-1 if n == "Isolation Forest" else 1)
            row.append((int(p.sum()), len(T)))
        rows.append(row)
    for i, t in enumerate(tests):
        print(f"\n{t}: flagged as faulty")
        for r in rows:
            print(f"  {r[0]:22}{r[i + 1][0]} / {r[i + 1][1]}")
    return tests, rows


def relative(X, y, m, train):
    """Subtract each motor's healthy training mean (log scale, so this is a ratio)."""
    Z = X.copy()
    for k in set(m):
        ref = train & (m == k) & (y == 0)
        Z[m == k] -= X[ref].mean(axis=0)
    return Z


def detectors():
    return {
        "Ratio rule (1.3 x)": None,
        "Isolation Forest": IsolationForest(n_estimators=300, contamination=0.02, random_state=0),
        "Random Forest": RandomForestClassifier(300, class_weight="balanced", random_state=0),
        "SVM (RBF)": make_pipeline(StandardScaler(), SVC(class_weight="balanced")),
        "kNN (k=3)": make_pipeline(StandardScaler(), KNeighborsClassifier(3)),
    }


def compare(S, folds=5, repeats=5):
    X = np.array([s[0] for s in S]); y = np.array([s[1] for s in S])
    m = np.array([s[2] for s in S]); g = np.array([s[3] for s in S])
    print(f"{len(y)} samples from {len(set(g))} runs: {sum(y == 0)} healthy, {sum(y)} faulty")
    res = defaultdict(list)
    for rep in range(repeats):
        pred = {n: np.zeros(len(y), int) for n in detectors()}
        for tr, te in StratifiedGroupKFold(folds, shuffle=True, random_state=rep).split(X, y, g):
            t = np.zeros(len(y), bool); t[tr] = True
            Z = relative(X, y, m, t); ok = t & (y == 0)
            for n, d in detectors().items():
                if d is None:
                    pred[n][te] = Z[te, :4].max(axis=1) >= math.log(config.RATIO_LEVELS[0])
                elif n == "Isolation Forest":
                    pred[n][te] = d.fit(Z[ok]).predict(Z[te]) == -1
                else:
                    pred[n][te] = d.fit(Z[t], y[t]).predict(Z[te])
        for n, p in pred.items():
            res[n].append((sum(p[y == 1]), sum(p[y == 0])))
    print(f"mean of {repeats} repeats of {folds}-fold cross-validation, split by run")
    print(f"{'method':22}{'faults found':>16}{'false alarms':>16}")
    for n, v in res.items():
        a = np.mean(v, axis=0)
        print(f"{n:22}{a[0]:9.1f} / {sum(y)}{a[1]:11.1f} / {sum(y == 0)}")


if __name__ == "__main__":
    if "--unseen" in sys.argv:
        unseen()
        sys.exit()
    S = [s for s in load(sound="--no-sound" not in sys.argv) if s[4].startswith(("healthy", "tape"))]
    if not any(s[1] for s in S):
        sys.exit(f"{len(S)} healthy samples, no faulty series yet")
    compare(S)

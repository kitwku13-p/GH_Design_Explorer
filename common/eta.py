"""Generation time estimate from earlier runs (no Rhino dependency, testable in CPython).

Most of a model's time is the Grasshopper solve, and the solve time depends on the parameter
values (e.g. more columns -> slower). From the params.json records of every project made with
the same GH file:

  per model = predicted solve (ridge regression on the varied sliders' values) + capture overhead

Records are matched by the definition fingerprint (gh_params.fingerprint: components + wires)
when there are enough of them, so editing the definition starts a fresh history; otherwise all
records of the same file are used and the running correction below adapts to the change.

RunEta then scales the remaining plan by actual / predicted of the models done so far
(PC load, Rhino state, an edited definition), shrunk towards 1 while few models are done.
"""
import glob
import json
import os
import statistics

MIN_SAME = 10      # records of the same definition needed before the file-wide history is dropped
RIDGE = 1.0        # regularisation of the standardised fit (keeps a few noisy samples from swinging it)
PRIOR = 3          # pseudo-models of "the prediction is right" in the running correction


def load_history(root, doc_name):
    """Timing records of every project in `root` made with the GH file `doc_name` (base name)."""
    out = []
    for p in glob.glob(os.path.join(glob.escape(root), "*", "images", "*", "params.json")):
        try:
            with open(p, "r", encoding="utf-8") as f:
                r = json.load(f)
        except (OSError, ValueError):
            continue
        if r.get("solve_sec") is None or r.get("total_sec") is None:
            continue
        if os.path.basename(r.get("gh_document") or "") != doc_name:
            continue
        out.append({"fp": r.get("gh_fingerprint"), "solve": float(r["solve_sec"]), "total": float(r["total_sec"]),
                    "x": {s["guid"]: float(s["value"]) for s in r.get("sliders") or [] if "guid" in s}})
    return out


def _solve(a, b):
    """Gaussian elimination with partial pivoting: a x = b (a small and well conditioned by the ridge)."""
    n = len(b)
    m = [list(row) + [v] for row, v in zip(a, b)]
    for c in range(n):
        p = max(range(c, n), key=lambda i: abs(m[i][c]))
        m[c], m[p] = m[p], m[c]
        for i in range(n):
            if i != c:
                f = m[i][c] / m[c][c]
                m[i] = [x - f * y for x, y in zip(m[i], m[c])]
    return [m[i][n] / m[i][i] for i in range(n)]


class Estimator:
    """Predicted seconds per model from the varied sliders' values ({guid: value})."""

    def __init__(self, history, fingerprint, guids):
        same = [h for h in history if fingerprint and h["fp"] == fingerprint]
        pool = same if len(same) >= MIN_SAME else history
        if not pool:
            raise ValueError("no history")
        self.n = len(pool)
        self.same_definition = pool is same
        self.overhead = statistics.median(h["total"] - h["solve"] for h in pool)
        ys = [h["solve"] for h in pool]
        self.mean, self.lo, self.hi = statistics.mean(ys), min(ys), max(ys)
        # features: varied sliders that every record has and that actually varied in the history
        feats = []
        for g in guids:
            vals = [h["x"].get(g) for h in pool]
            if None not in vals and len(set(vals)) > 1:
                feats.append((g, statistics.mean(vals), statistics.pstdev(vals)))
        self.feats, self.w = [], []
        if feats and self.n >= 3 * (len(feats) + 1):
            z = [[(h["x"][g] - mu) / sd for g, mu, sd in feats] for h in pool]
            k = len(feats)
            a = [[sum(r[i] * r[j] for r in z) + (RIDGE if i == j else 0) for j in range(k)] for i in range(k)]
            b = [sum(r[i] * (y - self.mean) for r, y in zip(z, ys)) for i in range(k)]
            self.feats, self.w = feats, _solve(a, b)

    def predict(self, values):
        solve = self.mean + sum(w * (values.get(g, mu) - mu) / sd for (g, mu, sd), w in zip(self.feats, self.w))
        # a linear fit extrapolates without bound: stay near what this definition has ever taken
        return min(max(solve, 0.5 * self.lo), 2.0 * self.hi) + self.overhead

    def basis(self):
        return "%s過去 %d モデル%s" % ("同じ定義の" if self.same_definition else "同じ GH ファイルの",
                                      self.n, "・パラメータ補正あり" if self.feats else "")


class RunEta:
    """Remaining time of one run: per-model predictions, corrected by the models done so far."""

    def __init__(self, predictions):
        self.pred = list(predictions)
        self.actual = self.expected = 0.0

    def done(self, i, seconds):
        """Model i finished in `seconds` (None for a skipped / failed one: not a timing sample)."""
        if seconds is not None:
            self.actual += seconds
            self.expected += self.pred[i]

    def ratio(self):
        m = PRIOR * statistics.mean(self.pred) if self.pred else 0
        return (self.actual + m) / (self.expected + m) if self.expected + m else 1.0

    def remaining(self, done):
        return self.ratio() * sum(self.pred[done:])

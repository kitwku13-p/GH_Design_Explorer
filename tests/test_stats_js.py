"""web_explorer/static/stats.js (the map's statistics), run with Node.js when it is installed."""
import json
import os
import shutil
import subprocess
import unittest

STATS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web_explorer", "static", "stats.js")
NODE = shutil.which("node") or next((p for p in (r"C:\Program Files\nodejs\node.exe",) if os.path.isfile(p)), None)


@unittest.skipUnless(NODE, "Node.js がないため stats.js のテストを省略")
class StatsJsTests(unittest.TestCase):
    def run_js(self, expr):
        code = "const S = require(%s); console.log(JSON.stringify(%s));" % (json.dumps(STATS), expr)
        # node writes UTF-8: read it as such, not in the Windows code page (the Japanese labels came back empty)
        out = subprocess.run([NODE, "-e", code], capture_output=True, encoding="utf-8", timeout=30, check=True).stdout
        return json.loads(out)

    def test_describe(self):
        d = self.run_js("S.describe([2, 4, 4, 4, 5, 5, 7, 9, null, 'x'])")
        self.assertEqual(d["n"], 8)
        self.assertAlmostEqual(d["mean"], 5)
        self.assertAlmostEqual(d["variance"], 32 / 7)          # sample variance (n - 1)
        self.assertAlmostEqual(d["sd"], (32 / 7) ** 0.5)
        self.assertAlmostEqual(d["cv"], (32 / 7) ** 0.5 / 5)
        self.assertEqual((d["min"], d["q1"], d["median"], d["q3"], d["max"]), (2, 4, 4.5, 5.5, 9))  # = Excel QUARTILE.INC
        self.assertEqual(self.run_js("S.describe([])"), {"n": 0})
        one = self.run_js("S.describe([3])")
        self.assertEqual((one["n"], one["median"], one["sd"]), (1, 3, None))  # NaN -> null in JSON

    def test_pearson(self):
        self.assertAlmostEqual(self.run_js("S.pearson([1, 2, 3, 4], [2, 4, 6, 8]).r"), 1)
        self.assertAlmostEqual(self.run_js("S.pearson([1, 2, 3, 4], [8, 6, 4, 2]).r"), -1)
        r = self.run_js("S.pearson([1, 2, 3, null, 5], [1, 3, 2, 9, 5])")  # the pair with a gap is skipped
        self.assertEqual(r["n"], 4)
        self.assertIsNone(self.run_js("S.pearson([1, 1, 1], [1, 2, 3]).r"))  # constant: undefined
        self.assertEqual(self.run_js("[S.strength(0.8), S.strength(-0.5), S.strength(0.1)]"),
                         ["強い正の相関", "負の相関", "ほぼ相関なし"])

    def test_linreg(self):
        f = self.run_js("S.linreg([1, 2, 3, 4], [3, 5, 7, 9])")  # y = 2x + 1 exactly
        self.assertAlmostEqual(f["slope"], 2)
        self.assertAlmostEqual(f["intercept"], 1)
        self.assertAlmostEqual(f["r2"], 1)
        f = self.run_js("S.linreg([1, 2, 3, 4, null], [2, 1, 4, 3, 99])")  # gap skipped; numpy.polyfit: 0.6, 1.0
        self.assertEqual(f["n"], 4)
        self.assertAlmostEqual(f["slope"], 0.6)
        self.assertAlmostEqual(f["intercept"], 1.0)
        self.assertAlmostEqual(f["r2"], self.run_js("S.pearson([1, 2, 3, 4], [2, 1, 4, 3]).r") ** 2)
        self.assertIsNone(self.run_js("S.linreg([2, 2, 2], [1, 2, 3]).slope"))  # vertical: no line
        self.assertIsNone(self.run_js("S.linreg([1, 2], [1, 2]).slope"))  # too few points
        flat = self.run_js("S.linreg([1, 2, 3], [5, 5, 5])")
        self.assertEqual((flat["slope"], flat["intercept"], flat["r2"]), (0, 5, None))  # flat line, R² undefined

    def test_wlinreg(self):
        # equal weights give the ordinary fit
        self.assertEqual(self.run_js("S.wlinreg([1, 2, 3, 4], [2, 1, 4, 3], [2, 2, 2, 2])"),
                         self.run_js("S.linreg([1, 2, 3, 4], [2, 1, 4, 3])"))
        # weighted normal equations solved exactly (fractions): slope 139/194, intercept 105/97
        f = self.run_js("S.wlinreg([1, 2, 3, 4, 5], [1, 3, 2, 5, 4], [1, 1, 1, 4, 4])")
        self.assertAlmostEqual(f["slope"], 139 / 194)
        self.assertAlmostEqual(f["intercept"], 105 / 97)
        self.assertEqual(f["n"], 5)
        # zero / missing weights drop the point: only the y = 2x + 1 points are left
        f = self.run_js("S.wlinreg([1, 2, 3, 4, 5], [3, 5, 7, 99, 0], [1, 1, 1, 0, null])")
        self.assertEqual(f["n"], 3)
        self.assertAlmostEqual(f["slope"], 2)
        self.assertAlmostEqual(f["r2"], 1)
        self.assertIsNone(self.run_js("S.wlinreg([1, 2, 3], [1, 2, 3], [0, 0, 1]).slope"))  # too few weighted points

    def test_pareto(self):
        xs, ys = "[1, 2, 3, 2, 1, null]", "[3, 2, 1, 1, 1, 9]"
        self.assertEqual(self.run_js("S.pareto(%s, %s, true, true)" % (xs, ys)),
                         [True, True, True, False, False, False])  # (2,1) loses to (2,2) and (3,1); null never counts
        self.assertEqual(self.run_js("S.pareto(%s, %s, false, false)" % (xs, ys)),
                         [False, False, False, False, True, False])  # (1,1) beats everything when smaller is better
        self.assertEqual(self.run_js("S.pareto(%s, %s, true, false)" % (xs, ys)),
                         [False, False, True, False, False, False])
        self.assertEqual(self.run_js("S.pareto([1, 1, 2], [5, 5, 5], true, true)"), [False, False, True])  # equal y, larger x wins
        self.assertEqual(self.run_js("S.pareto([4, 4], [4, 4], true, true)"), [True, True])  # identical points both stay
        self.assertEqual(self.run_js("S.pareto([], [], true, true)"), [])

    def test_satfit(self):
        # exact curve y = 0.97 − 0.25·exp(−(x − 10)/60): parameters and the 95 % point x0 + τ·ln 20 come back
        data = "const xs = [], ys = []; for (let x = 10; x <= 300; x += 10) { xs.push(x); ys.push(0.97 - 0.25 * Math.exp(-(x - 10) / 60)); }"
        f = json.loads(subprocess.run([NODE, "-e", "const S = require(%s); %s console.log(JSON.stringify([S.satfit(xs, ys, 0.95), S.satboot(xs, ys, 0.95, 50, 1), S.satboot(xs, ys, 0.95, 50, 1)]));"
                                       % (json.dumps(STATS), data)], capture_output=True, text=True, timeout=60, check=True).stdout)
        fit, b1, b2 = f
        self.assertTrue(fit["sat"])
        self.assertAlmostEqual(fit["a"], 0.97, places=4)
        self.assertAlmostEqual(fit["c"], -0.25, places=4)
        self.assertAlmostEqual(fit["tau"], 60, delta=0.1)
        self.assertAlmostEqual(fit["xp"], 10 + 60 * __import__("math").log(20), delta=0.5)
        self.assertAlmostEqual(fit["r2"], 1, places=6)
        self.assertEqual(b1, b2)  # seeded: same data, same interval
        self.assertLessEqual(b1["lo"], fit["xp"] + 1)
        self.assertGreaterEqual(b1["hi"], fit["xp"] - 1)
        # a straight line never levels off; too few points give nothing
        self.assertFalse(self.run_js("S.satfit([1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6], 0.95).sat"))
        self.assertIsNone(self.run_js("S.satfit([1, 2, 3], [1, 2, 3], 0.95).a"))


if __name__ == "__main__":
    unittest.main()

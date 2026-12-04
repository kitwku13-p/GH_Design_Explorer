"""web_explorer/worker/_worker.js run with Node.js (when installed) against a D1 stand-in on node:sqlite."""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import reviews_cloud  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKER = os.path.join(ROOT, "web_explorer", "worker", "_worker.js")
NODE = shutil.which("node") or next((p for p in (r"C:\Program Files\nodejs\node.exe",) if os.path.isfile(p)), None)

HARNESS = r"""
const { DatabaseSync } = require("node:sqlite");
const { pathToFileURL } = require("node:url");
(async () => {
  const sql = new DatabaseSync(":memory:");
  for (const s of SCHEMA) sql.exec(s);
  const stmt = (q, args = []) => ({
    bind: (...a) => stmt(q, a),
    first: async () => sql.prepare(q).get(...args) ?? null,
    all: async () => ({ results: sql.prepare(q).all(...args) }),
    run: async () => ({ meta: { changes: Number(sql.prepare(q).run(...args).changes) } }),
    exec: () => (/^\s*select/i.test(q) ? { results: sql.prepare(q).all(...args), meta: { changes: 0 } }
                                        : { results: [], meta: { changes: Number(sql.prepare(q).run(...args).changes) } }),
  });
  const DB = { prepare: (q) => stmt(q), batch: async (list) => list.map((s) => s.exec()) };
  const worker = (await import(pathToFileURL(WORKER).href)).default;
  const post = (ip, body, action = "comment") => worker.fetch(new Request("https://x.pages.dev/api/reviews/site-a/" + action, {
    method: "POST", headers: { "Content-Type": "application/json", "CF-Connecting-IP": ip }, body: JSON.stringify(body),
  }), { DB, ASSETS: null });
  const out = [];
  // all at once: the check and the record must not be split, or a burst passes them all
  const burst = await Promise.all(Array.from({ length: LIMIT + 1 }, (_, i) => post("1.2.3.4", { model: "M000001", text: "c" + i })));
  out.push(...burst.map((r) => r.status).sort());
  out.push((await post("5.6.7.8", { model: "M000001", text: "other visitor" })).status);
  const star = () => post("1.2.3.4", { model: "M000001", criterion: "design", author: "a", score: 3, edit_key: "k" }, "rating");
  const stars = [];   // ratings are counted apart: the comment limit just reached does not stop them
  for (let i = 0; i <= RATING_MAX; i++) stars.push((await star()).status);
  const stored = sql.prepare("SELECT key FROM hits").all().map((r) => r.key);
  sql.exec("UPDATE hits SET at = at - 601");  // the window has passed
  out.push((await post("1.2.3.4", { model: "M000001", text: "later" })).status);
  sql.exec("DROP TABLE hits");                 // a site published before the limit existed
  out.push((await post("1.2.3.4", { model: "M000001", text: "old site" })).status);
  console.log(JSON.stringify({ out, stars, stored,comments: sql.prepare("SELECT COUNT(*) AS n FROM comments").get().n }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "Node.js がないため worker のテストを省略")
class WorkerJsTests(unittest.TestCase):
    def test_write_limit_per_visitor(self):
        with open(WORKER, encoding="utf-8") as f:
            src = f.read()
        limit = int(src.split("const LIMIT = ")[1].split(",")[0])
        rating_limit = int(src.split("RATING_LIMIT = ")[1].split(",")[0])
        code = HARNESS.replace("SCHEMA", json.dumps(reviews_cloud.SCHEMA)).replace("WORKER", json.dumps(WORKER)) \
                      .replace("RATING_MAX", str(rating_limit)).replace("LIMIT", str(limit))
        r = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(d["out"][:limit], [200] * limit)
        self.assertEqual(d["out"][limit:], [429, 200, 200, 200])  # over the limit; another visitor; window over; no table
        self.assertEqual(d["comments"], limit + 3)
        self.assertEqual(d["stars"], [200] * rating_limit + [429])
        self.assertFalse(any("1.2.3.4" in k for k in d["stored"]))  # only a hash of the address is kept


if __name__ == "__main__":
    unittest.main()

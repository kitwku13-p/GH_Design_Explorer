// GH Design Explorer - published site worker (Cloudflare Pages "advanced mode").
// /api/reviews/<slug>[/comment|/rating]: shared design reviews in the D1 database bound as DB.
// /api/status: progress of the latest generation run (written by Rhino, read by status.html).
// Everything else is served from the uploaded static files (env.ASSETS).
//
// The project owner's local web UI reads / writes the same tables through the Cloudflare API
// (common/reviews_cloud.py), so comments made on either side appear on both.
// A visitor can change or delete only comments written from the same browser: the page keeps
// a random edit key per comment and the worker stores its SHA-256.

const MAX_TEXT = 4000, MAX_NAME = 60;
// writes per address in WINDOW seconds, counted apart: comments (and their edits), and ratings, where one star
// click is one write and a classroom may share the address. Enough for a real review, not for a flood.
const LIMIT = 60, RATING_LIMIT = 600, WINDOW = 600;
const ID = /^[A-Za-z0-9_-]{1,80}$/;

const json = (obj, status = 200) => new Response(JSON.stringify(obj), {
  status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex" },
});
const fail = (msg, status = 400) => json({ ok: false, error: msg }, status);
const now = () => new Date().toISOString().slice(0, 19) + "Z";
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
const sha256 = async (s) => hex(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(String(s))));
const str = (v, max, what, required) => {
  const s = typeof v === "string" ? v.trim() : "";
  if (required && !s) throw new Error(what + "を入力してください");
  if (s.length > max) throw new Error(what + "が長すぎます（" + max + " 文字まで）");
  return s;
};

function target(t) {
  if (!t || t.kind === "model" || !t.kind) return { kind: "model" };
  const view = str(t.view, 80, "画像", true);
  if (t.kind === "image") return { kind: "image", view };
  if (t.kind === "pin") {
    const x = Number(t.x), y = Number(t.y);
    if (!(x >= 0 && x <= 1 && y >= 0 && y <= 1)) throw new Error("ピンの位置が不正です");
    return { kind: "pin", view, x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000 };
  }
  throw new Error("コメントの対象が不正です");
}

const row = (r) => ({
  id: r.id, model: r.model, target: JSON.parse(r.target || '{"kind":"model"}'), criterion: r.criterion || null,
  text: r.text, author: r.author, created: r.created, updated: r.updated, resolved: !!Number(r.resolved),
});

async function list(db, slug) {
  const [c, r] = await db.batch([
    db.prepare("SELECT * FROM comments WHERE slug = ? AND deleted = 0 ORDER BY created").bind(slug),
    db.prepare("SELECT model, criterion, author, score, updated FROM ratings WHERE slug = ? AND score > 0").bind(slug),
  ]);
  return { ok: true, comments: c.results.map(row), ratings: r.results.map((x) => ({ ...x, score: Number(x.score) })) };
}

async function comment(db, slug, b, email) {
  if (b.id) {
    if (!ID.test(b.id)) throw new Error("コメントが不正です");
    const cur = await db.prepare("SELECT * FROM comments WHERE id = ? AND slug = ? AND deleted = 0").bind(b.id, slug).first();
    if (!cur) throw new Error("コメントが見つかりません（削除された可能性があります）");
    if (!cur.edit_key || !b.edit_key || (await sha256(b.edit_key)) !== cur.edit_key) {
      const e = new Error("このコメントは書いたブラウザからだけ変更できます"); e.status = 403; throw e;
    }
    if (b.delete) {
      await db.prepare("UPDATE comments SET deleted = 1, updated = ? WHERE id = ?").bind(now(), b.id).run();
      return null;
    }
    const text = "text" in b ? str(b.text, MAX_TEXT, "コメント", true) : cur.text;
    const resolved = "resolved" in b ? (b.resolved ? 1 : 0) : Number(cur.resolved);
    const crit = "criterion" in b ? str(b.criterion || "", 40, "評価軸") : cur.criterion;
    await db.prepare("UPDATE comments SET text = ?, resolved = ?, criterion = ?, updated = ? WHERE id = ?")
      .bind(text, resolved, crit, now(), b.id).run();
    return { id: b.id };
  }
  const model = str(b.model, 80, "案", true);
  if (!ID.test(model)) throw new Error("案が不正です");
  const c = {
    id: crypto.randomUUID().replace(/-/g, ""), model, target: JSON.stringify(target(b.target)),
    criterion: str(b.criterion || "", 40, "評価軸"), text: str(b.text, MAX_TEXT, "コメント", true),
    author: str(b.author, MAX_NAME, "名前") || "匿名", created: now(),
  };
  await db.prepare("INSERT INTO comments (id, slug, model, target, criterion, text, author, email, created, updated, resolved, deleted, edit_key) " +
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)")
    .bind(c.id, slug, c.model, c.target, c.criterion, c.text, c.author, email, c.created, c.created,
          b.edit_key ? await sha256(b.edit_key) : "").run();
  return { id: c.id };
}

async function rating(db, slug, b) {
  const model = str(b.model, 80, "案", true), crit = str(b.criterion, 40, "評価軸", true);
  if (!ID.test(model) || !ID.test(crit)) throw new Error("評価の対象が不正です");
  const author = str(b.author, MAX_NAME, "名前") || "匿名";
  const score = Number(b.score || 0);
  if (!Number.isInteger(score) || score < 0 || score > 5) throw new Error("評価は 1〜5 で指定してください");
  // like comments: only the browser that first rated under this name can change it (keyless rows are locked)
  const res = await db.prepare("INSERT INTO ratings (slug, model, criterion, author, score, updated, edit_key) VALUES (?, ?, ?, ?, ?, ?, ?) " +
                   "ON CONFLICT (slug, model, criterion, author) DO UPDATE SET score = excluded.score, updated = excluded.updated " +
                   "WHERE ratings.edit_key <> '' AND ratings.edit_key = excluded.edit_key")
    .bind(slug, model, crit, author, score, now(), b.edit_key ? await sha256(b.edit_key) : "").run();
  if (!res.meta.changes) {
    const e = new Error("この名前の評価は別のブラウザで付けられています（名前を変えてください）"); e.status = 403; throw e;
  }
  return { model, criterion: crit, author, score };
}

// true when this address has made its limit of this kind of write in the last WINDOW seconds. The address is
// kept only as a hash and only for WINDOW. Count and record are one statement, so parallel requests cannot all
// slip through. Only a database without the table (site not republished yet) goes unlimited; other errors refuse.
async function overLimit(db, request, action) {
  const rate = action === "rating";
  const key = await sha256((rate ? "ghde-hits|rating|" : "ghde-hits|") + (request.headers.get("CF-Connecting-IP") || ""));
  const t = Math.floor(Date.now() / 1000);
  try {
    const [, ins] = await db.batch([
      db.prepare("DELETE FROM hits WHERE at <= ?").bind(t - WINDOW),
      db.prepare("INSERT INTO hits (key, at) SELECT ?, ? WHERE (SELECT COUNT(*) FROM hits WHERE key = ?) < ?")
        .bind(key, t, key, rate ? RATING_LIMIT : LIMIT),
    ]);
    return !ins.meta.changes;
  } catch (e) {
    if (/no such table/i.test(String(e && e.message))) return false;
    throw e;
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/status") {
      const row = env.DB && await env.DB.prepare("SELECT data FROM status WHERE id = 'run'").first().catch(() => null);
      return json({ ok: true, run: row ? JSON.parse(row.data) : null, now: Date.now() / 1000 });
    }
    const m = url.pathname.match(/^\/api\/reviews\/([a-z0-9-]{1,80})(?:\/(comment|rating))?\/?$/);
    if (!m) return env.ASSETS.fetch(request);
    if (!env.DB) return fail("コメント用のデータベースが設定されていません", 503);
    const [, slug, action] = m;
    try {
      if (request.method === "GET" && !action) return json(await list(env.DB, slug));
      if (request.method !== "POST" || !action) return fail("not found", 404);
      const origin = request.headers.get("Origin");
      if (origin && origin !== url.origin) return fail("不正なリクエストです", 403);
      if (!(request.headers.get("Content-Type") || "").includes("application/json")) return fail("不正なリクエストです", 403);
      if (await overLimit(env.DB, request, action)) return fail("書き込みが多すぎます。しばらくしてからもう一度お試しください", 429);
      const body = await request.json();
      const email = request.headers.get("Cf-Access-Authenticated-User-Email") || "";
      const result = action === "comment" ? await comment(env.DB, slug, body, email) : await rating(env.DB, slug, body);
      return json({ ok: true, result });
    } catch (e) {
      return fail(e.message || String(e), e.status || 400);
    }
  },
};

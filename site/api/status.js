// The one API behind the public demo page.
//
//   POST /api/status   the Pi sends the latest answer (JSON body, "Authorization: Bearer <DEMO_SECRET>")
//   GET  /api/status   the page reads it back
//
// The answer is kept in Vercel Blob so it survives between function invocations and across
// deployments. Each POST writes a NEW file (status/<timestamp>.json) and GET reads the newest:
// the blob CDN caches a URL for a minute or more even when the file is overwritten, so
// overwriting one fixed name made the page lag behind the demo. Old files are pruned on POST.

import { del, list, put } from "@vercel/blob";

const PREFIX = "status/";
const KEEP = 3; // newest files kept, so a GET racing a POST still finds one

function newest(blobs) {
  return blobs.reduce((best, b) => (!best || b.pathname > best.pathname ? b : best), null);
}

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");

  if (req.method === "POST") {
    const secret = (process.env.DEMO_SECRET || "").trim();
    const auth = (req.headers.authorization || "").trim();
    if (!secret || auth !== `Bearer ${secret}`) {
      return res.status(401).json({ error: "wrong or missing demo secret" });
    }
    const body = typeof req.body === "string" ? JSON.parse(req.body) : req.body || {};
    const state = { ...body, published: new Date().toISOString() };
    const stamp = String(Date.now()).padStart(15, "0"); // zero-padded so names sort by time
    await put(`${PREFIX}${stamp}.json`, JSON.stringify(state), {
      access: "public",
      addRandomSuffix: false,
      contentType: "application/json",
    });
    const { blobs } = await list({ prefix: PREFIX, limit: 100 });
    const stale = blobs
      .sort((a, b) => (a.pathname < b.pathname ? 1 : -1))
      .slice(KEEP)
      .map((b) => b.url);
    if (stale.length) await del(stale);
    return res.status(204).end();
  }

  if (req.method === "GET") {
    const { blobs } = await list({ prefix: PREFIX, limit: 100 });
    const latest = newest(blobs);
    if (!latest) {
      return res.status(200).json({ spot: null, message: "No demo has run yet.", published: null });
    }
    const fresh = await fetch(latest.url, { cache: "no-store" });
    if (!fresh.ok) {
      return res.status(502).json({ error: `could not read the stored status (${fresh.status})` });
    }
    return res.status(200).json(await fresh.json());
  }

  res.setHeader("Allow", "GET, POST");
  return res.status(405).end();
}

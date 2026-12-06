// The one API behind the public demo page.
//
//   POST /api/status   the Pi sends the latest answer (JSON body, "Authorization: Bearer <DEMO_SECRET>")
//   GET  /api/status   the page reads it back
//
// The answer is kept as one small file in Vercel Blob, so it survives between function
// invocations and across deployments. Nothing else is stored.

import { list, put } from "@vercel/blob";

const KEY = "status.json";
let knownUrl = null;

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
    const blob = await put(KEY, JSON.stringify(state), {
      access: "public",
      addRandomSuffix: false,
      allowOverwrite: true,
      contentType: "application/json",
      cacheControlMaxAge: 60,
    });
    knownUrl = blob.url;
    return res.status(204).end();
  }

  if (req.method === "GET") {
    if (!knownUrl) {
      const { blobs } = await list({ prefix: KEY, limit: 1 });
      knownUrl = blobs.length ? blobs[0].url : null;
    }
    if (!knownUrl) {
      return res.status(200).json({ spot: null, message: "No demo has run yet.", published: null });
    }
    // The blob CDN caches by URL; a fresh query string skips that cache.
    const fresh = await fetch(`${knownUrl}?t=${Date.now()}`, { cache: "no-store" });
    if (!fresh.ok) {
      return res.status(502).json({ error: `could not read the stored status (${fresh.status})` });
    }
    return res.status(200).json(await fresh.json());
  }

  res.setHeader("Allow", "GET, POST");
  return res.status(405).end();
}

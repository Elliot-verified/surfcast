// Tiny "latest JSON document" store on top of Vercel Blob.
//
// Each write is a NEW file (<prefix><zero-padded timestamp>.json) and a read lists the prefix
// and fetches the newest: the blob CDN caches a URL for a minute or more even when the file
// behind it is overwritten, so overwriting one fixed name made the page lag behind the demo.
// Older files are pruned on write, keeping a few so a read racing a write still finds one.

import { del, list, put } from "@vercel/blob";

const KEEP = 3;

export async function readLatest(prefix) {
  const { blobs } = await list({ prefix, limit: 100 });
  const latest = blobs.reduce((best, b) => (!best || b.pathname > best.pathname ? b : best), null);
  if (!latest) return null;
  const fresh = await fetch(latest.url, { cache: "no-store" });
  if (!fresh.ok) throw new Error(`could not read ${latest.pathname} (${fresh.status})`);
  return fresh.json();
}

export async function writeLatest(prefix, doc) {
  const stamp = String(Date.now()).padStart(15, "0"); // zero-padded so names sort by time
  await put(`${prefix}${stamp}.json`, JSON.stringify(doc), {
    access: "public",
    addRandomSuffix: false,
    contentType: "application/json",
  });
  const { blobs } = await list({ prefix, limit: 100 });
  const stale = blobs
    .sort((a, b) => (a.pathname < b.pathname ? 1 : -1))
    .slice(KEEP)
    .map((b) => b.url);
  if (stale.length) await del(stale);
}

export function authorized(req) {
  const secret = (process.env.DEMO_SECRET || "").trim();
  const auth = (req.headers.authorization || "").trim();
  return Boolean(secret) && auth === `Bearer ${secret}`;
}

export function jsonBody(req) {
  return typeof req.body === "string" ? JSON.parse(req.body) : req.body || {};
}

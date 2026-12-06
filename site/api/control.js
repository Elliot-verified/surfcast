// Start and stop the demo from the page.
//
// The Pi cannot be reached from the internet, so this is a mailbox: the page writes what it
// wants, the Pi's `surfcast remote` polls it every few seconds, acts, and writes back what
// is actually running. Everything here needs the demo secret except reading.
//
//   GET  /api/control                     {want, requested_at, running, seen_at}
//   POST /api/control {"want": "running"|"stopped"}   from the page's Start / Stop buttons
//   POST /api/control {"running": true|false}         from the Pi, on change and as a heartbeat

import { authorized, jsonBody, readLatest, writeLatest } from "../lib/store.js";

const PREFIX = "control/";
const DEFAULT = { want: "stopped", requested_at: null, running: false, seen_at: null };

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");

  if (req.method === "GET") {
    return res.status(200).json((await readLatest(PREFIX)) || DEFAULT);
  }

  if (req.method === "POST") {
    if (!authorized(req)) return res.status(401).json({ error: "wrong or missing demo secret" });
    const body = jsonBody(req);
    const now = new Date().toISOString();
    const next = { ...((await readLatest(PREFIX)) || DEFAULT) };
    if (body.want !== undefined) {
      if (body.want !== "running" && body.want !== "stopped") {
        return res.status(400).json({ error: 'want must be "running" or "stopped"' });
      }
      next.want = body.want;
      next.requested_at = now;
    }
    if (body.running !== undefined) {
      next.running = Boolean(body.running);
      next.seen_at = now;
    }
    await writeLatest(PREFIX, next);
    return res.status(200).json(next);
  }

  res.setHeader("Allow", "GET, POST");
  return res.status(405).end();
}

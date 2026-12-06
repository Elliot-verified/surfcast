// What the demo last answered.
//
//   POST /api/status   the Pi sends the latest answer (JSON body, "Authorization: Bearer <DEMO_SECRET>")
//   GET  /api/status   the page reads it back

import { authorized, jsonBody, readLatest, writeLatest } from "../lib/store.js";

const PREFIX = "status/";

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");

  if (req.method === "POST") {
    if (!authorized(req)) return res.status(401).json({ error: "wrong or missing demo secret" });
    await writeLatest(PREFIX, { ...jsonBody(req), published: new Date().toISOString() });
    return res.status(204).end();
  }

  if (req.method === "GET") {
    const latest = await readLatest(PREFIX);
    return res
      .status(200)
      .json(latest || { spot: null, message: "No demo has run yet.", published: null });
  }

  res.setHeader("Allow", "GET, POST");
  return res.status(405).end();
}

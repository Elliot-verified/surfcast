"""A live page for the demo: the spot, its wave height and period, and the rod's speed.

``surfcast listen --web 8000`` (or ``surfcast ask --web 8000``) serves one page from the Pi.
Anything on the same network opens http://<the Pi>:8000 and sees what the demo last answered,
updated within a couple of seconds of each answer. The page is plain HTML with a little
script that polls ``/status.json``; nothing beyond the standard library is used, so it runs
on the Pi as it is.

The page also takes a typed spot: ``POST /ask`` with ``{"spot": "malibu"}`` answers it just as
if it had been said into the microphone (``surfcast listen`` hooks ``on_ask`` up; ``surfcast
ask`` does not, and then the route says so).
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from surfcast.motor import rpm_for
from surfcast.screen import lines_for

DEFAULT_PORT = 8000
WAITING = "Waiting for the first forecast..."
NO_TYPING = "Typing a spot is not available right now."
SECRET_ENV = "SURFCAST_PUBLISH_SECRET"  # the demo secret the public site's buttons send

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kinetic Surf Report</title>
<style>
  html, body { height: 100%; margin: 0; }
  body {
    background: #06111f; color: #f3f6fa;
    font-family: -apple-system, "Segoe UI", Helvetica, Arial, sans-serif;
    display: flex; flex-direction: column; justify-content: center; align-items: center;
    text-align: center;
  }
  main { padding: 4vh 6vw; max-width: 90vw; }
  #message {
    color: #9fb3c8; font-size: clamp(18px, 3vw, 32px); min-height: 1.4em; margin-bottom: 2vh;
  }
  #spot {
    font-size: clamp(32px, 7vw, 96px); font-weight: 700; letter-spacing: -0.02em;
    margin: 0 0 1vh;
  }
  #height {
    font-size: clamp(72px, 22vw, 260px); font-weight: 800; line-height: 1; color: #5ec8ff;
    margin: 0;
  }
  .label {
    color: #9fb3c8; font-size: clamp(16px, 2.5vw, 28px); text-transform: uppercase;
    letter-spacing: 0.12em;
  }
  .row { display: flex; gap: 6vw; justify-content: center; margin-top: 4vh; flex-wrap: wrap; }
  .stat { font-size: clamp(28px, 5vw, 64px); font-weight: 600; }
  .stat.period { color: #ffc864; }
  .stat.rod { color: #b9f26d; }
  #updated { color: #5a6b80; font-size: clamp(12px, 1.6vw, 18px); margin-top: 5vh; }
  .hidden { display: none; }
  #ask { margin-top: 3vh; font-size: 15px; color: #9fb3c8; }
  #ask input { background: #0b1a2c; color: #f3f6fa; border: 1px solid #2a3f63; border-radius: 6px;
               padding: 7px 10px; font-size: 15px; width: 14em; }
  #ask button { border: 0; border-radius: 6px; padding: 8px 14px; font-size: 15px; font-weight: 600;
                cursor: pointer; color: #06111f; background: #5ec8ff; margin-left: 6px; }
  #ask-note { margin-left: 10px; }
</style>
</head>
<body>
<main>
  <div id="message"></div>
  <section id="report" class="hidden">
    <h1 id="spot"></h1>
    <p id="height"></p>
    <div class="label">wave height today</div>
    <div class="row">
      <div><div class="stat period" id="period"></div><div class="label">wave period</div></div>
      <div><div class="stat rod" id="rod"></div><div class="label">wave rod</div></div>
    </div>
  </section>
  <div id="updated"></div>
  <form id="ask" autocomplete="off">
    <input id="typed" placeholder="or type a spot, e.g. malibu">
    <button type="submit">Go</button>
    <span id="ask-note"></span>
  </form>
</main>
<script>
  function text(id, value) { document.getElementById(id).textContent = value; }
  document.getElementById("ask").onsubmit = function (e) {
    e.preventDefault();
    var spot = document.getElementById("typed").value.trim();
    if (!spot) return;
    text("ask-note", "Asking...");
    fetch("/ask", {method: "POST", headers: {"Content-Type": "application/json"},
                   body: JSON.stringify({spot: spot})})
      .then(function (r) { return r.json().then(function (j) { return [r.ok, j]; }); })
      .then(function (okj) { text("ask-note", okj[0] ? "" : (okj[1].error || "Sorry.")); })
      .catch(function () { text("ask-note", "Could not reach the demo."); });
  };
  function fill(s) {
    text("message", s.message || "");
    var report = document.getElementById("report");
    if (s.spot) {
      report.classList.remove("hidden");
      text("spot", s.spot);
      text("height", s.height_ft == null ? "--" : s.height_ft.toFixed(1) + " ft");
      text("period", s.period_s == null ? "--" : Math.round(s.period_s) + " s");
      text("rod", s.rpm == null ? "--" : s.rpm + " rpm");
      document.title = s.spot + " - Kinetic Surf Report";
    } else {
      report.classList.add("hidden");
    }
    text("updated", s.updated ? "updated " + s.updated : "");
  }
  function poll() {
    fetch("/status.json", {cache: "no-store"})
      .then(function (r) { return r.json(); })
      .then(fill)
      .catch(function () {});
  }
  poll();
  setInterval(poll, 2000);
</script>
</body>
</html>
"""


class StatusPage:
    """A ``Screen`` that is also a web server: what it is told to show, it serves."""

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        *,
        log: Callable[[str], None] = print,
        on_ask: Callable[[str], str | None] | None = None,
    ) -> None:
        self.log = log
        # Called with a typed spot; returns why it cannot be answered, or None once it is
        # being answered. ``surfcast listen`` sets this; without it, typing is unavailable.
        self.on_ask = on_ask
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "spot": None,
            "spot_full": None,
            "height_ft": None,
            "period_s": None,
            "rpm": None,
            "message": WAITING,
            "updated": None,
        }
        page = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server's name
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    self._reply(200, "text/html; charset=utf-8", PAGE.encode())
                elif path == "/status.json":
                    body = json.dumps(page.snapshot()).encode()
                    self._reply(200, "application/json", body)
                else:
                    self._reply(404, "text/plain; charset=utf-8", b"not found\n")

            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                if self.path.split("?", 1)[0] != "/ask":
                    self._reply(404, "text/plain; charset=utf-8", b"not found\n")
                    return
                status, body = page.ask(self._json_body())
                self._reply(status, "application/json", json.dumps(body).encode())

            def _json_body(self) -> Any:
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    return json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    return None

            def _reply(self, status: int, content_type: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(
                self, format: str, *args: Any
            ) -> None:  # quiet: keep the demo log clean
                return

        self._server = ThreadingHTTPServer(("", port), Handler)
        self._server.daemon_threads = True
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def ask(self, body: Any) -> tuple[int, dict[str, Any]]:
        """Answer a typed spot: the HTTP status and JSON for ``POST /ask``."""
        if not isinstance(body, dict) or not isinstance(body.get("spot"), str):
            return 400, {"error": 'send JSON like {"spot": "malibu"}'}
        spot = body["spot"].strip()
        if not spot:
            return 400, {"error": "please name a surf spot"}
        if self.on_ask is None:
            return 503, {"error": NO_TYPING}
        problem = self.on_ask(spot)
        if problem:
            return 400, {"error": problem}
        self.log(f"web: typed spot {spot!r}")
        return 202, {"asked": spot}

    def show(self, name: str, height_ft: float | None, period_s: float | None) -> None:
        with self._lock:
            self._state.update(status_for(name, height_ft, period_s))

    def message(self, text: str) -> None:
        with self._lock:  # the last forecast stays on the page under the message
            self._state.update(message=text, updated=time.strftime("%H:%M:%S"))

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def status_for(name: str, height_ft: float | None, period_s: float | None) -> dict[str, Any]:
    """The fields the page shows for one answer (what the live page shows)."""
    return {
        "spot": lines_for(name, height_ft, period_s)[0],
        "spot_full": name,
        "height_ft": height_ft,
        "period_s": period_s,
        "rpm": rpm_for(period_s),
        "message": "",
        "updated": time.strftime("%H:%M:%S"),
    }


def lan_ip() -> str:
    """This machine's address on the local network, for telling people where the page is."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))  # no packet is sent; it just picks a route
            return probe.getsockname()[0]
    except OSError:
        return socket.gethostname()


def open_web(
    port: int | None,
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr),
) -> StatusPage | None:
    """Start the live page on ``port``, or explain why not and carry on without it."""
    if port is None:
        return None
    try:
        page = StatusPage(port, log=log)
    except OSError as exc:
        log(f"web: cannot serve on port {port} ({exc.strerror or exc}); running without the page")
        return None
    log(f"web: live page at http://{lan_ip()}:{page.port}/")
    return page

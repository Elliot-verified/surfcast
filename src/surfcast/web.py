"""A live page for the demo: the spot, its wave height and period, and the rod's speed.

``surfcast listen --web 8000`` (or ``surfcast ask --web 8000``) serves one page from the Pi.
Anything on the same network opens http://<the Pi>:8000 and sees what the demo last answered,
updated within a couple of seconds of each answer. The page is plain HTML with a little
script that polls ``/status.json``; nothing beyond the standard library is used, so it runs
on the Pi as it is.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from surfcast.motor import rpm_for
from surfcast.screen import lines_for

DEFAULT_PORT = 8000
WAITING = "Waiting for the first forecast..."
SECRET_ENV = "SURFCAST_PUBLISH_SECRET"
FINISHED = "The demo has finished for now."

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
</main>
<script>
  function text(id, value) { document.getElementById(id).textContent = value; }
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

    def __init__(self, port: int = DEFAULT_PORT, *, log: Callable[[str], None] = print) -> None:
        self.log = log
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
    """The fields the page shows for one answer (shared by the local page and the publisher)."""
    return {
        "spot": lines_for(name, height_ft, period_s)[0],
        "spot_full": name,
        "height_ft": height_ft,
        "period_s": period_s,
        "rpm": rpm_for(period_s),
        "message": "",
        "updated": time.strftime("%H:%M:%S"),
    }


class Publisher:
    """A ``Screen`` that posts each answer to the public site (``--publish URL``).

    Posts run on a background thread so a slow or absent internet connection never holds
    up the voice loop; a failed post is logged and forgotten (the next answer tries again).
    """

    def __init__(
        self,
        url: str,
        secret: str,
        *,
        log: Callable[[str], None] = print,
        timeout: float = 5.0,
    ) -> None:
        self.url, self._secret, self.log, self.timeout = url, secret, log, timeout
        self._last: dict[str, Any] = {"spot": None, "message": WAITING}
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()  # one worker keeps posts in order
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        while True:
            state = self._queue.get()
            try:
                self._post(state)
            finally:
                self._queue.task_done()

    def _post(self, state: dict[str, Any]) -> None:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(state).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._secret}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout):
                pass
        except urllib.error.HTTPError as exc:
            self.log(f"publish: {self.url} answered {exc.code}; this answer was not published")
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", None) or exc
            self.log(
                f"publish: could not reach {self.url} ({reason}); this answer was not published"
            )

    def _send(self, state: dict[str, Any], *, wait: bool = False) -> None:
        self._queue.put(state)
        if wait:
            deadline = time.monotonic() + self.timeout + 1
            while self._queue.unfinished_tasks and time.monotonic() < deadline:
                time.sleep(0.02)

    def show(self, name: str, height_ft: float | None, period_s: float | None) -> None:
        self._last = status_for(name, height_ft, period_s)
        self._send(self._last)

    def message(self, text: str) -> None:
        self._last = {**self._last, "message": text, "updated": time.strftime("%H:%M:%S")}
        self._send(self._last)

    def close(self) -> None:
        self._send(
            {**self._last, "message": FINISHED, "updated": time.strftime("%H:%M:%S")}, wait=True
        )


def open_publish(
    url: str | None,
    secret: str | None = None,
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr),
) -> Publisher | None:
    """A publisher for ``url``, or None (with a reason logged) when it cannot work."""
    if not url:
        return None
    secret = secret or os.environ.get(SECRET_ENV)
    if not secret:
        log(f"publish: set {SECRET_ENV} to the site's demo secret; running without publishing")
        return None
    log(f"publish: each answer goes to {url}")
    return Publisher(url, secret, log=log)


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

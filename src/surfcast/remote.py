"""Start and stop the demo from the public site, with the site talking to the Pi directly.

``surfcast remote`` is a small HTTP API on the Pi (exposed to the internet by Tailscale Funnel,
or reachable on the hotspot). The public page polls it and presses its buttons against it:

    GET  /control              {"running": bool, "want": "running"|"stopped", "since": ...}
    POST /control {"want": "running"|"stopped"}   needs "Authorization: Bearer <demo secret>"
    GET  /status.json          what the demo last answered (proxied from the running demo's
                               own page, or the last answer with a "stopped" note)

Start launches ``surfcast listen`` with the arguments given after ``--``; Stop interrupts it
(so the rods stop) and runs the optional ``--after`` command. If the demo dies while it is
wanted, it is relaunched. Nothing is stored anywhere and nothing polls a server, so there are
no usage limits to run into.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_PORT = 8080
STOP_GRACE_S = 20.0
WATCH_EVERY_S = 3.0
STOPPED_NOTE = "The demo is stopped. Press Start to bring it up."
STARTING_NOTE = "Starting the demo..."


def split_listen_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """``surfcast remote [options] -- <listen args>``: the part for argparse, and the rest.

    argparse cannot take options after a ``*`` positional, so the split happens before it.
    """
    if "remote" in argv and "--" in argv:
        cut = argv.index("--")
        return argv[:cut], argv[cut + 1 :]
    return argv, []


def launch_listener(args: list[str]) -> subprocess.Popen:
    """``surfcast listen <args>`` as a child process, using this same interpreter."""
    code = "from surfcast.cli import main; raise SystemExit(main())"
    return subprocess.Popen([sys.executable, "-c", code, "listen", *args])


def status_port_of(listen_args: list[str]) -> int | None:
    """The ``--web PORT`` the demo will serve its own page on, if any."""
    for i, arg in enumerate(listen_args):
        if arg == "--web" and i + 1 < len(listen_args):
            return int(listen_args[i + 1])
        if arg.startswith("--web="):
            return int(arg.split("=", 1)[1])
    return None


class Remote:
    def __init__(
        self,
        secret: str,
        listen_args: list[str],
        *,
        before: str | None = None,
        after: str | None = None,
        launch: Callable[[list[str]], subprocess.Popen] = launch_listener,
        log: Callable[[str], None] = print,
        allow_origin: str = "*",
    ) -> None:
        self._secret, self.listen_args = secret, listen_args
        self.before, self.after, self.launch, self.log = before, after, launch, log
        self.allow_origin = allow_origin
        self.status_port = status_port_of(listen_args)
        self.proc: subprocess.Popen | None = None
        self.want = "stopped"
        self.since = time.time()
        self._last_status: dict[str, Any] = {"spot": None}
        self._lock = threading.Lock()

    # -- the demo process --------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _shell(self, command: str | None, what: str) -> None:
        if not command:
            return
        result = subprocess.run(command, shell=True)
        if result.returncode != 0:
            self.log(f"remote: the {what} command failed ({result.returncode}): {command}")

    def start(self) -> None:
        with self._lock:
            self.want = "running"
            if self.running:
                return
            self._shell(self.before, "--before")
            self.proc = self.launch(self.listen_args)
            self.since = time.time()
            self.log(f"remote: demo started (pid {self.proc.pid})")

    def stop(self) -> None:
        with self._lock:
            self.want = "stopped"
            if self.proc is None:
                return
            if self.proc.poll() is None:
                self.proc.send_signal(signal.SIGINT)  # like Ctrl-C: the rods stop
                try:
                    self.proc.wait(STOP_GRACE_S)
                except subprocess.TimeoutExpired:
                    self.log("remote: the demo did not stop politely; killing it")
                    self.proc.kill()
                    self.proc.wait()
            self.proc = None
            self.since = time.time()
            self.log("remote: demo stopped")
            self._shell(self.after, "--after")

    def watch(self) -> None:
        """Relaunch the demo if it died while wanted; tidy up if it ended while not."""
        with self._lock:
            died = self.proc is not None and self.proc.poll() is not None
            if died:
                self.log(f"remote: the demo exited by itself ({self.proc.returncode})")
                self.proc = None
                self._shell(self.after, "--after")
        if died and self.want == "running":
            self.start()

    # -- what the page reads -----------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {"running": self.running, "want": self.want, "since": self.since}

    def status(self) -> dict[str, Any]:
        if self.running and self.status_port:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.status_port}/status.json", timeout=2
                ) as response:
                    self._last_status = json.loads(response.read())
            except (urllib.error.URLError, OSError, ValueError):
                return {**self._last_status, "message": STARTING_NOTE, **self.state()}
            return {**self._last_status, **self.state()}
        note = STARTING_NOTE if self.want == "running" else STOPPED_NOTE
        return {**self._last_status, "message": note, **self.state()}

    # -- the HTTP side -----------------------------------------------------------------------

    def handler_class(self) -> type[BaseHTTPRequestHandler]:
        remote = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict[str, Any] | None = None) -> None:
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Access-Control-Allow-Origin", remote.allow_origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Cache-Control", "no-store")
                if body is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def do_OPTIONS(self) -> None:  # noqa: N802 - http.server's name
                self._send(204)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path == "/control":
                    self._send(200, remote.state())
                elif path == "/status.json":
                    self._send(200, remote.status())
                elif path == "/":
                    self._send(200, {"service": "surfcast remote", **remote.state()})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path.split("?", 1)[0] != "/control":
                    self._send(404, {"error": "not found"})
                    return
                auth = (self.headers.get("Authorization") or "").strip()
                if auth != f"Bearer {remote._secret}":
                    self._send(401, {"error": "wrong or missing demo secret"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    self._send(400, {"error": "the body must be JSON"})
                    return
                want = body.get("want")
                if want == "running":
                    remote.start()
                elif want == "stopped":
                    remote.stop()
                else:
                    self._send(400, {"error": 'want must be "running" or "stopped"'})
                    return
                self._send(200, remote.state())

            def log_message(self, format: str, *args: Any) -> None:  # quiet
                return

        return Handler

    def serve(self, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
        server = ThreadingHTTPServer(("", port), self.handler_class())
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def run(self, port: int = DEFAULT_PORT) -> int:
        server = self.serve(port)
        self.log(f"remote: control API on port {server.server_address[1]}; demo stopped")
        try:
            while True:
                time.sleep(WATCH_EVERY_S)
                self.watch()
        except KeyboardInterrupt:
            if self.running:
                self.stop()
            return 0
        finally:
            server.shutdown()
            server.server_close()

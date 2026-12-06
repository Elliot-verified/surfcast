"""Start and stop the demo from the public site.

The Pi cannot be reached from the internet, so ``surfcast remote`` polls the site's control
mailbox (``/api/control``) every few seconds. When the page asks for the demo to run it
launches ``surfcast listen`` with the arguments given after ``--``; when the page asks for it
to stop it interrupts that process (which stops the rods and posts a "finished" note) and
runs the optional ``--after`` command. It reports back what is running, on every change and
as a heartbeat, so the page can show whether the Pi is online.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

HEARTBEAT_S = 60.0
STOP_GRACE_S = 20.0


def split_listen_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """``surfcast remote URL [options] -- <listen args>``: the part for argparse, and the rest.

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


class Remote:
    def __init__(
        self,
        control_url: str,
        secret: str,
        listen_args: list[str],
        *,
        before: str | None = None,
        after: str | None = None,
        poll: float = 3.0,
        launch: Callable[[list[str]], subprocess.Popen] = launch_listener,
        log: Callable[[str], None] = print,
        timeout: float = 10.0,
    ) -> None:
        self.control_url, self._secret, self.listen_args = control_url, secret, listen_args
        self.before, self.after, self.poll = before, after, poll
        self.launch, self.log, self.timeout = launch, log, timeout
        self.proc: subprocess.Popen | None = None
        self._last_report = 0.0
        self._last_error = ""

    # -- talking to the site ---------------------------------------------------------------

    def _request(self, body: dict[str, Any] | None = None) -> dict[str, Any] | None:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self._secret}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.control_url, data=data, headers=headers, method="GET" if data is None else "POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except urllib.error.HTTPError as exc:
            self._complain(f"remote: the site answered {exc.code}")
            return None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            reason = getattr(exc, "reason", None) or exc
            self._complain(f"remote: cannot reach {self.control_url} ({reason}); will keep trying")
            return None
        if self._last_error:
            self.log("remote: the site is reachable again")
            self._last_error = ""
        try:
            return json.loads(payload or b"{}")
        except ValueError:
            self._complain("remote: the site sent something that is not JSON")
            return None

    def _complain(self, text: str) -> None:
        if text != self._last_error:  # say it once, not every poll
            self.log(text)
            self._last_error = text

    def report(self, running: bool) -> None:
        self._last_report = time.monotonic()
        self._request({"running": running})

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
        self._shell(self.before, "--before")
        self.proc = self.launch(self.listen_args)
        self.log(f"remote: demo started (pid {self.proc.pid})")
        self.report(True)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)  # like Ctrl-C: rods stop, "finished" is posted
            try:
                self.proc.wait(STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                self.log("remote: the demo did not stop politely; killing it")
                self.proc.kill()
                self.proc.wait()
        self.proc = None
        self.log("remote: demo stopped")
        self._shell(self.after, "--after")
        self.report(False)

    # -- the loop ----------------------------------------------------------------------------

    def step(self) -> None:
        if self.proc is not None and self.proc.poll() is not None:  # it ended on its own
            self.log(f"remote: the demo exited by itself ({self.proc.returncode})")
            self.proc = None
            self._shell(self.after, "--after")
            self.report(False)
        control = self._request()
        if control is not None:
            want = control.get("want")
            if want == "running" and not self.running:
                self.start()
            elif want == "stopped" and self.running:
                self.stop()
        if time.monotonic() - self._last_report > HEARTBEAT_S:
            self.report(self.running)

    def run(self) -> int:
        self.log(f"remote: watching {self.control_url} every {self.poll:g} s")
        self.report(False)
        try:
            while True:
                self.step()
                time.sleep(self.poll)
        except KeyboardInterrupt:
            if self.running:
                self.stop()
            return 0

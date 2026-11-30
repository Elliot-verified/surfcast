"""Drive the kinetic wave rod: turn a surf forecast into a motor speed on the ESP32.

The ESP32 runs the bench-test sketch, which reads one-line commands over USB serial at
115200 baud: a number sets the speed in rpm (1 to 15), ``c`` runs continuously, ``s`` stops.
Only the standard library is used, so this works on the Pi without pyserial.

The port can also be ``tcp:5555``: then surfcast waits for ``surfcast bridge`` on another
machine (the one the ESP32 is actually plugged into) to connect, and talks through that.
"""

from __future__ import annotations

import os
import select
import socket
import sys
import termios
import time
from collections.abc import Callable
from typing import Protocol

DEFAULT_PORT = "/dev/ttyUSB0"
MIN_RPM, MAX_RPM = 1, 15


class Motor(Protocol):
    def show(self, period_s: float | None) -> None: ...
    def stop(self) -> None: ...


def rpm_for(period_s: float | None) -> int:
    """One turn of the wave plate per wave: rpm = 60 / period, within the sketch's 1 to 15.

    A 10 s swell turns at 6 rpm, a 5 s wind chop at 12 rpm; anything 4 s or shorter is capped
    at 15 rpm and anything over a minute (or missing) idles at 1 rpm.
    """
    if period_s is None or period_s <= 0:
        return MIN_RPM
    return max(MIN_RPM, min(MAX_RPM, round(60.0 / period_s)))


def open_serial(port: str) -> int:
    """Open a serial port raw at 115200 without resetting the board (no DTR/RTS toggling)."""
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    attrs[0] = attrs[1] = attrs[3] = 0  # raw input/output, no echo
    attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # 8N1, no flow control
    attrs[4] = attrs[5] = termios.B115200
    attrs[6][termios.VMIN] = 0
    attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    time.sleep(0.2)
    return fd


class SerialMotor:
    """Talk to the sketch over a serial port, or over a TCP link from ``surfcast bridge``."""

    def __init__(self, port: str = DEFAULT_PORT, *, log: Callable[[str], None] = print) -> None:
        self.port = port
        self.log = log
        self._sockets: list[socket.socket] = []
        if port.startswith("tcp:"):
            self.fd = self._accept_bridge(int(port[4:]))
        else:
            self.fd = open_serial(port)
        self._buffer = b""

    def _accept_bridge(self, tcp_port: int) -> int:
        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("", tcp_port))
        server.listen(1)
        self._sockets = [server]
        self.log(f"motor: waiting for the rod (bridge or Wi-Fi board) on port {tcp_port}...")
        return self._accept()

    def _accept(self, timeout: float | None = None) -> int:
        """Wait for the rod to connect; -1 if nobody turned up within ``timeout`` seconds."""
        server = self._sockets[-1]
        server.settimeout(timeout)
        try:
            conn, peer = server.accept()
        except TimeoutError:
            return -1
        self.log(f"motor: rod connected from {peer[0]}")
        conn.setblocking(False)
        self._sockets = [conn, server]
        self._buffer = b""
        return conn.fileno()

    def _lost(self, why: str) -> None:
        """The TCP peer went away: drop it; the next send waits briefly for it to come back."""
        self.log(f"motor: rod link lost ({why}); it can reconnect any time")
        self._sockets[0].close()
        self._sockets = self._sockets[1:]
        self.fd = -1

    @property
    def _networked(self) -> bool:
        return bool(self._sockets)

    def send(self, command: str, wait: float = 2.0) -> list[str]:
        """Send one command line and return the reply lines seen within ``wait`` seconds.

        Over TCP a vanished rod never blocks the caller for more than a few seconds: the
        command is skipped with a log line and the link is retried on the next send.
        """
        if self.fd < 0 and self._networked:
            self.fd = self._accept(timeout=5)
            if self.fd < 0:
                self.log(f"motor: rod not connected; skipped {command!r}")
                return []
        try:
            os.write(self.fd, (command.strip() + "\n").encode())
        except OSError as exc:
            if not self._networked:
                raise
            self._lost(exc.strerror or str(exc))
            return []
        self.log(f"motor> {command}")
        replies: list[str] = []
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.fd], [], [], 0.1)
            if not ready:
                if replies:
                    break
                continue
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            except OSError as exc:
                if not self._networked:
                    raise
                self._lost(exc.strerror or str(exc))
                break
            if data == b"" and self._networked:
                self._lost("peer closed")
                break
            self._buffer += data
            while b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                text = line.decode(errors="replace").strip()
                if text:
                    replies.append(text)
                    self.log(f"motor< {text}")
        return replies

    def show(self, period_s: float | None) -> None:
        self.send(str(rpm_for(period_s)))
        self.send("c")

    def stop(self) -> None:
        self.send("s")

    def close(self) -> None:
        if self._sockets:
            for sock in self._sockets:
                sock.close()
            self._sockets = []
        elif self.fd >= 0:
            os.close(self.fd)
        self.fd = -1


def open_motor(
    port: str | None,
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr),
) -> SerialMotor | None:
    """Open the motor port, or explain why not and carry on without one."""
    if not port:
        return None
    try:
        return SerialMotor(port, log=log)
    except OSError as exc:
        log(f"motor: cannot open {port} ({exc.strerror or exc}); running without the rod")
        return None

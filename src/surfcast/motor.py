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
import threading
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
    """Talk to the sketch over a USB serial port (no DTR/RTS toggling, so no reset)."""

    def __init__(self, port: str = DEFAULT_PORT, *, log: Callable[[str], None] = print) -> None:
        self.port = port
        self.log = log
        self.fd = open_serial(port)
        self._buffer = b""

    def send(self, command: str, wait: float = 2.0) -> list[str]:
        """Send one command line and return the reply lines seen within ``wait`` seconds."""
        os.write(self.fd, (command.strip() + "\n").encode())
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
                self._buffer += os.read(self.fd, 4096)
            except BlockingIOError:
                continue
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
        if self.fd >= 0:
            os.close(self.fd)
        self.fd = -1


class NetMotor:
    """Any number of rods over TCP: ``surfcast bridge`` instances and/or Wi-Fi boards.

    Boards connect whenever they like (a background thread keeps accepting), every command
    goes to all of them, and a board that drops off is forgotten until it reconnects. A board
    that connects after the rods were told to turn is told the current speed and mode as it
    arrives, so a late or rebooted rod catches up instead of idling until the next forecast.
    """

    def __init__(
        self, tcp_port: int, *, log: Callable[[str], None] = print, connect_timeout: float = 8.0
    ) -> None:
        self.log = log
        self.connect_timeout = connect_timeout
        self.boards: dict[socket.socket, str] = {}
        self._seen_a_board = False
        self._speed: str | None = None  # what the rods were last told; replayed to late joiners
        self._mode: str | None = None
        self._lock = threading.Lock()
        self._buffers: dict[socket.socket, bytes] = {}
        self._server = socket.socket()
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("", tcp_port))
        self._server.listen(4)
        self.log(f"motor: waiting for the rod (bridge or Wi-Fi board) on port {tcp_port}...")
        self._thread = threading.Thread(target=self._accept_forever, daemon=True)
        self._thread.start()

    def _accept_forever(self) -> None:
        while True:
            try:
                conn, peer = self._server.accept()
            except OSError:
                return  # closed
            conn.setblocking(False)
            with self._lock:
                self.boards[conn] = peer[0]
                self._buffers[conn] = b""
                self._seen_a_board = True
                catch_up = [c for c in (self._speed, self._mode) if c]
                if catch_up:
                    try:
                        conn.sendall("".join(c + "\n" for c in catch_up).encode())
                    except OSError as exc:
                        self._drop(conn, exc.strerror or str(exc))
                        continue
                count = len(self.boards)
            told = f"; told it {' '.join(catch_up)}" if catch_up else ""
            self.log(f"motor: rod connected from {peer[0]} ({count} connected){told}")

    def wait_for_board(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.boards:
            if deadline is not None and time.monotonic() > deadline:
                return False
            time.sleep(0.05)
        return True

    def _drop(self, conn: socket.socket, why: str) -> None:
        peer = self.boards.pop(conn, "?")
        self._buffers.pop(conn, None)
        conn.close()
        self.log(f"motor: rod at {peer} went away ({why}); {len(self.boards)} connected")

    def send(self, command: str, wait: float = 2.0, connect_wait: float | None = None) -> list[str]:
        """Send one command line to every rod; return the reply lines seen within ``wait`` s.

        Until the first rod has shown up, a send waits up to ``connect_wait`` seconds (default:
        the ``connect_timeout`` given at construction) for one, so a forecast fired right after
        start-up is not lost while a Wi-Fi board is still between its reconnect attempts. Once
        a rod has been seen, a send with none connected is skipped at once, so a board that
        drops mid-demo never stalls the voice loop.
        """
        if not self.boards and not self._seen_a_board:
            timeout = self.connect_timeout if connect_wait is None else connect_wait
            if timeout > 0:
                self.log(f"motor: no rod yet; waiting up to {timeout:g} s before {command!r}")
                self.wait_for_board(timeout)
        with self._lock:
            self._remember(command.strip())
            if not self.boards:
                self.log(f"motor: no rod connected; skipped {command!r}")
                return []
            for conn in list(self.boards):
                try:
                    conn.sendall((command.strip() + "\n").encode())
                except OSError as exc:
                    self._drop(conn, exc.strerror or str(exc))
            self.log(f"motor> {command}")
            replies: list[str] = []
            answered: set[socket.socket] = set()
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and len(answered) < len(self.boards):
                ready, _, _ = select.select(list(self.boards), [], [], 0.1)
                for conn in ready:
                    try:
                        data = conn.recv(4096)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        self._drop(conn, exc.strerror or str(exc))
                        continue
                    if not data:
                        self._drop(conn, "peer closed")
                        continue
                    self._buffers[conn] += data
                    while b"\n" in self._buffers[conn]:
                        line, self._buffers[conn] = self._buffers[conn].split(b"\n", 1)
                        text = line.decode(errors="replace").strip()
                        if text:
                            replies.append(text)
                            answered.add(conn)
                            self.log(f"motor< {text}")
            return replies

    def _remember(self, command: str) -> None:
        """Keep what a rod that connects later must be told (call with the lock held)."""
        if command == "s":
            self._speed = self._mode = None
        elif command.isdigit():
            self._speed = command
        elif command in ("c", "f", "r"):
            self._mode = command

    def show(self, period_s: float | None) -> None:
        self.send(str(rpm_for(period_s)))
        self.send("c")

    def stop(self) -> None:
        self.send("s", connect_wait=0)  # quitting without a rod must not stall

    def close(self) -> None:
        with self._lock:
            for conn in list(self.boards):
                conn.close()
            self.boards.clear()
        self._server.close()


def open_motor(
    port: str | None,
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr),
) -> SerialMotor | NetMotor | None:
    """Open the motor port, or explain why not and carry on without one."""
    if not port:
        return None
    try:
        if port.startswith("tcp:"):
            return NetMotor(int(port[4:]), log=log)
        return SerialMotor(port, log=log)
    except OSError as exc:
        log(f"motor: cannot open {port} ({exc.strerror or exc}); running without the rod")
        return None

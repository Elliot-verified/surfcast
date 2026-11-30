"""Drive the kinetic wave rod: turn a surf forecast into a motor speed on the ESP32.

The ESP32 runs the bench-test sketch, which reads one-line commands over USB serial at
115200 baud: a number sets the speed in rpm (1 to 15), ``c`` runs continuously, ``s`` stops.
Only the standard library is used, so this works on the Pi without pyserial.
"""

from __future__ import annotations

import os
import select
import sys
import termios
import time
from collections.abc import Callable
from typing import Protocol

DEFAULT_PORT = "/dev/ttyUSB0"
MIN_RPM, MAX_RPM = 1, 15
BIG_WAVE_FT = 8.0  # anything this size or bigger spins the rod flat out


class Motor(Protocol):
    def show(self, height_ft: float) -> None: ...
    def stop(self) -> None: ...


def rpm_for(height_ft: float | None) -> int:
    """Map wave height to rod speed: flat seas crawl at 1 rpm, 8 ft and up run at 15 rpm."""
    if height_ft is None or height_ft <= 0:
        return MIN_RPM
    fraction = min(height_ft, BIG_WAVE_FT) / BIG_WAVE_FT
    return max(MIN_RPM, min(MAX_RPM, round(MIN_RPM + fraction * (MAX_RPM - MIN_RPM))))


class SerialMotor:
    """Talk to the sketch over a serial port without resetting the board (no DTR/RTS toggling)."""

    def __init__(self, port: str = DEFAULT_PORT, *, log: Callable[[str], None] = print) -> None:
        self.port = port
        self.log = log
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = attrs[1] = attrs[3] = 0  # raw input/output, no echo
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # 8N1, no flow control
        attrs[4] = attrs[5] = termios.B115200
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        time.sleep(0.2)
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

    def show(self, height_ft: float | None) -> None:
        self.send(str(rpm_for(height_ft)))
        self.send("c")

    def stop(self) -> None:
        self.send("s")

    def close(self) -> None:
        if self.fd >= 0:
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

"""Forward a local serial port to a surfcast running elsewhere (``listen --motor tcp:PORT``).

Run this on the machine the ESP32 is plugged into. It keeps the serial port open (so the
board is never reset), connects to the listener, copies bytes both ways, and reconnects
whenever the listener goes away.
"""

from __future__ import annotations

import os
import select
import socket
import sys
import time
from collections.abc import Callable

from surfcast.motor import open_serial, resolve_port


class SerialLost(OSError):
    """The USB serial device went away (unplugged, or the board was reset by another program)."""


def pump(serial_fd: int, sock: socket.socket) -> None:
    """Copy bytes between the serial port and the socket until one side goes away.

    Returns when the listener hangs up; raises SerialLost when the serial port does.
    """
    sock.setblocking(False)
    sock_fd = sock.fileno()
    while True:
        ready, _, _ = select.select([serial_fd, sock_fd], [], [], 1.0)
        if serial_fd in ready:
            try:
                data = os.read(serial_fd, 4096)
            except BlockingIOError:
                data = None
            except OSError as exc:
                raise SerialLost(str(exc)) from exc
            if data == b"":
                raise SerialLost("end of file")
            if data:
                sock.sendall(data)
        if sock_fd in ready:
            try:
                data = sock.recv(4096)
            except BlockingIOError:
                continue
            if not data:
                return  # listener hung up
            try:
                os.write(serial_fd, data)
            except OSError as exc:
                raise SerialLost(str(exc)) from exc


def run(
    port: str,
    host: str,
    tcp_port: int,
    *,
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr),
    retry: float = 2.0,
    once: bool = False,
) -> int:
    log(f"bridge: {port} <-> {host}:{tcp_port}")
    serial_fd = -1
    try:
        while True:
            if serial_fd < 0:
                try:
                    device = resolve_port(port)  # "usb" -> whatever is plugged in right now
                    serial_fd = open_serial(device)
                except OSError as exc:
                    log(f"bridge: cannot open {port} ({exc.strerror or exc}); waiting for it")
                    if once:
                        return 1
                    time.sleep(retry)
                    continue
                log(f"bridge: {device} open")
            try:
                sock = socket.create_connection((host, tcp_port), timeout=5)
            except OSError as exc:
                log(f"bridge: {host}:{tcp_port} not answering ({exc}); retrying")
                if once:
                    return 1
                time.sleep(retry)
                continue
            log("bridge: connected")
            try:
                pump(serial_fd, sock)
            except SerialLost as exc:
                log(f"bridge: {port} went away ({exc}); waiting for it to come back")
                os.close(serial_fd)
                serial_fd = -1
                if once:
                    return 1
            else:
                log("bridge: listener closed the link")
                if once:
                    return 0
            finally:
                sock.close()
            time.sleep(retry)
    except KeyboardInterrupt:
        return 0
    finally:
        if serial_fd >= 0:
            os.close(serial_fd)

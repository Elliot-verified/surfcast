from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from surfcast.client import SurfForecastClient

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def fake_fetcher():
    """Return a fetcher that serves recorded fixtures and logs requested URLs."""
    calls: list[str] = []

    def fetch(url: str) -> dict:
        calls.append(url)
        if url.startswith("https://marine-api.open-meteo.com"):
            return load("marine_malibu.json")
        if url.startswith("https://api.open-meteo.com"):
            return load("weather_malibu.json")
        raise AssertionError(f"unexpected URL {url}")

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


@pytest.fixture
def client(fake_fetcher) -> SurfForecastClient:
    return SurfForecastClient(fetcher=fake_fetcher)


@pytest.fixture
def sketch():
    """A pretend ESP32 on the other end of a pseudo-terminal, answering like the sketch."""
    master, slave = os.openpty()
    log: list[str] = []
    stop = threading.Event()

    def respond():
        buf = b""
        while not stop.is_set():
            try:
                buf += os.read(master, 64)
            except OSError:
                break
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                cmd = line.decode().strip()
                log.append(cmd)
                replies = {"c": "running; send s to stop", "s": "stopped", "f": "forward done"}
                reply = replies.get(cmd)
                if reply is None:
                    reply = f"rpm = {float(cmd):.2f}"
                os.write(master, (reply + "\r\n").encode())

    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    yield os.ttyname(slave), log
    stop.set()
    os.close(slave)
    os.close(master)


@pytest.fixture
def sketch_pty():
    """A bare pseudo-terminal pair: (master fd, slave path), with nothing answering."""
    master, slave = os.openpty()
    yield master, os.ttyname(slave)
    os.close(slave)
    try:
        os.close(master)
    except OSError:
        pass

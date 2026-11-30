"""The wave rod: wave height -> rpm, serial commands, and the CLI/listen wiring."""

from __future__ import annotations

import os
import threading

import pytest

from surfcast import motor, voice
from surfcast.cli import main


def test_rpm_scales_from_crawl_to_flat_out():
    assert motor.rpm_for(None) == 1
    assert motor.rpm_for(0) == 1
    assert motor.rpm_for(2) == 4
    assert motor.rpm_for(4) == 8
    assert motor.rpm_for(8) == 15
    assert motor.rpm_for(20) == 15
    heights = [0.5, 1, 2, 3, 5, 6, 8]
    rpms = [motor.rpm_for(h) for h in heights]
    assert rpms == sorted(rpms), "bigger waves never spin slower"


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


def test_serial_motor_sets_speed_then_runs(sketch):
    port, log = sketch
    seen: list[str] = []
    rod = motor.SerialMotor(port, log=seen.append)
    try:
        assert rod.send("5") == ["rpm = 5.00"]
        rod.show(3)  # 3 ft -> 6 rpm
        rod.stop()
    finally:
        rod.close()
    assert log == ["5", "6", "c", "s"]
    assert "motor> c" in seen and "motor< stopped" in seen


def test_open_motor_explains_a_missing_port(tmp_path):
    logs: list[str] = []
    assert motor.open_motor(None, log=logs.append) is None
    assert logs == []
    assert motor.open_motor(str(tmp_path / "nope"), log=logs.append) is None
    assert "cannot open" in logs[0] and "without the rod" in logs[0]


def test_motor_cli_sends_commands_and_height(sketch, capsys):
    port, log = sketch
    assert main(["motor", port, "10", "f", "--height", "4"]) == 0
    assert log == ["10", "f", "8", "c"]
    assert "4 ft waves -> 8 rpm" in capsys.readouterr().out


def test_motor_cli_fails_on_missing_port(tmp_path, capsys):
    assert main(["motor", str(tmp_path / "nope"), "s"]) == 1
    assert "cannot open" in capsys.readouterr().err


class FakeMotor:
    def __init__(self):
        self.calls: list[tuple[str, float | None]] = []

    def show(self, height_ft):
        self.calls.append(("show", height_ft))

    def stop(self):
        self.calls.append(("stop", None))


class Script:
    def __init__(self, *lines):
        self.lines = lines

    def transcribe(self, chunks):
        yield from self.lines


def test_listen_spins_the_rod_to_match_the_waves_and_stops_on_quit(client):
    rod = FakeMotor()
    rc = voice.listen(
        Script("what are the waves in rockaway", "quit"),
        iter([b""]),
        client,
        wake=None,
        motor=rod,
        out=lambda text: None,
        speak=lambda text: None,
    )
    assert rc == 0
    assert [c[0] for c in rod.calls] == ["show", "stop"]
    height = rod.calls[0][1]
    assert height is not None and 0 < height < 30


def test_listen_cli_opens_the_motor_port_and_stops_it_at_exit(monkeypatch, sketch, client):
    port, log = sketch

    class Rec:
        def __init__(self, model_dir=None, grammar=None, log=print):
            pass

        def transcribe(self, chunks):
            yield "hey surf rockaway beach"

    monkeypatch.setattr(voice, "VoskTranscriber", Rec)
    monkeypatch.setattr(voice, "mic_chunks", lambda device: iter([b""]))
    monkeypatch.setattr(voice, "make_speaker", lambda device, enabled, voice: lambda t: None)
    assert main(["listen", "--once", "--no-speak", "--motor", port], client=client) == 0
    assert log[1:] == ["c", "s"]  # rpm for the day's waves, run, then stop at exit
    assert 1 <= int(log[0]) <= 15

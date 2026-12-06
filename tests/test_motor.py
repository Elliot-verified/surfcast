"""The wave rod: wave height -> rpm, serial commands, and the CLI/listen wiring."""

from __future__ import annotations

from surfcast import motor, voice
from surfcast.cli import main


def test_rpm_is_one_turn_per_wave_period():
    assert motor.rpm_for(None) == 1
    assert motor.rpm_for(0) == 1
    assert motor.rpm_for(10) == 6  # a 10 s swell: one turn every 10 s
    assert motor.rpm_for(5) == 12
    assert motor.rpm_for(4) == 15
    assert motor.rpm_for(2) == 15  # capped at the sketch's maximum
    assert motor.rpm_for(60) == 1
    assert motor.rpm_for(90) == 1  # never slower than the sketch's minimum
    periods = [4, 5, 6, 8, 10, 12, 15, 20]
    rpms = [motor.rpm_for(p) for p in periods]
    assert rpms == sorted(rpms, reverse=True), "longer periods never turn faster"


def test_serial_motor_sets_speed_then_runs(sketch):
    port, log = sketch
    seen: list[str] = []
    rod = motor.SerialMotor(port, log=seen.append)
    try:
        assert rod.send("5") == ["rpm = 5.00"]
        rod.show(10)  # 10 s period -> 6 rpm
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
    assert main(["motor", port, "10", "f", "--period", "8"]) == 0
    assert log == ["10", "f", "8", "c"]  # 8 s period -> 8 rpm
    assert "8 s period -> 8 rpm" in capsys.readouterr().out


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


def test_listen_spins_the_rod_once_per_wave_and_stops_on_quit(client):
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
    period = rod.calls[0][1]
    assert period is not None and 3 < period < 25  # the fixture's wave period in seconds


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
    assert log[1:] == ["c", "s"]  # rpm for the day's wave period, run, then stop at exit
    assert 1 <= int(log[0]) <= 15


def test_ask_mode_spins_the_rod_and_stops_it_on_exit(sketch, capsys, client):
    port, log = sketch
    assert main(["ask", "rockaway beach", "--motor", port], client=client) == 0
    out = capsys.readouterr().out
    assert "Rockaway Beach" in out
    assert "Wave rod: one turn every" in out
    assert log[1:] == ["c", "s"] and 1 <= int(log[0]) <= 15

    log.clear()
    assert main(["--motor", port, "ask", "malibu"], client=client) == 0  # flag before the command
    assert log[1:] == ["c", "s"]


def test_ask_mode_without_a_rod_is_unchanged(capsys, client):
    assert main(["ask", "malibu"], client=client) == 0
    assert "Wave rod" not in capsys.readouterr().out


def test_usb_alias_picks_the_plugged_in_board(tmp_path, monkeypatch):
    patterns = (str(tmp_path / "ttyACM*"), str(tmp_path / "ttyUSB*"))
    assert motor.find_usb_port(patterns) is None
    (tmp_path / "ttyUSB0").touch()
    assert motor.find_usb_port(patterns) == str(tmp_path / "ttyUSB0")
    (tmp_path / "ttyACM0").touch()  # a native-USB board is the more likely rod: it wins
    assert motor.find_usb_port(patterns) == str(tmp_path / "ttyACM0")
    assert motor.usb_ports(patterns) == [str(tmp_path / "ttyACM0"), str(tmp_path / "ttyUSB0")]

    monkeypatch.setattr(motor, "USB_PATTERNS", patterns)
    assert motor.resolve_port("usb") == str(tmp_path / "ttyACM0")
    assert motor.resolve_port("USB") == str(tmp_path / "ttyACM0")
    assert motor.resolve_port("/dev/ttyUSB7") == "/dev/ttyUSB7"  # explicit ports are untouched
    assert motor.resolve_port("tcp:5555") == "tcp:5555"


def test_usb_alias_opens_the_sketch_it_finds(sketch, monkeypatch):
    port, log = sketch
    monkeypatch.setattr(motor, "USB_PATTERNS", (port,))
    seen: list[str] = []
    rod = motor.open_motor("usb", log=seen.append)
    assert isinstance(rod, motor.SerialMotor) and rod.port == port
    try:
        rod.show(10)
    finally:
        rod.close()
    assert log == ["6", "c"]
    assert seen[0] == f"motor: using {port}"


def test_usb_alias_without_a_board_runs_without_the_rod(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(motor, "USB_PATTERNS", (str(tmp_path / "ttyACM*"), str(tmp_path / "x*")))
    logs: list[str] = []
    assert motor.open_motor("usb", log=logs.append) is None
    assert logs == [
        f"motor: no ESP32 on USB (looked for {tmp_path}/ttyACM*, {tmp_path}/x* and the macOS "
        "names); running without the rod"
    ]
    assert main(["motor", "usb", "s"]) == 1
    assert "no ESP32 on USB" in capsys.readouterr().err


def test_motor_cli_accepts_usb(sketch, monkeypatch, capsys):
    port, log = sketch
    monkeypatch.setattr(motor, "USB_PATTERNS", (port,))
    assert main(["motor", "usb", "--period", "10"]) == 0
    assert log == ["6", "c"]
    assert f"motor: using {port}" in capsys.readouterr().err

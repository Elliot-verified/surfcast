"""The ESP32 on one machine, surfcast on another: motor over tcp: plus the serial bridge."""

from __future__ import annotations

import socket
import threading
import time

from surfcast import bridge, motor
from surfcast.cli import main


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("", 0))
        return probe.getsockname()[1]


def fake_board(port: int, answers: int, seen: list[str]) -> threading.Thread:
    """A pretend ESP32 that connects, answers ``answers`` commands like the sketch, and leaves."""

    def run():
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.settimeout(5)
            buf = b""
            done = 0
            while done < answers:
                data = sock.recv(64)
                if not data:
                    return
                buf += data
                while b"\n" in buf and done < answers:
                    line, buf = buf.split(b"\n", 1)
                    cmd = line.decode().strip()
                    seen.append(cmd)
                    reply = {"c": "running; send s to stop", "s": "stopped"}.get(cmd)
                    reply = reply or f"rpm = {float(cmd):.2f}"
                    sock.sendall((reply + "\r\n").encode())
                    done += 1

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_tcp_motor_talks_through_a_connected_bridge():
    port = free_port()
    logs: list[str] = []
    seen: list[str] = []
    rod = motor.open_motor(f"tcp:{port}", log=logs.append)
    assert isinstance(rod, motor.NetMotor)
    thread = fake_board(port, 3, seen)
    try:
        assert rod.wait_for_board(timeout=5)
        rod.show(15)  # 15 s period -> 4 rpm
        assert rod.send("s") == ["stopped"]
    finally:
        rod.close()
    thread.join(timeout=5)
    assert seen == ["4", "c", "s"]
    assert any("waiting for the rod" in line for line in logs)
    assert any("rod connected" in line for line in logs)


def test_tcp_motor_drives_every_connected_board_at_once():
    port = free_port()
    logs: list[str] = []
    seen_a: list[str] = []
    seen_b: list[str] = []
    rod = motor.NetMotor(port, log=logs.append)
    a = fake_board(port, 2, seen_a)
    b = fake_board(port, 2, seen_b)
    try:
        deadline = __import__("time").monotonic() + 5
        while len(rod.boards) < 2 and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.05)
        assert len(rod.boards) == 2
        assert sorted(rod.send("10")) == ["rpm = 10.00", "rpm = 10.00"]
        assert rod.send("s") == ["stopped", "stopped"]
    finally:
        rod.close()
    a.join(timeout=5)
    b.join(timeout=5)
    assert seen_a == ["10", "s"] and seen_b == ["10", "s"]
    assert any("(2 connected)" in line for line in logs)


def test_bridge_pumps_bytes_both_ways(sketch):
    serial_port, log = sketch
    tcp_port = free_port()
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", tcp_port))
    server.listen(1)
    logs: list[str] = []
    result: dict[str, int] = {}

    def run_bridge():
        result["rc"] = bridge.run(serial_port, "127.0.0.1", tcp_port, log=logs.append, once=True)

    thread = threading.Thread(target=run_bridge, daemon=True)
    thread.start()
    conn, _ = server.accept()
    conn.settimeout(5)
    conn.sendall(b"7\n")
    assert conn.recv(64).strip() == b"rpm = 7.00"
    conn.sendall(b"c\n")
    assert conn.recv(64).strip() == b"running; send s to stop"
    conn.close()
    server.close()
    thread.join(timeout=5)
    assert result["rc"] == 0
    assert log == ["7", "c"]
    assert any("connected" in line for line in logs)
    assert any("closed the link" in line for line in logs)


def test_bridge_reports_a_missing_serial_port_and_a_dead_listener(tmp_path):
    logs: list[str] = []
    assert bridge.run(str(tmp_path / "nope"), "127.0.0.1", 1, log=logs.append, once=True) == 1
    assert any("cannot open" in line for line in logs)


def test_bridge_cli_validates_the_target(capsys):
    assert main(["bridge", "/dev/null", "nonsense"]) == 2
    assert "HOST:PORT" in capsys.readouterr().err


def test_bridge_notices_the_serial_port_going_away(sketch_pty):
    """Unplugging the ESP32 must not crash the bridge; it reports it and waits for the port."""
    master, slave_name = sketch_pty
    tcp_port = free_port()
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", tcp_port))
    server.listen(1)
    logs: list[str] = []
    result: dict[str, int] = {}

    def run_bridge():
        result["rc"] = bridge.run(slave_name, "127.0.0.1", tcp_port, log=logs.append, once=True)

    thread = threading.Thread(target=run_bridge, daemon=True)
    thread.start()
    conn, _ = server.accept()
    import os

    os.close(master)  # the "USB cable" is pulled
    thread.join(timeout=5)
    conn.close()
    server.close()
    assert result["rc"] == 1
    assert any("went away" in line for line in logs)


def test_tcp_motor_survives_a_board_that_drops_and_reconnects():
    """A rebooting Wi-Fi board comes back without restarting surfcast, and while it is away
    a send is skipped instead of hanging the voice loop."""
    port = free_port()
    logs: list[str] = []
    seen: list[str] = []
    rod = motor.NetMotor(port, log=logs.append)
    try:
        first = fake_board(port, 1, seen)
        assert rod.wait_for_board(timeout=5)
        assert rod.send("5") == ["rpm = 5.00"]
        first.join(timeout=5)  # the board "reboots": its socket is gone
        assert rod.send("s") == []  # noticed, not hung
        assert rod.send("s") == []
        assert any("went away" in line for line in logs)
        assert any("skipped 's'" in line for line in logs)
        second = fake_board(port, 1, seen)
        assert rod.wait_for_board(timeout=5)
        assert rod.send("s") == ["stopped"]
        second.join(timeout=5)
    finally:
        rod.close()
    assert seen == ["5", "s"]
    assert sum("rod connected from" in line for line in logs) == 2


def test_tcp_motor_waits_for_the_first_board_before_sending():
    """A forecast fired right after start-up is not lost while the Wi-Fi board is still
    between reconnect attempts: the first send waits for a board instead of skipping."""
    port = free_port()
    logs: list[str] = []
    seen: list[str] = []
    rod = motor.NetMotor(port, log=logs.append, connect_timeout=5)
    try:
        threading.Timer(0.5, fake_board, args=(port, 2, seen)).start()
        assert rod.send("13") == ["rpm = 13.00"]
        assert rod.send("s") == ["stopped"]
    finally:
        rod.close()
    assert seen == ["13", "s"]
    assert any("waiting up to 5 s" in line for line in logs)
    assert not any("skipped" in line for line in logs)


def test_tcp_motor_stop_without_a_board_does_not_wait():
    """Quitting before any rod connected must not hang on the start-up wait."""
    port = free_port()
    logs: list[str] = []
    rod = motor.NetMotor(port, log=logs.append, connect_timeout=5)
    try:
        started = time.monotonic()
        rod.stop()
        assert time.monotonic() - started < 1
    finally:
        rod.close()
    assert any("skipped 's'" in line for line in logs)


def test_tcp_motor_tells_a_late_rod_the_current_speed():
    """A rod that connects after the forecast (slow Wi-Fi join, a reboot) is told the speed
    and mode the others already run at, so it does not idle until the next answer."""
    port = free_port()
    logs: list[str] = []
    seen_a: list[str] = []
    seen_b: list[str] = []
    seen_c: list[str] = []
    rod = motor.NetMotor(port, log=logs.append)
    try:
        a = fake_board(port, 3, seen_a)
        assert rod.wait_for_board(timeout=5)
        rod.show(6)  # 6 s period -> 10 rpm, continuous
        b = fake_board(port, 2, seen_b)  # joins late: caught up on connect, no send needed
        b.join(timeout=5)
        assert seen_b == ["10", "c"]
        assert any("told it 10 c" in line for line in logs)
        rod.stop()
        a.join(timeout=5)
        c = fake_board(port, 1, seen_c)  # joins after the stop: nothing to catch up on
        deadline = time.monotonic() + 5
        while sum("rod connected from" in line for line in logs) < 3:
            assert time.monotonic() < deadline, "the third board never connected"
            time.sleep(0.05)
        assert rod.send("s") == ["stopped"]  # a and b have left; only c answers
        c.join(timeout=5)
    finally:
        rod.close()
    assert seen_a == ["10", "c", "s"]
    assert seen_c == ["s"]

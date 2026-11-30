"""The ESP32 on one machine, surfcast on another: motor over tcp: plus the serial bridge."""

from __future__ import annotations

import socket
import threading

from surfcast import bridge, motor
from surfcast.cli import main


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("", 0))
        return probe.getsockname()[1]


def test_tcp_motor_talks_through_a_connected_bridge():
    port = free_port()
    logs: list[str] = []
    seen: list[str] = []

    def fake_bridge():
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            buf = b""
            while b"\n" not in buf or buf.count(b"\n") < 3:
                chunk = sock.recv(64)
                if not chunk:
                    break
                buf += chunk
                for line in buf.split(b"\n")[:-1]:
                    cmd = line.decode()
                    if cmd not in seen:
                        seen.append(cmd)
                        reply = {"c": "running; send s to stop", "s": "stopped"}.get(cmd)
                        reply = reply or f"rpm = {float(cmd):.2f}"
                        sock.sendall((reply + "\r\n").encode())

    thread = threading.Thread(target=fake_bridge, daemon=True)
    thread.start()
    rod = motor.SerialMotor(f"tcp:{port}", log=logs.append)
    try:
        rod.show(15)  # 15 s period -> 4 rpm
        assert rod.send("s") == ["stopped"]
    finally:
        rod.close()
    thread.join(timeout=5)
    assert seen == ["4", "c", "s"]
    assert any("waiting for the rod" in line for line in logs)
    assert any("rod connected" in line for line in logs)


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
    a send gives up quickly instead of hanging the voice loop."""
    port = free_port()
    logs: list[str] = []

    def board(answers: int):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.settimeout(5)
            for _ in range(answers):
                data = sock.recv(64)
                if not data:
                    return
                cmd = data.decode().strip()
                reply = "stopped" if cmd == "s" else f"rpm = {float(cmd):.2f}"
                sock.sendall((reply + "\r\n").encode())

    first = threading.Thread(target=board, args=(1,), daemon=True)
    first.start()
    rod = motor.SerialMotor(f"tcp:{port}", log=logs.append)
    try:
        assert rod.send("5") == ["rpm = 5.00"]
        first.join(timeout=5)  # the board "reboots": its socket is gone
        assert rod.send("s") == []  # noticed, not hung
        assert any("rod link lost" in line for line in logs)
        second = threading.Thread(target=board, args=(1,), daemon=True)
        second.start()
        assert rod.send("s") == ["stopped"]  # the new connection is picked up
        second.join(timeout=5)
    finally:
        rod.close()
    assert logs.count("motor: rod connected from 127.0.0.1") == 2


def test_tcp_motor_skips_commands_while_the_board_is_away(monkeypatch):
    port = free_port()
    logs: list[str] = []

    def board():
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            pass  # connects and leaves straight away

    threading.Thread(target=board, daemon=True).start()
    rod = motor.SerialMotor(f"tcp:{port}", log=logs.append)
    monkeypatch.setattr(rod, "_accept", lambda timeout=None: -1)  # nobody comes back
    try:
        assert rod.send("c") == []
        assert rod.send("s") == []
    finally:
        rod.close()
    assert any("skipped 's'" in line for line in logs)

"""Starting and stopping the demo from the public site: the Pi's little control API."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from surfcast import faceswap, remote
from surfcast.cli import build_parser, main

SLEEPER = "import signal, time; signal.signal(signal.SIGINT, lambda *a: exit(0)); time.sleep(60)"


def fake_launch(seen: list[list[str]]):
    def launch(args):
        seen.append(args)
        return subprocess.Popen([sys.executable, "-c", SLEEPER])

    return launch


@pytest.fixture
def demo_page():
    """A stand-in for the running demo's own page: serves one status document."""
    doc = {"spot": "Rockaway Beach", "height_ft": 4.1, "period_s": 4.55, "rpm": 13, "message": ""}
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._reply(200, doc)

        def do_POST(self):  # the page's /ask: it checks the spot name and answers in the background
            length = int(self.headers.get("Content-Length") or 0)
            spot = json.loads(self.rfile.read(length))["spot"]
            asked.append(spot)
            if spot == "atlantis":
                self._reply(400, {"error": "unknown spot 'atlantis'"})
            else:
                self._reply(202, {"asked": spot})

        def _reply(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    doc["asked"] = asked  # what the demo page was asked to answer, for the tests to check
    yield server.server_address[1], doc
    server.shutdown()
    server.server_close()


def call(port: int, path: str, body: dict | None = None, secret: str | None = None):
    headers = {}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=None
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"{}"), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}"), exc.headers


@pytest.fixture
def agent(demo_page, tmp_path):
    status_port, _ = demo_page
    launched: list[list[str]] = []
    marks = tmp_path / "marks"
    logs: list[str] = []
    agent = remote.Remote(
        "hush",
        ["--button", "23", "--web", str(status_port)],
        before=f"echo before >> {marks}",
        after=f"echo after >> {marks}",
        launch=fake_launch(launched),
        log=logs.append,
        allow_origin="https://example.test",
    )
    server = agent.serve(0)
    yield agent, server.server_address[1], launched, marks, logs
    agent.stop()
    server.shutdown()
    server.server_close()


def test_buttons_start_and_stop_the_demo(agent):
    agent, port, launched, marks, logs = agent
    status, body, headers = call(port, "/control")
    assert status == 200 and body["running"] is False and body["want"] == "stopped"
    assert headers["Access-Control-Allow-Origin"] == "https://example.test"

    status, body, _ = call(port, "/control", {"want": "running"}, secret="hush")
    assert status == 200 and body["running"] is True and body["want"] == "running"
    assert launched == [["--button", "23", "--web", launched[0][3]]]
    assert marks.read_text() == "before\n"

    status, body, _ = call(port, "/control", {"want": "running"}, secret="hush")
    assert status == 200 and len(launched) == 1  # already running: nothing new

    started = time.monotonic()
    status, body, _ = call(port, "/control", {"want": "stopped"}, secret="hush")
    assert status == 200 and body["running"] is False and time.monotonic() - started < 5
    assert marks.read_text() == "before\nafter\n"
    assert any("demo started" in line for line in logs) and any(
        "demo stopped" in line for line in logs
    )


def test_buttons_need_the_secret_and_a_valid_wish(agent):
    agent, port, launched, *_ = agent
    assert call(port, "/control", {"want": "running"})[0] == 401
    assert call(port, "/control", {"want": "running"}, secret="nope")[0] == 401
    assert call(port, "/control", {"want": "maybe"}, secret="hush")[0] == 400
    assert call(port, "/nothing")[0] == 404
    assert launched == [] and not agent.running


def test_status_proxies_the_running_demo_and_explains_when_stopped(agent, demo_page):
    agent, port, *_ = agent
    _, doc = demo_page
    status, body, _ = call(port, "/status.json")
    assert status == 200 and body["spot"] is None and body["message"] == remote.STOPPED_NOTE
    assert body["running"] is False

    agent.start()
    status, body, _ = call(port, "/status.json")
    assert body["spot"] == "Rockaway Beach" and body["rpm"] == 13 and body["running"] is True

    agent.stop()
    status, body, _ = call(port, "/status.json")
    assert body["spot"] == "Rockaway Beach"  # the last answer stays on the page
    assert body["message"] == remote.STOPPED_NOTE and body["running"] is False


def test_typed_spot_is_handed_to_the_running_demo(agent, demo_page):
    agent, port, *_ = agent
    _, doc = demo_page
    status, body, _ = call(port, "/ask", {"spot": "malibu"})  # no secret: anyone can ask
    assert status == 409 and body["error"] == remote.NOT_RUNNING

    agent.start()
    status, body, _ = call(port, "/ask", {"spot": " malibu "})
    assert status == 202 and body == {"asked": "malibu"}
    status, body, _ = call(port, "/ask", {"spot": "atlantis"})
    assert status == 400 and "atlantis" in body["error"]
    assert call(port, "/ask", {"spot": "  "}, secret="hush")[0] == 400
    assert call(port, "/ask", {"nothing": 1}, secret="hush")[0] == 400
    assert doc["asked"] == ["malibu", "atlantis"]


def test_preflight_lets_the_site_call_from_a_browser(agent):
    agent, port, *_ = agent
    request = urllib.request.Request(f"http://127.0.0.1:{port}/control", method="OPTIONS")
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 204
        assert "Authorization" in response.headers["Access-Control-Allow-Headers"]
        assert "POST" in response.headers["Access-Control-Allow-Methods"]


def test_watch_relaunches_a_demo_that_died_while_wanted(demo_page):
    launched: list[list[str]] = []
    agent = remote.Remote("hush", [], launch=fake_launch(launched), log=lambda t: None)
    agent.start()
    agent.proc.kill()
    agent.proc.wait()
    agent.watch()
    assert agent.running and len(launched) == 2
    agent.stop()
    agent.watch()  # nothing to do once stopped
    assert not agent.running and len(launched) == 2


def test_the_wish_survives_a_restart(demo_page, tmp_path):
    """After a reboot the service comes back; a demo that was running comes back with it."""
    state = tmp_path / "deep" / "remote.want"
    launched: list[list[str]] = []
    logs: list[str] = []
    first = remote.Remote(
        "hush", [], launch=fake_launch(launched), log=logs.append, state_file=state
    )
    assert first.remembered() is None and first.resume() is False  # nothing written yet
    assert not first.running

    first.start()
    assert state.read_text() == "running\n"
    first.proc.kill()  # the Pi loses power: no stop() ever runs
    first.proc.wait()

    second = remote.Remote(
        "hush", [], launch=fake_launch(launched), log=logs.append, state_file=state
    )
    assert second.remembered() == "running"
    assert second.resume() is True and second.running and len(launched) == 2
    assert any("bringing it back" in line for line in logs)

    second.stop()
    assert state.read_text() == "stopped\n"
    third = remote.Remote("hush", [], launch=fake_launch(launched), state_file=state)
    assert third.resume() is False and len(launched) == 2

    state.write_text("maybe\n")  # garbage is ignored
    assert third.remembered() is None
    unsaved = remote.Remote("hush", [], launch=fake_launch(launched))
    unsaved.start()
    assert unsaved.remembered() is None  # no state file: nothing to resume from
    unsaved.stop()


def test_remote_cli_takes_the_listen_arguments_after_a_double_dash():
    argv, listen_args = remote.split_listen_args(
        ["remote", "--port", "8081", "--after", "echo done", "--", "--button", "23"]
    )
    assert listen_args == ["--button", "23"]
    args = build_parser().parse_args(argv)
    assert args.command == "remote" and args.port == 8081 and args.after == "echo done"
    assert args.state == str(remote.DEFAULT_STATE_FILE)
    assert build_parser().parse_args(["remote", "--state", ""]).state == ""
    assert remote.split_listen_args(["ask", "malibu"]) == (["ask", "malibu"], [])
    assert remote.status_port_of(["--web", "8000", "--screen"]) == 8000
    assert remote.status_port_of(["--screen"]) is None


def test_remote_cli_needs_the_secret(monkeypatch, capsys):
    monkeypatch.delenv("SURFCAST_PUBLISH_SECRET", raising=False)
    assert main(["remote", "--", "--button", "23"]) == 2
    assert "SURFCAST_PUBLISH_SECRET" in capsys.readouterr().err


class StillPipeline:
    """A face-swap pipeline that needs no camera: the same tiny 'JPEG' every frame."""

    def next_frame(self):
        return "frame", None

    def capture(self):
        return None, None

    def swap(self, frame, target, image, face):
        return frame

    def encode(self, frame):
        return b"\xff\xd8" + frame.encode()


@pytest.fixture
def pro(demo_page):
    status_port, _ = demo_page
    stream = faceswap.Streamer(StillPipeline(), fps=100, idle_poll_s=0.01, log=lambda t: None)
    stream.start()
    agent = remote.Remote(
        "hush",
        ["--web", str(status_port)],
        launch=fake_launch([]),
        log=lambda t: None,
        stream=stream,
    )
    server = agent.serve(0)
    yield agent, server.server_address[1], stream
    agent.stop()
    stream.close()
    server.shutdown()
    server.server_close()


def test_the_face_swap_stream_is_served_next_to_the_api(pro):
    agent, port, stream = pro
    status, body, _ = call(port, "/status.json")
    assert body["faceswap"]["available"] is True and body["faceswap"]["watchers"] == 0

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/faceswap.mjpg", timeout=5) as response:
        assert response.headers["Content-Type"] == faceswap.MJPEG_CONTENT_TYPE
        assert response.readline().strip() == b"--surfcastframe"
        assert response.readline().strip() == b"Content-Type: image/jpeg"
        assert response.readline().strip() == b"Content-Length: 7"
        assert response.readline() == b"\r\n"
        assert response.read(7) == b"\xff\xd8frame"
        assert call(port, "/status.json")[1]["faceswap"]["watchers"] == 1

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/faceswap.jpg", timeout=5) as response:
        assert response.headers["Content-Type"] == "image/jpeg"
        assert response.read() == b"\xff\xd8frame"
    time.sleep(0.05)
    assert call(port, "/status.json")[1]["faceswap"]["watchers"] == 0


def test_without_a_stream_the_face_swap_routes_say_so(agent):
    agent, port, *_ = agent
    status, body, _ = call(port, "/faceswap.mjpg")
    assert status == 404 and "--faceswap" in body["error"]
    assert call(port, "/faceswap.jpg")[0] == 404
    assert call(port, "/status.json")[1]["faceswap"] == {"available": False}


def test_the_spot_list_is_public(agent):
    _, port, *_ = agent
    status, spots, _ = call(port, "/spots")
    assert status == 200
    slugs = [s["slug"] for s in spots]
    assert "malibu" in slugs and slugs == sorted(slugs)
    assert all(set(s) == {"slug", "name"} and s["name"] for s in spots)

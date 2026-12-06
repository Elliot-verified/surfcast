"""Starting and stopping the demo from the public site: the Pi-side agent."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from surfcast import remote
from surfcast.cli import build_parser

SLEEPER = "import signal, time; signal.signal(signal.SIGINT, lambda *a: exit(0)); time.sleep(60)"


@pytest.fixture
def site():
    """A stand-in for the site's /api/control: the page's wish plus what the Pi reported."""
    state = {"want": "stopped", "running": False}
    posts: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(state).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.headers.get("Authorization") != "Bearer hush":
                self.send_response(401)
                self.end_headers()
                return
            posts.append(body)
            state.update(body)
            self.do_GET()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/control", state, posts
    server.shutdown()
    server.server_close()


def fake_launch(seen: list[list[str]]):
    def launch(args):
        seen.append(args)
        return subprocess.Popen([sys.executable, "-c", SLEEPER])

    return launch


def test_remote_starts_and_stops_the_demo_as_the_page_asks(site, tmp_path):
    url, state, posts = site
    launched: list[list[str]] = []
    marks = tmp_path / "marks"
    logs: list[str] = []
    agent = remote.Remote(
        url,
        "hush",
        ["--button", "23"],
        before=f"echo before >> {marks}",
        after=f"echo after >> {marks}",
        launch=fake_launch(launched),
        log=logs.append,
    )
    agent.step()
    assert not agent.running and launched == []

    state["want"] = "running"
    agent.step()
    assert agent.running and launched == [["--button", "23"]]
    assert marks.read_text() == "before\n"
    assert posts[-1] == {"running": True}
    agent.step()  # still wanted: nothing new happens
    assert len(launched) == 1

    state["want"] = "stopped"
    started = time.monotonic()
    agent.step()
    assert not agent.running and time.monotonic() - started < 5
    assert marks.read_text() == "before\nafter\n"
    assert posts[-1] == {"running": False}
    assert any("demo started" in line for line in logs) and any(
        "demo stopped" in line for line in logs
    )


def test_remote_notices_the_demo_ending_by_itself(site):
    url, state, posts = site
    launched: list[list[str]] = []
    agent = remote.Remote(url, "hush", [], launch=fake_launch(launched), log=lambda t: None)
    state["want"] = "running"
    agent.step()
    agent.proc.kill()
    agent.proc.wait()
    agent.step()  # reports the death, then relaunches because the page still wants it
    assert posts[-2:] == [{"running": False}, {"running": True}]
    assert len(launched) == 2
    agent.stop()


def test_remote_complains_once_when_the_site_is_unreachable():
    logs: list[str] = []
    agent = remote.Remote("http://127.0.0.1:9/api/control", "hush", [], log=logs.append, timeout=1)
    agent.step()
    agent.step()
    assert len([line for line in logs if "cannot reach" in line]) == 1
    assert not agent.running


def test_remote_cli_takes_the_listen_arguments_after_a_double_dash():
    argv, listen_args = remote.split_listen_args(
        ["remote", "https://x.test/api/control", "--after", "echo done", "--", "--button", "23"]
    )
    assert listen_args == ["--button", "23"]
    args = build_parser().parse_args(argv)
    assert args.command == "remote" and args.control_url == "https://x.test/api/control"
    assert args.after == "echo done" and args.poll == 3.0
    assert remote.split_listen_args(["ask", "malibu"]) == (["ask", "malibu"], [])


def test_remote_cli_needs_the_secret(monkeypatch, capsys):
    monkeypatch.delenv("SURFCAST_PUBLISH_SECRET", raising=False)
    from surfcast.cli import main

    assert main(["remote", "https://x.test/api/control", "--", "--button", "23"]) == 2
    assert "SURFCAST_PUBLISH_SECRET" in capsys.readouterr().err

"""The live page: what the demo last answered, served over HTTP from the Pi."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from surfcast import screen, web
from surfcast.cli import main


def get(port: int, path: str) -> tuple[int, str, bytes]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read()


@pytest.fixture
def page():
    page = web.StatusPage(0, log=lambda text: None)  # port 0: any free one
    yield page
    page.close()


def test_page_starts_waiting_and_then_serves_the_answer(page):
    status, ctype, body = get(page.port, "/status.json")
    assert status == 200 and ctype == "application/json"
    state = json.loads(body)
    assert state["spot"] is None and state["message"] == web.WAITING

    page.show("Rockaway Beach, NY", 3.9, 5.1)
    state = json.loads(get(page.port, "/status.json")[2])
    assert state["spot"] == "Rockaway Beach" and state["spot_full"] == "Rockaway Beach, NY"
    assert state["height_ft"] == 3.9 and state["period_s"] == 5.1
    assert state["rpm"] == 12  # 60 / 5.1, rounded: one turn per wave
    assert state["message"] == "" and state["updated"]


def test_page_keeps_the_last_answer_under_a_message(page):
    page.show("Malibu (Surfrider)", 2.0, 10.0)
    page.message("Press the button, then say a surf spot.")
    state = json.loads(get(page.port, "/status.json")[2])
    assert state["message"] == "Press the button, then say a surf spot."
    assert state["spot"] == "Malibu" and state["rpm"] == 6


def test_page_serves_html_that_polls_the_json(page):
    status, ctype, body = get(page.port, "/")
    assert status == 200 and ctype.startswith("text/html")
    html = body.decode()
    assert "<html" in html and "/status.json" in html and "Kinetic Surf Report" in html
    with pytest.raises(urllib.error.HTTPError) as caught:
        get(page.port, "/nothing-here")
    assert caught.value.code == 404


def test_close_stops_serving():
    page = web.StatusPage(0, log=lambda text: None)
    port = page.port
    page.close()
    with pytest.raises((ConnectionError, urllib.error.URLError)):
        get(port, "/status.json")


def test_open_web_explains_a_busy_port_and_is_quiet_when_off():
    logs: list[str] = []
    assert web.open_web(None, log=logs.append) is None
    assert logs == []
    with socket.socket() as taken:
        taken.bind(("", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        assert web.open_web(port, log=logs.append) is None
    assert "running without the page" in logs[0]
    page = web.open_web(0, log=logs.append)
    try:
        assert page is not None and f":{page.port}/" in logs[1]
    finally:
        page.close()


class FakeScreen:
    def __init__(self):
        self.shown: list[tuple] = []
        self.messages: list[str] = []
        self.closed = False

    def show(self, name, height_ft, period_s):
        self.shown.append((name, height_ft, period_s))

    def message(self, text):
        self.messages.append(text)

    def close(self):
        self.closed = True


def test_combine_drives_every_screen_present():
    assert screen.combine(None, None) is None
    one = FakeScreen()
    assert screen.combine(None, one) is one
    other = FakeScreen()
    both = screen.combine(one, None, other)
    both.show("Rockaway Beach", 3.0, 6.0)
    both.message("hi")
    both.close()
    assert one.shown == other.shown == [("Rockaway Beach", 3.0, 6.0)]
    assert one.messages == other.messages == ["hi"]
    assert one.closed and other.closed


def test_ask_mode_puts_the_answer_on_the_page(monkeypatch, client):
    pitft = FakeScreen()
    monkeypatch.setattr(screen, "open_screen", lambda enabled, log=None: pitft if enabled else None)
    page = web.StatusPage(0, log=lambda text: None)
    opened: list[int] = []

    def fake_open_web(port, log=None):
        opened.append(port)
        return page

    monkeypatch.setattr(web, "open_web", fake_open_web)
    try:
        assert main(["--screen", "--web", "8000", "ask", "malibu"], client=client) == 0
        state = page.snapshot()
    finally:
        page.close()
    assert opened == [8000]
    assert pitft.shown[0][0] == "Malibu (Surfrider)" and pitft.closed
    assert state["spot"] == "Malibu" and state["height_ft"] is not None


@pytest.fixture
def site():
    """A stand-in for the public site's API: records every POST it gets."""
    posts: list[tuple[str, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            posts.append((self.headers.get("Authorization", ""), json.loads(body)))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/status", posts
    server.shutdown()
    server.server_close()


def wait_for(posts, count, timeout=5):
    deadline = time.monotonic() + timeout
    while len(posts) < count and time.monotonic() < deadline:
        time.sleep(0.02)
    return len(posts) >= count


def test_publisher_posts_each_answer_with_the_secret(site):
    url, posts = site
    logs: list[str] = []
    pub = web.Publisher(url, "hush", log=logs.append)
    pub.message("Press the button, then say a surf spot.")
    pub.show("Rockaway Beach, NY", 3.9, 5.1)
    assert wait_for(posts, 2)
    assert posts[0][0] == "Bearer hush" and posts[0][1]["message"].startswith("Press the button")
    assert posts[1][1]["spot"] == "Rockaway Beach" and posts[1][1]["rpm"] == 12
    pub.close()
    assert wait_for(posts, 3)
    assert posts[2][1]["message"] == web.FINISHED and posts[2][1]["spot"] == "Rockaway Beach"
    assert logs == []


def test_publisher_logs_a_failure_and_carries_on():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        port = taken.getsockname()[1]
    logs: list[str] = []
    pub = web.Publisher(f"http://127.0.0.1:{port}/api/status", "hush", log=logs.append, timeout=1)
    pub.show("Malibu", 2.0, 10.0)
    pub.close()  # waits for its own post
    deadline = time.monotonic() + 5
    while not logs and time.monotonic() < deadline:
        time.sleep(0.02)
    assert logs and "not published" in logs[0]


def test_open_publish_needs_a_url_and_a_secret(monkeypatch):
    logs: list[str] = []
    monkeypatch.delenv(web.SECRET_ENV, raising=False)
    assert web.open_publish(None, log=logs.append) is None
    assert logs == []
    assert web.open_publish("http://example.test/api/status", log=logs.append) is None
    assert web.SECRET_ENV in logs[0]
    monkeypatch.setenv(web.SECRET_ENV, "hush")
    pub = web.open_publish("http://example.test/api/status", log=logs.append)
    assert isinstance(pub, web.Publisher) and "example.test" in logs[1]


def test_listen_publishes_the_answer(monkeypatch, client, site):
    url, posts = site
    monkeypatch.setenv(web.SECRET_ENV, "hush")

    class Rec:
        def transcribe(self, chunks):
            yield "rockaway beach"

    pub = web.open_publish(url, log=lambda text: None)
    from surfcast import voice

    assert (
        voice.listen(
            Rec(), iter([b""]), client, wake=None, once=True, screen=pub, out=lambda t: None
        )
        == 0
    )
    pub.close()
    assert wait_for(posts, 2)
    assert posts[0][1]["spot"] == "Rockaway Beach" and posts[-1][1]["message"] == web.FINISHED

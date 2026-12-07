"""The live page: what the demo last answered, served over HTTP from the Pi."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

import pytest

from surfcast import screen, web
from surfcast.cli import main


def get(port: int, path: str) -> tuple[int, str, bytes]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read()


def post(port: int, path: str, body: bytes) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, json.loads(raw) if raw.startswith(b"{") else {}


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


def test_typed_spot_is_unavailable_until_something_answers_it(page):
    status, body = post(page.port, "/ask", b'{"spot": "malibu"}')
    assert status == 503 and body["error"] == web.NO_TYPING


def test_typed_spot_is_checked_then_answered(page):
    asked: list[str] = []

    def on_ask(spot: str) -> str | None:
        asked.append(spot)
        return "unknown spot 'atlantis'" if spot == "atlantis" else None

    page.on_ask = on_ask
    assert post(page.port, "/ask", b'{"spot": " malibu "}') == (202, {"asked": "malibu"})
    status, body = post(page.port, "/ask", b'{"spot": "atlantis"}')
    assert status == 400 and "atlantis" in body["error"]
    assert post(page.port, "/ask", b'{"spot": "  "}')[0] == 400
    assert post(page.port, "/ask", b"not json")[0] == 400
    assert post(page.port, "/ask", b'{"spot": 7}')[0] == 400
    assert post(page.port, "/elsewhere", b"{}")[0] == 404
    assert asked == ["malibu", "atlantis"]


def test_page_html_has_a_box_to_type_a_spot(page):
    html = get(page.port, "/")[2].decode()
    assert 'id="typed"' in html and "/ask" in html

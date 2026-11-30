"""The Pi's little screen: what it shows and how it degrades without the hardware."""

from __future__ import annotations

import sys
import types

import pytest

from surfcast import screen, voice
from surfcast.cli import main


def test_lines_for_name_size_and_period():
    assert screen.lines_for("Rockaway Beach, NY", 3.4, 9.6) == [
        "Rockaway Beach",
        "3.4 ft",
        "10 s period",
    ]
    assert screen.lines_for("Malibu (Surfrider)", None, None) == ["Malibu", "no wave data", ""]


@pytest.fixture
def stub_display(monkeypatch):
    """Stand-ins for board/digitalio/adafruit_rgb_display/PIL recording what gets drawn."""
    drawn: dict = {"texts": [], "images": 0}

    class Pin:
        def __init__(self, *a, **k):
            self.value = None

        def switch_to_output(self):
            pass

    class ST7789:
        def __init__(self, *a, **k):
            drawn["init"] = k

        def image(self, image, rotation):
            drawn["images"] += 1
            drawn["rotation"] = rotation

    class Font:
        def __init__(self, size):
            self.size = size

    class Draw:
        def __init__(self, image):
            pass

        def text(self, xy, text, font=None, fill=None):
            drawn["texts"].append(text)

    class ImageMod:
        @staticmethod
        def new(mode, size, colour):
            return object()

    backlight = Pin()

    def digital(pin):
        return backlight if pin == 22 else Pin()

    stubs = {
        "board": types.SimpleNamespace(SPI=lambda: None, D5=5, D25=25, D22=22),
        "digitalio": types.SimpleNamespace(DigitalInOut=digital),
        "adafruit_rgb_display": types.SimpleNamespace(st7789=types.SimpleNamespace(ST7789=ST7789)),
        "PIL": types.SimpleNamespace(
            Image=ImageMod,
            ImageDraw=types.SimpleNamespace(Draw=Draw),
            ImageFont=types.SimpleNamespace(truetype=lambda path, size: Font(size)),
        ),
    }
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    drawn["backlight_pin"] = backlight
    return drawn


def test_mini_pitft_draws_the_three_lines(stub_display):
    display = screen.MiniPiTFT()
    assert stub_display["backlight_pin"].value is True
    assert stub_display["init"]["width"] == 135 and stub_display["init"]["x_offset"] == 53
    display.show("Rockaway Beach, NY", 3.4, 9.6)
    assert stub_display["texts"] == ["Rockaway Beach", "3.4 ft", "10 s period"]
    assert stub_display["rotation"] == 90
    display.message("Press the button, then say a surf spot.")
    assert stub_display["texts"][3:] == ["Press the button, then", "say a surf spot."]
    display.close()
    assert stub_display["backlight_pin"].value is False


def test_open_screen_degrades_without_the_libraries(monkeypatch):
    monkeypatch.setitem(sys.modules, "board", None)
    logs: list[str] = []
    assert screen.open_screen(False, log=logs.append) is None
    assert logs == []
    assert screen.open_screen(True, log=logs.append) is None
    assert "surfcast[screen]" in logs[0]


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


def test_listen_puts_the_answer_on_the_screen(client):
    class Rec:
        def transcribe(self, chunks):
            yield "rockaway beach"

    display = FakeScreen()
    rc = voice.listen(
        Rec(), iter([b""]), client, wake=None, once=True, screen=display, out=lambda t: None
    )
    assert rc == 0
    name, height, period = display.shown[0]
    assert name == "Rockaway Beach" and height is not None and period is not None


def test_ask_mode_puts_the_answer_on_the_screen(monkeypatch, client):
    display = FakeScreen()
    monkeypatch.setattr(
        screen, "open_screen", lambda enabled, log=None: display if enabled else None
    )
    assert main(["--screen", "ask", "malibu"], client=client) == 0
    assert display.shown[0][0] == "Malibu (Surfrider)"
    assert display.closed

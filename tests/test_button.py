"""Button mode: speech is ignored until a press; the next thing said is the question."""

from __future__ import annotations

import sys
import types

import pytest

from surfcast import button, voice
from surfcast.cli import main


class FakeButton:
    def __init__(self, presses_before: set[int]):
        self.presses_before = presses_before  # utterance indexes that a press precedes
        self.on_press = None
        self.seen = 0

    def take(self) -> bool:
        self.seen += 1
        return (self.seen - 1) in self.presses_before


class Script:
    def __init__(self, *lines):
        self.lines = lines

    def transcribe(self, chunks):
        yield from self.lines


def test_speech_is_ignored_until_the_button_is_pressed(client):
    spoken: list[str] = []
    printed: list[str] = []
    push = FakeButton(presses_before={1})
    rc = voice.listen(
        Script("rockaway beach", "malibu", "[unk]", "pipeline"),
        iter([b""]),
        client,
        button=push,
        speak=spoken.append,
        out=printed.append,
    )
    assert rc == 0
    assert printed[0] == "Press the button, then say a surf spot."
    assert any("Malibu" in line for line in printed)
    assert not any("Rockaway" in line or "Pipeline" in line for line in printed)
    assert push.on_press is not None
    push.on_press()
    assert spoken[-1] == "Which spot?"


def test_gpio_button_wraps_gpiozero(monkeypatch):
    made = {}

    class StubButton:
        def __init__(self, pin, pull_up, **extra):
            made["pin"], made["pull_up"] = pin, pull_up
            assert not extra, "bounce_time breaks lgpio edge events on the Pi 5"
            self.when_pressed = None

        def close(self):
            made["closed"] = True

    monkeypatch.setitem(sys.modules, "gpiozero", types.SimpleNamespace(Button=StubButton))
    presses: list[str] = []
    push = button.GpioButton(17, on_press=lambda: presses.append("ding"))
    assert made == {"pin": 17, "pull_up": True}
    assert push.take() is False
    push._button.when_pressed()
    assert presses == ["ding"]
    assert push.take() is True and push.take() is False
    push.close()
    assert made["closed"]


def test_gpio_button_explains_missing_gpiozero(monkeypatch):
    monkeypatch.setitem(sys.modules, "gpiozero", None)
    with pytest.raises(RuntimeError, match="surfcast\\[button\\]"):
        button.GpioButton(17)


def test_listen_cli_wires_the_button(monkeypatch, capsys, client):
    class Rec:
        def __init__(self, model_dir=None, grammar=None, log=print):
            pass

        def transcribe(self, chunks):
            yield "rockaway beach"

    class StubGpio:
        def __init__(self, pin, on_press=None):
            self.pin, self.on_press, self.closed = pin, on_press, False

        def take(self):
            return True

        def close(self):
            self.closed = True

    made: list[StubGpio] = []

    def make(pin, on_press=None):
        made.append(StubGpio(pin, on_press))
        return made[-1]

    monkeypatch.setattr(voice, "VoskTranscriber", Rec)
    monkeypatch.setattr(voice, "mic_chunks", lambda device: iter([b""]))
    monkeypatch.setattr(voice, "make_speaker", lambda device, enabled, voice: lambda t: None)
    monkeypatch.setattr(button, "GpioButton", make)
    assert main(["listen", "--once", "--no-speak", "--button", "17"], client=client) == 0
    assert made[0].pin == 17 and made[0].closed
    assert "Rockaway Beach" in capsys.readouterr().out

    def broken(pin, on_press=None):
        raise RuntimeError("the button needs gpiozero")

    monkeypatch.setattr(button, "GpioButton", broken)
    assert main(["listen", "--once", "--no-speak", "--button", "17"], client=client) == 1
    assert "gpiozero" in capsys.readouterr().err

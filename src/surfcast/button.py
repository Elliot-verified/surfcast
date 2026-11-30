"""A push button on the Pi's GPIO header that starts a surf question.

Wire the button between a GPIO pin and any GND pin; the pin's internal pull-up does the rest.
Needs ``surfcast[button]`` (gpiozero + lgpio) on the Pi; everything else runs without it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Protocol


class Button(Protocol):
    on_press: Callable[[], None] | None

    def take(self) -> bool:
        """True once per press since the last call."""
        ...


class GpioButton:
    def __init__(self, pin: int, on_press: Callable[[], None] | None = None) -> None:
        try:
            from gpiozero import Button as _Button
        except ImportError as exc:  # pragma: no cover - exercised via monkeypatch in tests
            raise RuntimeError(
                "the button needs gpiozero: pip install 'surfcast[button]' on the Pi"
            ) from exc
        self.pin = pin
        self.on_press = on_press
        self._pressed = threading.Event()
        # No bounce_time: with the lgpio backend on a Pi 5 it silences when_pressed entirely.
        # A bouncy press just sets the event twice, which take() already collapses.
        self._button = _Button(pin, pull_up=True)
        self._button.when_pressed = self._handle

    def _handle(self) -> None:
        self._pressed.set()
        if self.on_press:
            self.on_press()

    def take(self) -> bool:
        was_pressed = self._pressed.is_set()
        self._pressed.clear()
        return was_pressed

    def close(self) -> None:
        self._button.close()

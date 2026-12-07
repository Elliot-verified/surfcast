"""The Pi's little screen: spot name, wave height and period for the day.

Written for the Adafruit Mini PiTFT 1.14" (ST7789, 135x240, landscape) on a Raspberry Pi,
which is what ``screen_boot_script.py`` on the Pi drives. Needs ``surfcast[screen]``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any, Protocol

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


class Screen(Protocol):
    def show(self, name: str, height_ft: float | None, period_s: float | None) -> None: ...
    def message(self, text: str) -> None: ...
    def close(self) -> None: ...


def lines_for(name: str, height_ft: float | None, period_s: float | None) -> list[str]:
    """The three lines the screen shows: name, size, period."""
    short = name.split(" (")[0].split(",")[0]
    size = "no wave data" if height_ft is None else f"{height_ft:.1f} ft"
    period = "" if period_s is None else f"{period_s:.0f} s period"
    return [short, size, period]


class MiniPiTFT:
    WIDTH, HEIGHT = 240, 135  # landscape

    def __init__(self) -> None:
        try:
            import board
            import digitalio
            from adafruit_rgb_display import st7789
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as exc:  # pragma: no cover - exercised via monkeypatch in tests
            raise RuntimeError(
                "the screen needs the Adafruit display libraries:"
                " pip install 'surfcast[screen]' on the Pi"
            ) from exc
        self._Image, self._Draw = Image, ImageDraw
        self._display = st7789.ST7789(
            board.SPI(),
            cs=digitalio.DigitalInOut(board.D5),
            dc=digitalio.DigitalInOut(board.D25),
            rst=None,
            baudrate=64_000_000,
            width=135,
            height=240,
            x_offset=53,
            y_offset=40,
        )
        self._backlight = digitalio.DigitalInOut(board.D22)
        self._backlight.switch_to_output()
        self._backlight.value = True
        self._big = ImageFont.truetype(FONT_BOLD, 30)
        self._medium = ImageFont.truetype(FONT, 26)
        self._small = ImageFont.truetype(FONT, 18)

    def _paint(self, lines: list[tuple[str, Any, tuple[int, int, int]]]) -> None:
        image = self._Image.new("RGB", (self.WIDTH, self.HEIGHT), (0, 0, 0))
        draw = self._Draw.Draw(image)
        y = 6
        for text, font, colour in lines:
            draw.text((8, y), text, font=font, fill=colour)
            y += font.size + 10
        self._display.image(image, 90)

    def show(self, name: str, height_ft: float | None, period_s: float | None) -> None:
        name_line, size_line, period_line = lines_for(name, height_ft, period_s)
        self._paint(
            [
                (name_line, self._big, (255, 255, 255)),
                (size_line, self._medium, (80, 200, 255)),
                (period_line, self._medium, (255, 200, 80)),
            ]
        )

    def message(self, text: str) -> None:
        words, lines, line = text.split(), [], ""
        for word in words:  # naive wrap at ~22 characters
            if len(line) + len(word) + 1 > 22:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
        self._paint([(line, self._small, (200, 200, 200)) for line in lines[:4]])

    def close(self) -> None:
        self._backlight.value = False


class MultiScreen:
    """Several screens driven as one: the Pi's display and the live web page, say."""

    def __init__(self, *screens: Screen) -> None:
        self.screens = list(screens)

    def show(self, name: str, height_ft: float | None, period_s: float | None) -> None:
        for each in self.screens:
            each.show(name, height_ft, period_s)

    def message(self, text: str) -> None:
        for each in self.screens:
            each.message(text)

    def close(self) -> None:
        for each in self.screens:
            each.close()


def leaves(screen: Screen | None) -> list[Screen]:
    """The real screens behind ``screen``: itself, or each one inside a combined screen."""
    if screen is None:
        return []
    return list(getattr(screen, "screens", [screen]))


def combine(*screens: Screen | None) -> Screen | None:
    """Whatever screens are present, as one (or None when there are none)."""
    present = [each for each in screens if each is not None]
    if not present:
        return None
    if len(present) == 1:
        return present[0]
    return MultiScreen(*present)


def open_screen(
    enabled: bool,
    log: Callable[[str], None] = lambda text: print(text, file=sys.stderr),
) -> MiniPiTFT | None:
    if not enabled:
        return None
    try:
        return MiniPiTFT()
    except (RuntimeError, OSError, ValueError) as exc:
        log(f"screen: {exc}; running without the screen")
        return None

# surfcast

A small command-line tool that pulls surf forecast data for any surf spot:
wave height, swell height/period/direction, and wind.

Data comes from the free [Open-Meteo](https://open-meteo.com/) marine and
weather APIs. No API key required. Zero runtime dependencies (voice mode
optionally adds [Vosk](https://alphacephei.com/vosk/) for offline speech recognition).

## Install

```bash
pip install git+https://github.com/Elliot-verified/surfcast.git
```

Or for development:

```bash
git clone https://github.com/Elliot-verified/surfcast.git
cd surfcast
pip install -e ".[dev]"
```

## Usage

Just run `surfcast` and it will ask you where:

```
$ surfcast
Where do you want to know the surf forecast? rockaway beach nyc

Here is the surf forecast for Rockaway Beach:

Rockaway Beach  (40.5790, -73.8360)  tz=America/New_York  source=open-meteo
Time       Waves  Swell  Period  Swell dir  Wind    Wind dir
---------  -----  -----  ------  ---------  ------  --------
Wed 06:00  2.6ft  2.3ft  9s      ESE        6.2kt   N
...

Where do you want to know the surf forecast?
```

Spot names are matched loosely: slugs, full names, nearby cities and nicknames
all work ("rockaway beach nyc", "pipe", "sf", "nazare"). Press Enter on an
empty line or type `quit` to finish.

Or skip the question and pass the place directly:

```bash
surfcast ask rockaway beach nyc
surfcast ask "north shore oahu" --days 5
```

## Voice mode

On a Raspberry Pi (or any Linux box) with a microphone and speaker, surfcast
can answer spoken questions with a short surf report:

```bash
pip install "surfcast[voice]"      # adds vosk (offline speech recognition) and piper-tts (natural voice)
sudo apt install alsa-utils ffmpeg # mic capture and playback, audio file decoding

surfcast listen
# Listening. Ask "what are the waves in rockaway?" or say "hey surf" and a spot name.
# Heard: what are the waves in rockaway new york
# Here is the surf forecast for Rockaway Beach: ...
# Here's Rockaway Beach today. It's looking fun sized, 3 to 4 feet and holding steady,
# from a 3 foot east swell at 9 seconds. Wind is light, around 5 knots out of the west.
# Should be a fun one.
```

Any question that mentions waves, surf, swell or a forecast is answered
straight away; anything else needs the wake phrase first. Add "tomorrow" to
hear the next day. The first run downloads a ~40 MB English speech model and a
~60 MB voice to `~/.cache/surfcast`. Everything runs offline except the
forecast request itself. Recognition is constrained to the spot catalogue and
a few question words, so even a small model gets names like "Teahupo'o" right.
Useful flags:

```bash
surfcast listen --mic plughw:2,0 --speaker plughw:3,0   # pick ALSA devices (see arecord -l / aplay -l)
surfcast listen --voice en_US-amy-medium                 # another Piper voice (or a path to a .onnx file)
surfcast listen --no-wake                                # answer any speech, no "hey surf" needed
surfcast listen --wake "ok waves"                        # custom wake phrase
surfcast listen --no-speak --once                        # print only, exit after one forecast
surfcast listen --audio clip.wav                         # transcribe a recording instead of the mic
```

Without `piper-tts` installed, surfcast falls back to `espeak-ng` if present.
Say "quit" to stop.

### Push button

For a display, wire a push button between a GPIO pin and GND on the Pi and
surfcast waits for a press instead of a wake phrase. The press asks "Which
spot?" and the next thing said is the question.

```bash
pip install "surfcast[button]"                  # gpiozero + lgpio (Raspberry Pi only)
surfcast listen --button 17 --motor usb          # BCM pin 17 (header pin 11) to GND
```

Add `--default-spot rockaway` and a name it doesn't know, or eight seconds
of silence after the press, gets Rockaway's report instead of an apology
(`--answer-after` changes the wait). `--screen` puts the spot, wave height
and period on an Adafruit Mini PiTFT after each answer (`pip install
"surfcast[screen]"`). Both also work in text mode: `surfcast --screen
--default-spot rockaway` answers for Rockaway when you just press Enter.

### Kinetic wave rod

The simplest build needs no soldering at all: an ESP32 plugged into the Pi
over its USB-C socket, running
[`hardware/wave_motor_usb/wave_motor_usb.ino`](hardware/wave_motor_usb/wave_motor_usb.ino).
That one cable carries both the power and the commands. The 28BYJ-48 (the
5 V one that comes with a ULN2003 board) runs off the ESP32's 5V/VIN pin, so
every connection is a Dupont jumper:

| ULN2003 | ESP32 |
|---------|-------|
| IN1, IN2, IN3, IN4 | GPIO 16, 17, 18, 19 |
| + | 5V / VIN |
| - | GND |

Upload the sketch once from the Arduino IDE, plug the board into the Pi, and
surfcast turns the rod once per wave after each answer: a 10 s swell is 6 rpm,
a 5 s chop is 12 rpm, within the sketch's 1 to 15 rpm. `--motor usb` finds the
board wherever it shows up (`/dev/ttyUSB0` for a classic ESP32 dev kit,
`/dev/ttyACM0` for an ESP32-S3/C3 with a native USB port, the `/dev/cu.*`
names on a Mac); a path works too. No extra packages are needed. If the Pi
goes quiet for ten minutes the board stops the rod by itself.

```bash
surfcast --motor usb                            # ask for a beach, show the forecast, spin the rod
surfcast listen --motor usb                     # the same by voice
surfcast motor usb --period 8                   # bench test: spin as if the wave period were 8 s
surfcast motor /dev/ttyUSB0 10 f r s            # raw sketch commands: 10 rpm, forward, reverse, stop
```

With `--motor tcp:5555` surfcast waits for the rod to connect over the
network instead of opening a serial port. Two things can connect:

- `surfcast bridge` on whatever machine the ESP32 is plugged into (say, a
  laptop with the only cable that fits):

  ```bash
  surfcast listen --button 23 --motor tcp:5555                  # on the Pi
  surfcast bridge usb 10.56.130.14:5555                         # on the laptop with the ESP32
  ```

- the ESP32 itself over Wi-Fi (as many boards as you like: every one that
  connects gets the same commands, so several rods move together), running
  [`hardware/wave_motor_wifi/wave_motor_wifi.ino`](hardware/wave_motor_wifi/wave_motor_wifi.ino).
  This one drives the 12 V motor from its own supply, so it involves some
  soldering. Fill in the Wi-Fi name and password at the top, upload once over
  USB, and from then on the board only needs power: it finds the Pi by name
  (`raspberrypi.local`), connects to port 5555, reconnects by itself, and stops
  the rod if the Pi goes away.

Both sketches take the same one-line commands, so surfcast does not care
which one is on the board.

The scripted commands below are still there for exact control and
machine-readable output:

```bash
# 3-day forecast for a built-in spot (daylight hours only)
surfcast forecast --spot malibu

# any coordinates, 5 days, every hour
surfcast forecast --lat 33.38 --lon -117.59 --name "Lowers" --days 5 --all-hours

# machine-readable output
surfcast forecast --spot pipeline --format json
surfcast forecast --spot pipeline --format csv > pipeline.csv

# list built-in spots
surfcast spots
```

Example table output:

```
Malibu (Surfrider)  (34.0356, -118.6775)  tz=America/Los_Angeles  source=open-meteo
Time       Waves  Swell  Period  Swell dir  Wind    Wind dir
---------  -----  -----  ------  ---------  ------  --------
Tue 06:00  3.9ft  3.3ft  13s     W          3.5kt   SSW
Tue 07:00  4.1ft  3.4ft  13.5s   W          4.3kt   SSW
...
```

Heights are shown in feet and wind in knots in the table; JSON and CSV output
include both metric source values and converted fields.

## Use as a library

```python
from surfcast import fetch_forecast, Spot

spot = Spot("Trestles", 33.3828, -117.5886)
forecast = fetch_forecast(spot, days=2)
for hour in forecast.daylight():
    print(hour.time, hour.swell_height_ft, hour.swell_period_s, hour.swell_compass)
```

`SurfForecastClient` accepts a custom `fetcher` callable, so you can plug in
caching or a different HTTP library without touching the parsing code.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
```

Tests run entirely offline against recorded fixtures in `tests/fixtures/`.

## Notes

- Open-Meteo marine data is model output (not buoy observations) and is free for
  non-commercial use. See their [terms](https://open-meteo.com/en/terms).
- Forecasts cover 1 to 16 days.
- The wind forecast comes from a separate endpoint and is aligned to the marine
  series by timestamp. Hours without wind data show `-`.

## License

MIT

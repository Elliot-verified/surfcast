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
surfcast listen --button 17 --motor /dev/ttyUSB0 # BCM pin 17 (header pin 11) to GND
```

Add `--default-spot rockaway` and a name it doesn't know, or eight seconds
of silence after the press, gets Rockaway's report instead of an apology
(`--answer-after` changes the wait). `--screen` puts the spot, wave height
and period on an Adafruit Mini PiTFT after each answer (`pip install
"surfcast[screen]"`). Both also work in text mode: `surfcast --screen
--default-spot rockaway` answers for Rockaway when you just press Enter.

### Live page

`--web 8000` serves one page from whatever machine runs surfcast. Open
`http://<that machine>:8000/` on anything sharing its network (a phone on
the same hotspot, a laptop, a TV browser) and it shows the spot the demo
last answered, the day's wave height and period, and the speed the wave
rods are turning at, refreshed within two seconds of each answer. Before
the first answer it shows what the demo is waiting for. The same data is
at `/status.json` if you want to build something else on it.

```bash
surfcast listen --button 23 --motor tcp:5555 --screen --web 8000   # Pi screen and web page together
surfcast ask --web 8000                                            # ask mode, page only
```

The same page also lives on the public internet at
<https://kinetic-surf-report.vercel.app/>, for people who are not on the
Pi's network. The Pi cannot be reached from outside, so it pushes instead:
`--publish https://kinetic-surf-report.vercel.app/api/status` posts each
answer to the site, which keeps only the latest one. The secret the site
expects goes in the `SURFCAST_PUBLISH_SECRET` environment variable (on the
Pi it is in `~/.config/surfcast/publish_secret`). A post that fails is
logged and skipped, so no internet on the Pi never stalls the demo. After
ten minutes without a new answer the page says the demo is not running.

```bash
SURFCAST_PUBLISH_SECRET=$(cat ~/.config/surfcast/publish_secret) \
  surfcast listen --button 23 --motor tcp:5555 --screen --web 8000 \
  --publish https://kinetic-surf-report.vercel.app/api/status
```

The site itself is the `site/` folder: a static page and two Vercel
functions, `api/status.js` (the latest answer) and `api/control.js` (the
start/stop mailbox), both keeping their data in Vercel Blob. Deploy it with
`vercel deploy --prod` from that folder; it needs the `DEMO_SECRET`
environment variable and a connected Blob store.

### Starting and stopping from the site

The page has Start and Stop buttons (they ask for the demo secret once and
remember it in the browser). The Pi cannot be reached from the internet, so
`surfcast remote` on the Pi polls the site every few seconds and does what
the buttons asked: it launches `surfcast listen` with the arguments given
after `--`, interrupts it on Stop (so the rods stop and the page gets a
"finished" note), runs the optional `--before` / `--after` commands around
it, and reports back whether the demo is running so the page can show
"Pi: online" and the current state.

```bash
SURFCAST_PUBLISH_SECRET=$(cat ~/.config/surfcast/publish_secret) \
  surfcast remote https://kinetic-surf-report.vercel.app/api/control \
  --before "sudo -n systemctl stop piscreen" --after "sudo -n systemctl start piscreen" \
  -- --button 23 --motor tcp:5555 --default-spot rockaway --screen --web 8000 \
     --publish https://kinetic-surf-report.vercel.app/api/status \
     --mic plughw:2,0 --speaker plughw:3,0
```

On the Pi this runs as the `surfcast-remote` systemd service (unit in
`hardware/surfcast-remote.service`), so the buttons work from boot. While
it runs, start the demo from the page rather than by hand, or the two will
fight over the button pins and the rod port.

### Kinetic wave rod

Plug an ESP32 running the wave-motor sketch into USB and surfcast turns the
rod once per wave after each answer: a 10 s swell is 6 rpm, a 5 s chop is
12 rpm, within the sketch's 1 to 15 rpm. No extra packages are needed.

```bash
surfcast --motor /dev/ttyUSB0                   # ask for a beach, show the forecast, spin the rod
surfcast listen --motor /dev/ttyUSB0            # the same by voice
surfcast motor /dev/ttyUSB0 --period 8          # bench test: spin as if the wave period were 8 s
surfcast motor /dev/ttyUSB0 10 f r s            # raw sketch commands: 10 rpm, forward, reverse, stop
```

With `--motor tcp:5555` surfcast waits for the rod to connect over the
network instead of opening a serial port. The first command gives a rod up
to eight seconds to show up (a Wi-Fi board retries every three), so a
forecast asked for right after start-up still reaches it. Two things can
connect:

- `surfcast bridge` on whatever machine the ESP32 is plugged into (say, a
  laptop with the only cable that fits):

  ```bash
  surfcast listen --button 23 --motor tcp:5555                  # on the Pi
  surfcast bridge /dev/cu.usbserial-0001 10.56.130.14:5555      # on the laptop with the ESP32
  ```

- the ESP32 itself over Wi-Fi (as many boards as you like: every one that
  connects gets the same commands, so several rods move together), running
  [`hardware/wave_motor_wifi/wave_motor_wifi.ino`](hardware/wave_motor_wifi/wave_motor_wifi.ino).
  Fill in the Wi-Fi name and password at the top, upload once over USB, and
  from then on the board only needs power: it finds the Pi by name
  (`raspberrypi.local`), connects to port 5555, reconnects by itself, and stops
  the rod if the Pi goes away. To check which boards are on the network and
  reaching the Pi, run `python3 hardware/check_rods.py` on the laptop (it pings
  the hotspot, then listens on the Pi for 15 s and reports every board that
  connects).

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

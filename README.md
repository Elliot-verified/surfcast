# surfcast

A small command-line tool that pulls surf forecast data for any surf spot:
wave height, swell height/period/direction, and wind.

Data comes from the free [Open-Meteo](https://open-meteo.com/) marine and
weather APIs. No API key required. Zero runtime dependencies (voice mode
optionally adds [Vosk](https://alphacephei.com/vosk/) for offline speech recognition,
and the face-swap stream adds OpenCV).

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
<https://kinetic-surf-report.vercel.app/>, with Start and Stop buttons, for
people who are not on the Pi's network. It is a static page (the `site/`
folder, deployed with `vercel deploy --prod` from there) that talks straight
to the Pi: `surfcast remote` on the Pi serves a small API on port 8080, and
[Tailscale Funnel](https://tailscale.com/kb/1223/funnel) gives that port a
stable public HTTPS address from whatever network the Pi is on. Nothing is
stored on the site and nothing polls a server, so there are no usage limits
to run into. The page shows "Pi: offline" whenever the Pi is unreachable.

### Starting and stopping from the site

The page's Start and Stop buttons ask for the demo secret once (remembered
in the browser) and send it to the Pi's API. The spot box needs no secret:
anyone on the page can type a spot (the box suggests the ones the demo knows
and keeps the last few as one-tap buttons), and only known spots are
accepted. A spot typed while another is being answered waits its turn; only
the newest one waits, so a burst of typing does not queue up. `surfcast remote` launches
`surfcast listen` with the arguments given after `--`, interrupts it on
Stop (so the rods stop), runs the optional `--before` / `--after` commands
around it, and relaunches it if it dies while wanted. It writes the last
wish ("running" or "stopped") to `~/.config/surfcast/remote.want`, so after
a reboot or a service restart a demo that was running comes straight back
without anyone pressing Start (`--state ""` turns that off). Its
`/status.json` proxies the running demo's own page, so the public page
shows the same spot, height, period and rod speed.

```bash
SURFCAST_PUBLISH_SECRET=... surfcast remote --port 8080 \
  --before "sudo -n systemctl stop piscreen" --after "sudo -n systemctl start piscreen" \
  -- --button 23 --motor tcp:5555 --default-spot rockaway --screen --web 8000 \
     --mic plughw:2,0 --speaker plughw:3,0
```

On the Pi this runs as the `surfcast-remote` systemd service (unit in
`hardware/surfcast-remote.service`, secret in
`~/.config/surfcast/remote.env`), and `tailscale funnel --bg 8080` exposes
it once and survives reboots. While the service runs, start the demo from
the page rather than by hand, or the two will fight over the button pins
and the rod port.

### Surf like a pro (face swap)

Plug a USB webcam into the Pi and the demo can put the face of whoever is
standing in front of it onto a surfer riding a wave. The clip loops; while
nobody is in front of the camera it plays untouched, and as soon as a face
shows up it gets the ride. The result is a video stream the public page
shows next to the report. Nothing is recorded or stored anywhere: a webcam
frame lives in memory only for the one output frame it goes into, and the
camera is not even read while nobody is watching the stream. Only use it
with people who are actually standing in front of the demo's webcam.

The surfer clip lives in `hardware/faceswap/` with its source and licence
in `hardware/faceswap/SOURCE.md`. It needs OpenCV and numpy, which are the
only non-standard-library packages in the project:

```bash
pip install "surfcast[faceswap]"     # opencv-python-headless and numpy (on the Pi: into .venv)
```

(`sudo apt install python3-opencv` works too, but only for a venv created
with `--system-site-packages`; the Pi's `.venv` is not, so use pip there.)

The surfer's face is found once, offline, and saved next to the clip, so the
Pi only has to find the one live face. The saved track for the bundled clip
is in the repo; redo it only if you swap the clip. Do it on a laptop with
MediaPipe installed (`pip install "surfcast[prepare]"`): surf footage is
tilted, wide-angle and covered in spray, and OpenCV's own face detector,
which is used when MediaPipe is missing, finds the surfer in a fifth of the
frames where MediaPipe finds him in nearly all of them.

```bash
surfcast faceswap --prepare hardware/faceswap/surfer.mp4   # writes hardware/faceswap/surfer.json
```

To try it on its own, plug the webcam in, find it, and start the stream:

```bash
ls /dev/video*                     # the webcam is usually /dev/video0 (the Pi's own
                                   # video19 and up are not cameras); v4l2-ctl --list-devices names them
surfcast faceswap hardware/faceswap/surfer.mp4 --camera /dev/video0 --port 8090
```

Then open `http://<the Pi>:8090/` on anything on the same network and stand
in front of the camera. The stream itself is `/faceswap.mjpg` (an MJPEG
stream any `<img>` tag can show) and one frame of it is `/faceswap.jpg`.
`--fps 12` and `--width 640` are the defaults and keep a Pi 5 comfortable
alongside the voice demo; the clip is found with OpenCV's bundled face and
eye detectors, the webcam face is turned and scaled so its eyes land on the
surfer's, and it is blended in with a feathered edge and the clip's colours.

For the public page, give `surfcast remote` the clip and it serves the same
stream from its own port, so Tailscale Funnel already publishes it:

```bash
surfcast remote --port 8080 --faceswap hardware/faceswap/surfer.mp4 --faceswap-camera /dev/video0 -- ...
```

`/status.json` then carries a `faceswap` entry (`available`, `face`, `fps`,
`watchers`) and the page shows the stream next to the report, or a note
while it connects, and hides it when the Pi or the stream is off. The
systemd unit in `hardware/surfcast-remote.service` has the flags in place.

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

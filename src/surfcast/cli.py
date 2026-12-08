"""Command-line interface for surfcast."""

from __future__ import annotations

import argparse
import os
import sys

from surfcast import __version__, bridge, button, faceswap, motor, remote, screen, voice, web
from surfcast.client import ForecastError, SurfForecastClient
from surfcast.format import render_csv, render_json, render_table
from surfcast.models import Spot
from surfcast.spots import SPOTS, find_spot

PROMPT = "Where do you want to know the surf forecast? "
QUIT_WORDS = {"q", "quit", "exit", "bye", "done", "no", "nothing"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="surfcast",
        description="Pull surf forecast data (swell, period, wind) for a surf spot.",
    )
    parser.add_argument("--version", action="version", version=f"surfcast {__version__}")
    parser.add_argument(
        "--motor",
        metavar="PORT",
        default=None,
        help="wave-rod ESP32 for ask mode: a serial port like /dev/ttyUSB0, or tcp:5555",
    )
    parser.add_argument(
        "--default-spot",
        metavar="SPOT",
        default=None,
        help="spot to use when you just press Enter in ask mode, e.g. rockaway",
    )
    parser.add_argument(
        "--screen", action="store_true", help="show spot, size and period on the Pi's screen"
    )
    parser.add_argument(
        "--web",
        type=int,
        metavar="PORT",
        default=None,
        help="serve a live page (spot, size, period, rod speed) on this port, e.g. 8000",
    )
    sub = parser.add_subparsers(dest="command")

    fc = sub.add_parser("forecast", help="fetch a forecast for a spot")
    where = fc.add_mutually_exclusive_group(required=True)
    where.add_argument("--spot", help="built-in spot slug or name, e.g. 'rockaway beach nyc'")
    where.add_argument("--lat", type=float, help="latitude (use with --lon)")
    fc.add_argument("--lon", type=float, help="longitude (use with --lat)")
    fc.add_argument("--name", help="label for a custom --lat/--lon location")
    fc.add_argument("--days", type=int, default=3, help="forecast days, 1-16 (default 3)")
    fc.add_argument(
        "--format", choices=["table", "json", "csv"], default="table", help="output format"
    )
    fc.add_argument("--all-hours", action="store_true", help="include night hours")
    fc.add_argument("--no-wind", action="store_true", help="skip the wind request")

    ask = sub.add_parser(
        "ask",
        help="ask for a spot by name and get its forecast (default when no command is given)",
    )
    ask.add_argument("place", nargs="*", help="spot name, e.g. 'rockaway beach nyc' (or be asked)")
    ask.add_argument("--days", type=int, default=3, help="forecast days, 1-16 (default 3)")
    ask.add_argument("--all-hours", action="store_true", help="include night hours")
    ask.add_argument(
        "--motor",
        metavar="PORT",
        default=argparse.SUPPRESS,
        help="spin the wave rod at the spot's wave period (serial port or tcp:5555)",
    )
    ask.add_argument(
        "--default-spot",
        metavar="SPOT",
        default=argparse.SUPPRESS,
        help="spot to use when you just press Enter, e.g. rockaway",
    )
    ask.add_argument(
        "--screen",
        action="store_true",
        default=argparse.SUPPRESS,
        help="show spot, size and period on the Pi's screen",
    )
    ask.add_argument(
        "--web",
        type=int,
        metavar="PORT",
        default=argparse.SUPPRESS,
        help="serve a live page (spot, size, period, rod speed) on this port, e.g. 8000",
    )

    ls = sub.add_parser(
        "listen", help="voice mode: ask about a spot, hear the surf report (needs [voice])"
    )
    ls.add_argument("--wake", default=None, help='wake phrase (default "hey surf"); "" to disable')
    ls.add_argument("--no-wake", action="store_true", help="respond to any speech, no wake phrase")
    ls.add_argument("--mic", help="ALSA capture device for arecord, e.g. plughw:2,0")
    ls.add_argument("--speaker", help="ALSA playback device for aplay, e.g. plughw:3,0")
    ls.add_argument("--no-speak", action="store_true", help="print only, do not talk back")
    ls.add_argument(
        "--voice",
        default=None,
        help="Piper voice name or .onnx path (default en_US-lessac-medium; needs piper-tts)",
    )
    ls.add_argument(
        "--motor",
        metavar="PORT",
        help="wave-rod ESP32: a serial port like /dev/ttyUSB0, or tcp:5555 to await a bridge",
    )
    ls.add_argument(
        "--button",
        type=int,
        metavar="GPIO",
        help="BCM pin of a push button to GND; wait for a press instead of a wake phrase",
    )
    ls.add_argument(
        "--default-spot",
        metavar="SPOT",
        help="with --button: spot to use for an unknown name or when nothing is said",
    )
    ls.add_argument(
        "--answer-after",
        type=float,
        default=8.0,
        metavar="SECONDS",
        help="with --button and --default-spot: how long to wait for a name (default 8)",
    )
    ls.add_argument(
        "--screen", action="store_true", help="show spot, size and period on the Pi's screen"
    )
    ls.add_argument(
        "--web",
        type=int,
        metavar="PORT",
        help="serve a live page (spot, size, period, rod speed) on this port, e.g. 8000",
    )
    ls.add_argument("--once", action="store_true", help="exit after the first forecast")
    ls.add_argument("--days", type=int, default=3, help="forecast days, 1-16 (default 3)")
    ls.add_argument("--audio", help="transcribe this audio file instead of the microphone")
    ls.add_argument("--model", help="Vosk model directory (default: auto-download small en-us)")
    ls.add_argument("--free-speech", action="store_true", help="do not constrain recogniser")

    br = sub.add_parser(
        "bridge", help="forward a local ESP32 serial port to a 'listen --motor tcp:PORT' elsewhere"
    )
    br.add_argument("port", help="serial port of the ESP32 on this machine")
    br.add_argument("target", help="HOST:PORT of the machine running surfcast listen")

    rm = sub.add_parser("remote", help="serve the start/stop API the public site's buttons talk to")
    rm.add_argument("--port", type=int, default=remote.DEFAULT_PORT, help="API port (default 8080)")
    rm.add_argument("--before", metavar="CMD", help="shell command to run before each start")
    rm.add_argument("--after", metavar="CMD", help="shell command to run after each stop")
    rm.add_argument(
        "--state",
        metavar="FILE",
        default=str(remote.DEFAULT_STATE_FILE),
        help="where to remember whether the demo was running, so it resumes after a reboot "
        "(default ~/.config/surfcast/remote.want; use an empty string to forget on restart)",
    )
    rm.add_argument(
        "--allow-origin",
        metavar="ORIGIN",
        default="*",
        help="site allowed to call this API from a browser (default: any)",
    )
    rm.add_argument(
        "--faceswap",
        metavar="CLIP",
        help="also serve the 'surf like a pro' stream at /faceswap.mjpg from this clip",
    )
    rm.add_argument(
        "--faceswap-camera",
        metavar="DEV",
        default="0",
        help="webcam for --faceswap: an index like 0 or a device like /dev/video0 (default 0)",
    )
    rm.add_argument(
        "--faceswap-fps",
        type=float,
        default=faceswap.DEFAULT_FPS,
        metavar="FPS",
        help=f"frame rate of the stream (default {faceswap.DEFAULT_FPS:g})",
    )
    rm.add_argument(
        "--faceswap-width",
        type=int,
        default=faceswap.DEFAULT_WIDTH,
        metavar="PX",
        help=f"width of the stream in pixels (default {faceswap.DEFAULT_WIDTH})",
    )
    rm.epilog = (
        "Put the arguments for `surfcast listen` after a double dash: remote URL -- --button 23 ..."
    )

    fs = sub.add_parser(
        "faceswap",
        help="surf like a pro: stream the clip with the webcam's face on the surfer ([faceswap])",
    )
    fs.add_argument(
        "clip",
        nargs="?",
        default=faceswap.DEFAULT_CLIP,
        help=f"the surfing clip to loop (default {faceswap.DEFAULT_CLIP})",
    )
    fs.add_argument(
        "--prepare",
        action="store_true",
        help="find the surfer's face in every frame of the clip and save the track, then exit",
    )
    fs.add_argument(
        "--track", metavar="FILE", help="the track file (default: the clip's name with .json)"
    )
    fs.add_argument(
        "--camera",
        metavar="DEV",
        default="0",
        help="webcam: an index like 0 or a device like /dev/video0 (default 0)",
    )
    fs.add_argument(
        "--port", type=int, default=faceswap.DEFAULT_PORT, help="serve the stream on this port"
    )
    fs.add_argument(
        "--fps",
        type=float,
        default=faceswap.DEFAULT_FPS,
        help=f"frame rate of the stream (default {faceswap.DEFAULT_FPS:g})",
    )
    fs.add_argument(
        "--width",
        type=int,
        default=faceswap.DEFAULT_WIDTH,
        help=f"width of the stream in pixels (default {faceswap.DEFAULT_WIDTH})",
    )
    fs.add_argument(
        "--quality",
        type=int,
        default=faceswap.DEFAULT_QUALITY,
        help=f"JPEG quality 1-100 (default {faceswap.DEFAULT_QUALITY})",
    )

    mt = sub.add_parser("motor", help="drive the wave rod directly (bench test, no forecast)")
    mt.add_argument("port", help="serial port of the ESP32, e.g. /dev/ttyUSB0, or tcp:5555")
    mt.add_argument(
        "commands",
        nargs="*",
        help="sketch commands in order: a number sets rpm (1-15), f/r one turn, c run, s stop",
    )
    mt.add_argument(
        "--period", type=float, help="spin as if the wave period were this many seconds"
    )

    sub.add_parser("spots", help="list built-in spots")
    return parser


def resolve_spot(args: argparse.Namespace) -> Spot:
    if args.spot:
        return find_spot(args.spot)
    if args.lon is None:
        raise SystemExit("error: --lon is required with --lat")
    name = args.name or f"{args.lat:.4f}, {args.lon:.4f}"
    return Spot(name=name, latitude=args.lat, longitude=args.lon)


def ask(
    args: argparse.Namespace,
    client: SurfForecastClient,
    rod: motor.Motor | None = None,
    display: screen.Screen | None = None,
) -> int:
    """Interactive mode: ask where, answer with the forecast, repeat until the user is done.

    With a ``rod``, each answer also sets the wave rod turning once per wave period.
    """
    place = " ".join(args.place).strip()
    default = getattr(args, "default_spot", None)
    asked = False
    while True:
        if not place:
            try:
                place = input(PROMPT).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            asked = True
            if not place and default:
                place = default
            if not place or place.lower() in QUIT_WORDS:
                return 0

        try:
            spot = find_spot(place)
            forecast = client.forecast(spot, days=args.days)
        except (KeyError, ValueError, ForecastError) as exc:
            message = exc.args[0] if exc.args else str(exc)
            print(f"Sorry, {message}", file=sys.stderr)
            if not asked:
                return 1
        else:
            hours = forecast.hours if args.all_hours else forecast.daylight()
            print(f"\nHere is the surf forecast for {spot.name}:\n")
            print(render_table(forecast, hours))
            print()
            if display:
                display.show(spot.name, voice.wave_height(hours), voice.wave_period(hours))
            if rod:
                spin_rod(rod, hours)
        if not asked:
            return 0
        place = ""


def spin_rod(rod: motor.Motor, hours: list) -> None:
    period = voice.wave_period(hours)
    if period is None:
        print("No wave period in this forecast; rod stopped.\n")
        rod.stop()
        return
    print(f"Wave rod: one turn every {period:.0f} s ({motor.rpm_for(period)} rpm).\n")
    rod.show(period)


def listen_command(args: argparse.Namespace, client: SurfForecastClient) -> int:
    wake = None if args.no_wake or args.wake == "" else (args.wake or voice.DEFAULT_WAKE)
    default_spot = None
    if args.default_spot:
        try:
            default_spot = find_spot(args.default_spot)
        except (KeyError, ValueError) as exc:
            print(f"error: --default-spot: {exc.args[0] if exc.args else exc}", file=sys.stderr)
            return 2
    try:
        transcriber = voice.VoskTranscriber(
            model_dir=args.model,
            grammar=None if args.free_speech else voice.grammar_phrases(wake),
        )
        chunks = voice.file_chunks(args.audio) if args.audio else voice.mic_chunks(args.mic)
    except (RuntimeError, FileNotFoundError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    speak = voice.make_speaker(
        args.speaker, enabled=not args.no_speak, voice=args.voice or voice.DEFAULT_VOICE
    )
    push = None
    if args.button is not None:
        try:
            push = button.GpioButton(args.button)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    rod = motor.open_motor(args.motor)
    display = screen.combine(screen.open_screen(args.screen), web.open_web(args.web))
    try:
        return voice.listen(
            transcriber,
            chunks,
            client,
            wake=wake,
            days=args.days,
            once=args.once,
            speak=speak,
            motor=rod,
            button=push,
            default_spot=default_spot,
            answer_after=args.answer_after,
            screen=display,
        )
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        if rod:
            rod.stop()
            rod.close()
        if push:
            push.close()
        if display:
            display.close()


def motor_command(args: argparse.Namespace) -> int:
    rod = motor.open_motor(args.port)
    if rod is None:
        return 1
    try:
        for command in args.commands:
            if not rod.send(command):
                print(f"motor: no reply to {command!r}", file=sys.stderr)
        if args.period is not None:
            print(f"{args.period:g} s period -> {motor.rpm_for(args.period)} rpm")
            rod.show(args.period)
    finally:
        rod.close()
    return 0


def faceswap_command(args: argparse.Namespace) -> int:
    track = args.track or faceswap.track_path_for(args.clip)
    try:
        if args.prepare:
            found = faceswap.prepare_track(args.clip)
            found.save(track)
            print(f"faceswap: track written to {track}")
            if not found.faces:
                print("faceswap: no face found in the clip; try another clip", file=sys.stderr)
                return 1
            return 0
        stream = faceswap.open_stream(
            args.clip,
            track,
            camera=args.camera,
            width=args.width,
            fps=args.fps,
            quality=args.quality,
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return faceswap.run(stream, args.port)


def main(argv: list[str] | None = None, client: SurfForecastClient | None = None) -> int:
    argv, listen_args = remote.split_listen_args(sys.argv[1:] if argv is None else list(argv))
    args = build_parser().parse_args(argv)

    if args.command is None or args.command == "ask":
        if args.command is None:
            args.place, args.days, args.all_hours = [], 3, False
        rod = motor.open_motor(args.motor)
        display = screen.combine(
            screen.open_screen(getattr(args, "screen", False)),
            web.open_web(getattr(args, "web", None)),
        )
        try:
            return ask(args, client or SurfForecastClient(), rod, display)
        except KeyboardInterrupt:
            print()
            return 0
        finally:
            if rod:
                rod.stop()
                rod.close()
            if display:
                display.close()

    if args.command == "listen":
        return listen_command(args, client or SurfForecastClient())

    if args.command == "motor":
        return motor_command(args)

    if args.command == "faceswap":
        return faceswap_command(args)

    if args.command == "remote":
        secret = os.environ.get(web.SECRET_ENV)
        if not secret:
            print(f"error: set {web.SECRET_ENV} to the site's demo secret", file=sys.stderr)
            return 2
        stream = None
        if args.faceswap:
            try:
                stream = faceswap.open_stream(
                    args.faceswap,
                    camera=args.faceswap_camera,
                    width=args.faceswap_width,
                    fps=args.faceswap_fps,
                )
            except RuntimeError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        return remote.Remote(
            secret,
            listen_args,
            before=args.before,
            after=args.after,
            allow_origin=args.allow_origin,
            stream=stream,
            state_file=args.state or None,
        ).run(args.port)

    if args.command == "bridge":
        host, _, tcp_port = args.target.rpartition(":")
        if not host or not tcp_port.isdigit():
            print("error: target must look like HOST:PORT, e.g. 10.0.0.5:5555", file=sys.stderr)
            return 2
        return bridge.run(args.port, host, int(tcp_port))

    if args.command == "spots":
        width = max(len(slug) for slug in SPOTS)
        for slug, spot in sorted(SPOTS.items()):
            print(f"{slug.ljust(width)}  {spot.name}  ({spot.latitude:.4f}, {spot.longitude:.4f})")
        return 0

    try:
        spot = resolve_spot(args)
        forecast = (client or SurfForecastClient()).forecast(
            spot, days=args.days, include_wind=not args.no_wind
        )
    except (KeyError, ValueError, ForecastError) as exc:
        message = exc.args[0] if exc.args else str(exc)
        print(f"error: {message}", file=sys.stderr)
        return 1

    hours = forecast.hours if args.all_hours else forecast.daylight()
    renderer = {"table": render_table, "json": render_json, "csv": render_csv}[args.format]
    print(renderer(forecast, hours))
    return 0


if __name__ == "__main__":
    sys.exit(main())

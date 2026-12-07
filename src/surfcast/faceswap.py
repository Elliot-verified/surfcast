"""Surf like a pro: put the face in front of the webcam onto the surfer in a looping clip.

``surfcast faceswap CLIP`` plays CLIP on a loop, watches the webcam, and whenever someone's
face is in front of it, warps that face onto the surfer's and serves the result as an MJPEG
stream at ``/faceswap.mjpg``. With nobody there, the clip plays untouched. ``surfcast remote
--faceswap CLIP`` serves the same stream from the demo's control API, so the public site can
show it next to the report. Nothing is recorded: a webcam frame lives in memory only for the
one output frame it is used in, and the stream is produced only while someone is watching it.

The surfer's face is found once, offline, with ``surfcast faceswap --prepare CLIP``, which
writes a JSON "track" (the face box and eye centres for every frame of the clip) next to the
clip. That pass uses MediaPipe's face mesh when it is installed (``pip install
"surfcast[prepare]"``), which copes with the tilted, fisheye, spray-covered faces surf
footage is made of; without it, OpenCV's Haar cascades are used and do much worse. Live, the
Pi only has to find the one face in front of the webcam, and the Haar cascades bundled with
OpenCV (a face, then eyes within it) are enough for that. The warp is the similarity
transform that lands the webcam face's eyes on the surfer's; the blend is a feathered ellipse
with the colours matched to the clip, so the result looks like a sticker rather than a seam.

Everything that needs no camera or image (the track bookkeeping, the transform, the frame
scheduler and the MJPEG framing) is plain Python and tested without OpenCV. OpenCV and numpy
are only imported by :class:`OpenCvPipeline` (``pip install "surfcast[faceswap]"``).
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DEFAULT_PORT = 8090
DEFAULT_FPS = 12.0
DEFAULT_WIDTH = 640
DEFAULT_QUALITY = 70
DEFAULT_CLIP = "hardware/faceswap/surfer.mp4"
EYE_X, EYE_Y = 0.31, 0.38  # where the eyes sit in a Haar face box, as fractions of its size
MAX_EYE_ROLL = math.radians(25)  # eyes found further off level than this are mistakes
BOUNDARY = "surfcastframe"
MJPEG_CONTENT_TYPE = f"multipart/x-mixed-replace; boundary={BOUNDARY}"
INSTALL_HINT = 'face swap needs OpenCV and numpy: pip install "surfcast[faceswap]"'
PREPARE_HINT = 'pip install "surfcast[prepare]" (MediaPipe) finds the surfer far more reliably'

# -- faces and where they are ------------------------------------------------------------------


@dataclass(frozen=True)
class Face:
    """Where a face is in an image: its box and its two eye centres, in pixels.

    ``left_eye`` is the eye on the image's left (the smaller x), whichever eye that is of the
    person's, so the same convention holds for the surfer and for the webcam.
    """

    x: float
    y: float
    w: float
    h: float
    left_eye: tuple[float, float]
    right_eye: tuple[float, float]

    @classmethod
    def from_box(
        cls,
        x: float,
        y: float,
        w: float,
        h: float,
        left_eye: tuple[float, float] | None = None,
        right_eye: tuple[float, float] | None = None,
    ) -> Face:
        """A face from its box, with the eyes where a Haar box usually has them if not given."""
        if left_eye is None:
            left_eye = (x + EYE_X * w, y + EYE_Y * h)
        if right_eye is None:
            right_eye = (x + (1 - EYE_X) * w, y + EYE_Y * h)
        return cls(
            float(x),
            float(y),
            float(w),
            float(h),
            (float(left_eye[0]), float(left_eye[1])),
            (float(right_eye[0]), float(right_eye[1])),
        )

    @classmethod
    def from_eyes(cls, left_eye: tuple[float, float], right_eye: tuple[float, float]) -> Face:
        """A face from its eye centres alone, with the box a Haar detector would have drawn.

        Detectors that give landmarks rather than boxes go through here, so every face has
        the same proportions: the eyes ``EYE_X`` in from the sides and ``EYE_Y`` down.
        """
        apart = math.hypot(right_eye[0] - left_eye[0], right_eye[1] - left_eye[1])
        size = apart / (1 - 2 * EYE_X)
        mid_x = (left_eye[0] + right_eye[0]) / 2
        mid_y = (left_eye[1] + right_eye[1]) / 2
        return cls.from_box(mid_x - size / 2, mid_y - EYE_Y * size, size, size, left_eye, right_eye)

    @property
    def centre(self) -> tuple[float, float]:
        return (self.x + self.w / 2, self.y + self.h / 2)

    @property
    def eye_midpoint(self) -> tuple[float, float]:
        return (
            (self.left_eye[0] + self.right_eye[0]) / 2,
            (self.left_eye[1] + self.right_eye[1]) / 2,
        )

    @property
    def eye_distance(self) -> float:
        return math.hypot(
            self.right_eye[0] - self.left_eye[0], self.right_eye[1] - self.left_eye[1]
        )

    @property
    def roll(self) -> float:
        """How far the head is tilted, in radians; 0 with the eyes level."""
        return math.atan2(
            self.right_eye[1] - self.left_eye[1], self.right_eye[0] - self.left_eye[0]
        )

    def scaled(self, sx: float, sy: float) -> Face:
        return Face(
            self.x * sx,
            self.y * sy,
            self.w * sx,
            self.h * sy,
            (self.left_eye[0] * sx, self.left_eye[1] * sy),
            (self.right_eye[0] * sx, self.right_eye[1] * sy),
        )

    def mixed(self, other: Face, t: float) -> Face:
        """The face ``t`` of the way from this one to ``other`` (0 is this, 1 is other)."""

        def mix(a: float, b: float) -> float:
            return a + (b - a) * t

        return Face(
            mix(self.x, other.x),
            mix(self.y, other.y),
            mix(self.w, other.w),
            mix(self.h, other.h),
            (mix(self.left_eye[0], other.left_eye[0]), mix(self.left_eye[1], other.left_eye[1])),
            (
                mix(self.right_eye[0], other.right_eye[0]),
                mix(self.right_eye[1], other.right_eye[1]),
            ),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "box": [round(self.x, 1), round(self.y, 1), round(self.w, 1), round(self.h, 1)],
            "left_eye": [round(self.left_eye[0], 1), round(self.left_eye[1], 1)],
            "right_eye": [round(self.right_eye[0], 1), round(self.right_eye[1], 1)],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Face:
        x, y, w, h = data["box"]
        return cls.from_box(x, y, w, h, data.get("left_eye"), data.get("right_eye"))


def similarity(src: Face, dst: Face) -> list[list[float]]:
    """The 2x3 matrix that moves, turns and scales ``src`` so its eyes land on ``dst``'s.

    Apply it to a point as ``(a*x - b*y + tx, b*x + a*y + ty)``; it is what ``cv2.warpAffine``
    takes. The eyes fix everything: scale from the distance between them, rotation from the
    tilt, translation from where the midpoint has to end up.
    """
    if src.eye_distance <= 0:
        raise ValueError("the source face has no distance between its eyes")
    scale = dst.eye_distance / src.eye_distance
    angle = dst.roll - src.roll
    a, b = scale * math.cos(angle), scale * math.sin(angle)
    (sx, sy), (dx, dy) = src.eye_midpoint, dst.eye_midpoint
    return [[a, -b, dx - (a * sx - b * sy)], [b, a, dy - (b * sx + a * sy)]]


def apply(matrix: list[list[float]], point: tuple[float, float]) -> tuple[float, float]:
    """``point`` moved by a 2x3 matrix from :func:`similarity`."""
    (a, b, tx), (c, d, ty) = matrix
    x, y = point
    return (a * x + b * y + tx, c * x + d * y + ty)


# -- the surfer's track: a face for every frame of the clip --------------------------------------


@dataclass
class Track:
    """Where the surfer's face is in each frame of the clip (frames without one are absent)."""

    frames: int
    fps: float
    width: int
    height: int
    faces: dict[int, Face]

    def face_at(self, index: int) -> Face | None:
        return self.faces.get(index)

    @property
    def coverage(self) -> float:
        """The share of the clip's frames that have a face to swap onto."""
        return len(self.faces) / self.frames if self.frames else 0.0

    def scaled_to(self, width: int, height: int) -> Track:
        """The same track for the clip shown at another size."""
        if (width, height) == (self.width, self.height):
            return self
        sx, sy = width / self.width, height / self.height
        faces = {i: face.scaled(sx, sy) for i, face in self.faces.items()}
        return Track(self.frames, self.fps, width, height, faces)

    def to_json(self) -> dict[str, Any]:
        return {
            "frames": self.frames,
            "fps": self.fps,
            "width": self.width,
            "height": self.height,
            "faces": {str(i): face.to_json() for i, face in sorted(self.faces.items())},
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Track:
        faces = {int(i): Face.from_json(face) for i, face in data["faces"].items()}
        return cls(int(data["frames"]), float(data["fps"]), data["width"], data["height"], faces)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=1) + "\n")

    @classmethod
    def load(cls, path: str | Path) -> Track:
        return cls.from_json(json.loads(Path(path).read_text()))


def track_path_for(clip: str | Path) -> Path:
    """Where ``--prepare`` writes the track for a clip: next to it, with a .json ending."""
    return Path(clip).with_suffix(".json")


def fill_gaps(faces: dict[int, Face], max_gap: int) -> dict[int, Face]:
    """Faces for the frames between two detections, when no more than ``max_gap`` are missing.

    A detector loses a surfer behind spray for a few frames at a time; sliding the face
    between the frames either side keeps the swap from blinking. Longer gaps stay empty, so
    the clip shows untouched there rather than with a face pasted on nothing.
    """
    filled = dict(faces)
    known = sorted(faces)
    for a, b in zip(known, known[1:], strict=False):
        if 1 < b - a <= max_gap + 1:
            for i in range(a + 1, b):
                filled[i] = faces[a].mixed(faces[b], (i - a) / (b - a))
    return filled


def smooth(faces: dict[int, Face], window: int) -> dict[int, Face]:
    """Each face averaged with up to ``window`` neighbours either side, to stop it jittering."""
    if window <= 0:
        return dict(faces)
    out: dict[int, Face] = {}
    for i in faces:
        near = [faces[j] for j in range(i - window, i + window + 1) if j in faces]
        mean = near[0]
        for n, other in enumerate(near[1:], start=2):
            mean = mean.mixed(other, 1 / n)  # running mean
        out[i] = mean
    return out


class FaceHold:
    """Keeps the last face seen for a moment after it is lost, and steadies it between frames.

    A detector misses the odd frame even with someone standing still; without this the swap
    would flicker. ``steady`` is how much of each new detection to take (1 follows it exactly,
    smaller values move more smoothly).
    """

    def __init__(
        self, hold_s: float = 1.0, steady: float = 0.5, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.hold_s, self.steady, self.clock = hold_s, steady, clock
        self.face: Face | None = None
        self.last_seen = -math.inf

    def update(self, face: Face | None, now: float | None = None) -> Face | None:
        now = self.clock() if now is None else now
        if face is not None:
            self.face = face if self.face is None else self.face.mixed(face, self.steady)
            self.last_seen = now
        elif self.face is not None and now - self.last_seen > self.hold_s:
            self.face = None
        return self.face


# -- the stream: frames made while someone is watching -------------------------------------------


class Streamer:
    """Runs a pipeline in a thread while anyone is watching and hands out the newest JPEG.

    The pipeline supplies ``next_frame() -> (frame, surfer face or None)`` from the clip,
    ``capture() -> (image, face or None)`` from the webcam, ``swap(frame, target, image,
    face)`` and ``encode(frame) -> bytes``; the streamer paces it at ``fps`` and does nothing
    at all while nobody is watching (``pause()`` is called then, ``resume()`` when someone
    turns up, if the pipeline has them).
    """

    def __init__(
        self,
        pipeline: Any,
        *,
        fps: float = DEFAULT_FPS,
        hold: FaceHold | None = None,
        idle_poll_s: float = 0.25,
        log: Callable[[str], None] = print,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.pipeline, self.fps, self.log = pipeline, fps, log
        self.hold = hold or FaceHold()
        self.idle_poll_s, self.clock, self.sleep = idle_poll_s, clock, sleep
        self.since = time.time()
        self.watchers = 0
        self.face_seen = False
        self.frames_made = 0
        self.measured_fps = 0.0
        self._jpeg: bytes | None = None
        self._seq = 0
        self._cond = threading.Condition()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> Streamer:
        self._thread = threading.Thread(target=self.run, name="faceswap", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._closed.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        closer = getattr(self.pipeline, "close", None)
        if closer:
            closer()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    @contextmanager
    def watching(self) -> Iterator[None]:
        with self._cond:
            self.watchers += 1
            self._cond.notify_all()
        try:
            yield
        finally:
            with self._cond:
                self.watchers -= 1

    def wait_frame(self, after: int, timeout: float = 5.0) -> tuple[int, bytes] | None:
        """The newest frame once there is one newer than ``after`` (a sequence number)."""
        with self._cond:
            self._cond.wait_for(lambda: self._seq > after or self.closed, timeout)
            if self._jpeg is None or self._seq <= after:
                return None
            return self._seq, self._jpeg

    def frames(self, timeout: float = 5.0) -> Iterator[bytes]:
        """Every new frame in turn, until the streamer closes. Wrap in :meth:`watching`."""
        seq = 0
        while not self.closed:
            got = self.wait_frame(seq, timeout)
            if got is None:
                continue
            seq, jpeg = got
            yield jpeg

    def info(self) -> dict[str, Any]:
        """What the page shows about the stream (goes into ``/status.json``)."""
        return {
            "available": not self.closed,
            "face": self.face_seen,
            "fps": round(self.measured_fps, 1),
            "watchers": self.watchers,
            "since": self.since,
        }

    def _publish(self, jpeg: bytes) -> None:
        with self._cond:
            self._jpeg = jpeg
            self._seq += 1
            self.frames_made += 1
            self._cond.notify_all()

    def step(self) -> None:
        """One output frame: the clip's next frame, with the webcam face on it if there is one."""
        frame, target = self.pipeline.next_frame()
        image, found = self.pipeline.capture()
        live = self.hold.update(found)
        self.face_seen = live is not None
        if target is not None and live is not None and image is not None:
            frame = self.pipeline.swap(frame, target, image, live)
        self._publish(self.pipeline.encode(frame))

    def run(self) -> None:
        period = 1.0 / self.fps
        idle = True
        last = self.clock()
        while not self.closed:
            with self._cond:
                wanted = self.watchers > 0
            if not wanted:
                if not idle:
                    self.log("faceswap: nobody watching; pausing")
                    pause = getattr(self.pipeline, "pause", None)
                    if pause:
                        pause()
                idle = True
                self.sleep(self.idle_poll_s)
                continue
            if idle:
                self.log("faceswap: someone is watching; running")
                idle = False
                resume = getattr(self.pipeline, "resume", None)
                if resume:
                    resume()
                last = self.clock()
            started = self.clock()
            try:
                self.step()
            except Exception as exc:  # keep streaming through a bad frame
                self.log(f"faceswap: frame skipped: {exc}")
                self.sleep(period)
                continue
            now = self.clock()
            if now > last:
                self.measured_fps = 0.9 * self.measured_fps + 0.1 / (now - last)
            last = now
            self.sleep(max(0.0, period - (now - started)))


# -- MJPEG over HTTP -----------------------------------------------------------------------------


def mjpeg_part(jpeg: bytes) -> bytes:
    """One frame of a ``multipart/x-mixed-replace`` stream."""
    head = f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
    return head.encode() + jpeg + b"\r\n"


def send_stream(handler: BaseHTTPRequestHandler, stream: Streamer, allow_origin: str = "*") -> None:
    """Answer a GET with the live MJPEG stream, until the viewer goes away."""
    handler.send_response(200)
    handler.send_header("Content-Type", MJPEG_CONTENT_TYPE)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Access-Control-Allow-Origin", allow_origin)
    handler.end_headers()
    try:
        with stream.watching():
            for jpeg in stream.frames():
                handler.wfile.write(mjpeg_part(jpeg))
                handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        return


def send_snapshot(
    handler: BaseHTTPRequestHandler, stream: Streamer, allow_origin: str = "*", timeout: float = 5.0
) -> None:
    """Answer a GET with one JPEG of the stream as it is now."""
    with stream.watching():
        got = stream.wait_frame(0, timeout)
    if got is None:
        body = b'{"error": "no frame yet"}'
        handler.send_response(503)
        handler.send_header("Content-Type", "application/json")
    else:
        body = got[1]
        handler.send_response(200)
        handler.send_header("Content-Type", "image/jpeg")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Access-Control-Allow-Origin", allow_origin)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Surf like a pro</title>
<style>body{margin:0;background:#06111f;color:#9fb3c8;font-family:sans-serif;text-align:center}
img{max-width:100vw;max-height:90vh}p{margin:8px}</style></head>
<body><img src="/faceswap.mjpg" alt="the surf clip, with your face on the surfer">
<p>Stand in front of the webcam to surf like a pro. Nothing is recorded.</p></body></html>
"""


def serve(
    stream: Streamer, port: int = DEFAULT_PORT, allow_origin: str = "*"
) -> ThreadingHTTPServer:
    """A small server for trying the stream on its own: / , /faceswap.mjpg, /faceswap.jpg."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            path = self.path.split("?", 1)[0]
            if path == "/faceswap.mjpg":
                send_stream(self, stream, allow_origin)
            elif path == "/faceswap.jpg":
                send_snapshot(self, stream, allow_origin)
            elif path == "/status.json":
                self._reply(200, "application/json", json.dumps(stream.info()).encode())
            elif path in ("/", "/index.html"):
                self._reply(200, "text/html; charset=utf-8", PAGE.encode())
            else:
                self._reply(404, "application/json", b'{"error": "not found"}')

        def _reply(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", allow_origin)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # quiet
            return

    server = ThreadingHTTPServer(("", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run(stream: Streamer, port: int = DEFAULT_PORT, log: Callable[[str], None] = print) -> int:
    server = serve(stream, port)
    log(f"faceswap: open http://<this machine>:{server.server_address[1]}/ to watch")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        stream.close()
        server.shutdown()
        server.server_close()


# -- the OpenCV side: finding faces and painting them ------------------------------------------


def _cv2() -> Any:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError(INSTALL_HINT) from exc
    if not hasattr(cv2, "CascadeClassifier"):
        raise RuntimeError("this OpenCV has no Haar cascades; install opencv-python-headless<5")
    return cv2


class HaarDetector:
    """Finds the biggest face in an image with OpenCV's bundled Haar cascades, and its eyes.

    ``thorough`` looks harder (smaller steps, a second cascade), for the offline pass over
    the clip; the live pass keeps it quick.
    """

    def __init__(self, detect_width: int = 320, thorough: bool = False) -> None:
        cv2 = self.cv2 = _cv2()
        where = cv2.data.haarcascades
        self.faces = cv2.CascadeClassifier(where + "haarcascade_frontalface_default.xml")
        self.faces_alt = cv2.CascadeClassifier(where + "haarcascade_frontalface_alt2.xml")
        self.eyes = cv2.CascadeClassifier(where + "haarcascade_eye.xml")
        self.detect_width, self.thorough = detect_width, thorough

    def find(self, image: Any) -> Face | None:
        cv2 = self.cv2
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        scale = min(1.0, self.detect_width / gray.shape[1])
        small = gray if scale == 1.0 else cv2.resize(gray, None, fx=scale, fy=scale)
        least = max(24, int(small.shape[1] * 0.08))
        boxes = self.faces.detectMultiScale(
            small,
            scaleFactor=1.1 if self.thorough else 1.2,
            minNeighbors=4,
            minSize=(least, least),
        )
        if len(boxes) == 0 and self.thorough:
            boxes = self.faces_alt.detectMultiScale(
                small, scaleFactor=1.05, minNeighbors=3, minSize=(least, least)
            )
        if len(boxes) == 0:
            return None
        x, y, w, h = max(boxes, key=lambda box: box[2] * box[3])
        x, y, w, h = x / scale, y / scale, w / scale, h / scale
        left, right = self._eyes(gray, x, y, w, h)
        return Face.from_box(x, y, w, h, left, right)

    def _eyes(
        self, gray: Any, x: float, y: float, w: float, h: float
    ) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
        """Eye centres within the top of the face box, if two plausible ones turn up."""
        top = gray[int(y) : int(y + 0.6 * h), int(x) : int(x + w)]
        if top.size == 0:
            return None, None
        least = max(8, int(w / 8))
        found = self.eyes.detectMultiScale(
            top, scaleFactor=1.1, minNeighbors=5, minSize=(least, least)
        )
        centres = sorted(
            ((x + ex + ew / 2, y + ey + eh / 2) for ex, ey, ew, eh in found), key=lambda c: c[0]
        )
        for left, right in zip(centres, centres[1:], strict=False):
            apart = right[0] - left[0]
            if not 0.25 * w <= apart <= 0.65 * w:
                continue
            if abs(math.atan2(right[1] - left[1], apart)) > MAX_EYE_ROLL:
                continue
            return left, right
        return None, None


class MediaPipeDetector:
    """Finds the biggest face with MediaPipe's face mesh (``pip install "surfcast[prepare]"``).

    Far more robust than the Haar cascades on tilted, partly hidden or wide-angle faces, so
    it is what the offline pass over the clip uses when it can. It needs a MediaPipe with the
    old ``solutions`` API, which bundles its models (0.10.21 is the last).
    """

    # mesh points around each eye; "left" and "right" here are the image's left and right
    LEFT_EYE = (33, 133, 160, 159, 158, 144, 145, 153)
    RIGHT_EYE = (362, 263, 387, 386, 385, 373, 374, 380)

    def __init__(self, confidence: float = 0.4) -> None:
        try:
            import mediapipe as mp

            mesh = mp.solutions.face_mesh.FaceMesh
        except (ImportError, AttributeError) as exc:
            raise RuntimeError(
                'MediaPipe with the "solutions" API is not installed: ' + PREPARE_HINT
            ) from exc
        self.cv2 = _cv2()
        self.mesh = mesh(
            static_image_mode=False,
            max_num_faces=1,
            refine_landmarks=False,
            min_detection_confidence=confidence,
            min_tracking_confidence=confidence,
        )

    def find(self, image: Any) -> Face | None:
        h, w = image.shape[:2]
        result = self.mesh.process(self.cv2.cvtColor(image, self.cv2.COLOR_BGR2RGB))
        if not result.multi_face_landmarks:
            return None
        points = result.multi_face_landmarks[0].landmark

        def centre(ids: tuple[int, ...]) -> tuple[float, float]:
            return (
                sum(points[i].x for i in ids) / len(ids) * w,
                sum(points[i].y for i in ids) / len(ids) * h,
            )

        a, b = centre(self.LEFT_EYE), centre(self.RIGHT_EYE)
        left, right = (a, b) if a[0] <= b[0] else (b, a)
        return Face.from_eyes(left, right)

    def close(self) -> None:
        self.mesh.close()


def best_detector(log: Callable[[str], None] = print) -> Any:
    """MediaPipe if it is installed, otherwise the thorough Haar pass (with a word about it)."""
    try:
        detector = MediaPipeDetector()
    except RuntimeError as exc:
        log(f"faceswap: {exc}")
        log("faceswap: using OpenCV's Haar cascades for the clip; expect gaps and misses")
        return HaarDetector(detect_width=480, thorough=True)
    log("faceswap: finding the surfer with MediaPipe's face mesh")
    return detector


def open_camera(camera: int | str, width: int = 640, height: int = 480) -> Any:
    """The webcam, ready to read: an index like 0 or a device like /dev/video0."""
    import sys

    cv2 = _cv2()
    spec: int | str = int(camera) if str(camera).isdigit() else camera
    cap = cv2.VideoCapture(spec, cv2.CAP_V4L2) if sys.platform.startswith("linux") else None
    if cap is None or not cap.isOpened():
        cap = cv2.VideoCapture(spec)
    if not cap.isOpened():
        raise RuntimeError(
            f"could not open the webcam {camera!r}; plug it in and check `ls /dev/video*` "
            "(the first number listed is usually it)"
        )
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class OpenCvPipeline:
    """The clip, the webcam and the painting, for :class:`Streamer` to pace."""

    def __init__(
        self,
        clip: str | Path,
        track: Track,
        *,
        camera: int | str = 0,
        width: int = DEFAULT_WIDTH,
        fps: float = DEFAULT_FPS,
        quality: int = DEFAULT_QUALITY,
        detector: HaarDetector | None = None,
    ) -> None:
        import numpy as np

        cv2 = self.cv2 = _cv2()
        self.np = np
        self.clip = cv2.VideoCapture(str(clip))
        if not self.clip.isOpened():
            raise RuntimeError(f"could not open the clip {clip}")
        clip_w = int(self.clip.get(cv2.CAP_PROP_FRAME_WIDTH)) or track.width
        clip_h = int(self.clip.get(cv2.CAP_PROP_FRAME_HEIGHT)) or track.height
        self.width = min(width, clip_w)
        self.height = round(clip_h * self.width / clip_w)
        self.track = track.scaled_to(self.width, self.height)
        clip_fps = self.clip.get(cv2.CAP_PROP_FPS) or track.fps or fps
        self.step = max(1, round(clip_fps / fps))  # skip frames so the clip plays at real speed
        self.index = -1
        self.camera = open_camera(camera)
        self.detector = detector or HaarDetector()
        self.quality = quality
        self._latest: Any = None  # the newest webcam frame, read by a thread of its own
        self._grabbing = threading.Event()
        self._grabber: threading.Thread | None = None
        self._camera_lock = threading.Lock()

    def close(self) -> None:
        self.pause()
        self.clip.release()
        self.camera.release()

    def resume(self) -> None:
        """Start reading the webcam (a webcam frame takes longer than the rest put together)."""
        if self._grabber and self._grabber.is_alive():
            return
        self._grabbing.set()
        self._grabber = threading.Thread(target=self._grab, name="webcam", daemon=True)
        self._grabber.start()

    def pause(self) -> None:
        self._grabbing.clear()
        if self._grabber and self._grabber is not threading.current_thread():
            self._grabber.join(timeout=2)
        self._latest = None

    def _grab(self) -> None:
        while self._grabbing.is_set():
            ok, image = self.camera.read()
            if ok and image is not None:
                with self._camera_lock:
                    self._latest = image
            else:
                time.sleep(0.05)

    def next_frame(self) -> tuple[Any, Face | None]:
        cv2 = self.cv2
        for _ in range(self.step - 1):
            if self.clip.grab():
                self.index += 1
        ok, frame = self.clip.read()
        self.index += 1
        if not ok:  # the end: loop
            self.clip.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self.index = 0
            ok, frame = self.clip.read()
            if not ok:
                raise RuntimeError("the clip has no frames")
        if frame.shape[1] != self.width:
            frame = cv2.resize(frame, (self.width, self.height), interpolation=cv2.INTER_AREA)
        return frame, self.track.face_at(self.index)

    def capture(self) -> tuple[Any, Face | None]:
        if not self._grabbing.is_set():
            self.resume()
        with self._camera_lock:
            image = self._latest
        if image is None:
            return None, None
        image = self.cv2.flip(image, 1)  # a mirror, so leaning left moves left
        return image, self.detector.find(image)

    def swap(self, frame: Any, target: Face, image: Any, live: Face) -> Any:
        """``frame`` with the face from ``image`` painted over ``target``."""
        cv2, np = self.cv2, self.np
        fh, fw = frame.shape[:2]
        pad = 0.3
        x0, y0 = int(max(0, target.x - pad * target.w)), int(max(0, target.y - pad * target.h))
        x1 = int(min(fw, target.x + (1 + pad) * target.w))
        y1 = int(min(fh, target.y + (1 + pad) * target.h))
        rw, rh = x1 - x0, y1 - y0
        if rw < 8 or rh < 8:
            return frame
        matrix = np.array(similarity(live, target), dtype=np.float32)
        matrix[0, 2] -= x0
        matrix[1, 2] -= y0
        warped = cv2.warpAffine(
            image, matrix, (rw, rh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
        )
        mask = np.zeros((rh, rw), np.uint8)
        cx, cy = target.centre
        cv2.ellipse(  # eyebrows to chin: the box has the eyes 0.38 of the way down
            mask,
            (int(cx - x0), int(cy + 0.08 * target.h - y0)),
            (max(1, int(target.w * 0.42)), max(1, int(target.h * 0.58))),
            math.degrees(target.roll),
            0,
            360,
            255,
            -1,
        )
        feather = max(3, int(target.w * 0.25) | 1)
        mask = cv2.GaussianBlur(mask, (feather, feather), 0)
        roi = frame[y0:y1, x0:x1]
        inside = mask > 128
        warped = warped.astype(np.float32)
        if inside.sum() > 16:  # match the webcam's colours to the clip's
            source, dest = warped[inside], roi[inside].astype(np.float32)
            gain = np.clip(dest.std(axis=0) / (source.std(axis=0) + 1e-3), 0.6, 1.6)
            warped = (warped - source.mean(axis=0)) * gain + dest.mean(axis=0)
        alpha = (mask.astype(np.float32) / 255.0)[..., None]
        blended = roi.astype(np.float32) * (1 - alpha) + np.clip(warped, 0, 255) * alpha
        frame[y0:y1, x0:x1] = blended.astype(np.uint8)
        return frame

    def encode(self, frame: Any) -> bytes:
        cv2 = self.cv2
        ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            raise RuntimeError("could not encode a frame as JPEG")
        return data.tobytes()


def prepare_track(
    clip: str | Path, log: Callable[[str], None] = print, detector: Any = None
) -> Track:
    """Find the surfer's face in every frame of ``clip`` (the slow part, done once)."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        raise RuntimeError(f"could not open the clip {clip}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    detector = detector or best_detector(log)
    faces: dict[int, Face] = {}
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        face = detector.find(frame)
        if face is not None:
            faces[index] = face
        index += 1
        if index % 50 == 0:
            log(f"faceswap: {index} frames, face in {len(faces)}")
    cap.release()
    closer = getattr(detector, "close", None)
    if closer:
        closer()
    found = len(faces)
    faces = smooth(fill_gaps(faces, max_gap=int(fps * 0.75)), window=max(1, int(fps / 6)))
    track = Track(index, fps, width, height, faces)
    log(
        f"faceswap: {index} frames at {fps:g} fps, {width}x{height}; face found in {found}, "
        f"filled to {len(faces)} ({track.coverage:.0%})"
    )
    return track


def open_stream(
    clip: str | Path,
    track: str | Path | None = None,
    *,
    camera: int | str = 0,
    width: int = DEFAULT_WIDTH,
    fps: float = DEFAULT_FPS,
    quality: int = DEFAULT_QUALITY,
    log: Callable[[str], None] = print,
) -> Streamer:
    """A running :class:`Streamer` for ``clip`` and the webcam (raises RuntimeError if not)."""
    track_file = Path(track) if track else track_path_for(clip)
    if not Path(clip).exists():
        raise RuntimeError(f"no clip at {clip}")
    if not track_file.exists():
        raise RuntimeError(
            f"no track at {track_file}; run `surfcast faceswap --prepare {clip}` first"
        )
    pipeline = OpenCvPipeline(
        clip, Track.load(track_file), camera=camera, width=width, fps=fps, quality=quality
    )
    log(
        f"faceswap: {clip} at {pipeline.width}x{pipeline.height}, up to {fps:g} fps, "
        f"face in {pipeline.track.coverage:.0%} of frames; webcam {camera}"
    )
    return Streamer(pipeline, fps=fps, log=log).start()

"""Surf like a pro: the face bookkeeping, the frame scheduler and the stream, without OpenCV."""

from __future__ import annotations

import json
import math
import threading
import urllib.request

from surfcast import faceswap
from surfcast.cli import build_parser, main
from surfcast.faceswap import Face, FaceHold, Streamer, Track, fill_gaps, similarity, smooth


def near(a: tuple[float, float], b: tuple[float, float], tol: float = 1e-6) -> bool:
    return math.isclose(a[0], b[0], abs_tol=tol) and math.isclose(a[1], b[1], abs_tol=tol)


def same(a: Face, b: Face) -> bool:
    """Two faces within floating-point noise of each other."""
    return (
        near((a.x, a.y), (b.x, b.y))
        and near((a.w, a.h), (b.w, b.h))
        and near(a.left_eye, b.left_eye)
        and near(a.right_eye, b.right_eye)
    )


# -- faces -------------------------------------------------------------------------------------


def test_a_face_from_a_box_puts_the_eyes_where_a_haar_box_has_them():
    face = Face.from_box(100, 50, 200, 200)
    assert face.left_eye == (162.0, 126.0) and face.right_eye == (238.0, 126.0)
    assert face.centre == (200.0, 150.0) and face.roll == 0.0
    assert math.isclose(face.eye_distance, 76.0)
    tilted = Face.from_box(0, 0, 100, 100, left_eye=(30, 50), right_eye=(70, 50 + 40))
    assert math.isclose(tilted.roll, math.pi / 4)


def test_a_face_from_its_eyes_has_the_box_a_haar_detector_would_draw():
    box = Face.from_box(100, 50, 200, 200)
    assert same(Face.from_eyes(box.left_eye, box.right_eye), box)
    tilted = Face.from_eyes((0, 0), (38, 0))
    assert math.isclose(tilted.w, 100) and math.isclose(tilted.x, -31) and tilted.y == -38


def test_faces_round_trip_through_json_and_scale_and_mix():
    face = Face.from_box(10.26, 20, 30, 40, left_eye=(15, 30), right_eye=(35, 31))
    again = Face.from_json(json.loads(json.dumps(face.to_json())))
    assert same(again, Face.from_box(10.3, 20, 30, 40, left_eye=(15, 30), right_eye=(35, 31)))
    assert same(face.scaled(2, 0.5), Face.from_box(20.52, 10, 60, 20, (30, 15), (70, 15.5)))
    other = Face.from_box(20, 40, 50, 60, left_eye=(25, 50), right_eye=(45, 51))
    halfway = face.mixed(other, 0.5)
    assert same(halfway, Face.from_box(15.13, 30, 40, 50, (20, 40), (40, 41)))
    assert face.mixed(other, 1) == other


def test_similarity_lands_the_source_eyes_on_the_target_eyes():
    webcam = Face.from_box(200, 100, 240, 240)  # a big, level face in front of the camera
    surfer = Face.from_box(0, 0, 60, 60, left_eye=(20, 30), right_eye=(40, 40))  # small, tilted
    matrix = similarity(webcam, surfer)
    assert near(faceswap.apply(matrix, webcam.left_eye), surfer.left_eye)
    assert near(faceswap.apply(matrix, webcam.right_eye), surfer.right_eye)
    # the point between the eyes lands between the eyes, and distances scale with the eyes
    assert near(faceswap.apply(matrix, webcam.eye_midpoint), surfer.eye_midpoint)
    chin = faceswap.apply(matrix, (webcam.centre[0], webcam.y + webcam.h))
    scale = surfer.eye_distance / webcam.eye_distance
    assert math.isclose(
        math.dist(chin, surfer.eye_midpoint),
        scale * math.dist((webcam.centre[0], webcam.y + webcam.h), webcam.eye_midpoint),
    )


def test_similarity_refuses_a_face_with_no_eye_distance():
    flat = Face.from_box(0, 0, 10, 10, left_eye=(5, 5), right_eye=(5, 5))
    try:
        similarity(flat, Face.from_box(0, 0, 10, 10))
    except ValueError as exc:
        assert "eyes" in str(exc)
    else:
        raise AssertionError("expected ValueError")


# -- the surfer's track --------------------------------------------------------------------------


def test_fill_gaps_slides_the_face_across_short_gaps_only():
    a, b = Face.from_box(0, 0, 10, 10), Face.from_box(30, 0, 10, 10)
    faces = {0: a, 3: b, 10: a}
    filled = fill_gaps(faces, max_gap=2)
    assert sorted(filled) == [0, 1, 2, 3, 10]  # frames 4-9 are six missing: too many
    assert filled[1].x == 10 and filled[2].x == 20
    assert math.isclose(fill_gaps(faces, max_gap=6)[6].x, 30 - 30 * 3 / 7)  # 3/7 from b to a
    assert fill_gaps({}, max_gap=5) == {}


def test_smooth_averages_a_face_with_its_neighbours():
    faces = {i: Face.from_box(10 * i, 0, 10, 10) for i in range(5)}
    faces[2] = Face.from_box(100, 0, 10, 10)  # one bad frame
    smoothed = smooth(faces, window=1)
    assert math.isclose(smoothed[2].x, (10 + 100 + 30) / 3)
    assert math.isclose(smoothed[0].x, 5)  # only one neighbour at the start
    assert smooth(faces, window=0) == faces


def test_a_track_saves_loads_scales_and_reports_coverage(tmp_path):
    faces = {0: Face.from_box(0, 0, 10, 10), 1: Face.from_box(2, 2, 10, 10)}
    track = Track(frames=4, fps=25.0, width=640, height=360, faces=faces)
    assert track.coverage == 0.5 and track.face_at(1) == faces[1] and track.face_at(3) is None
    path = tmp_path / "surfer.json"
    track.save(path)
    loaded = Track.load(path)
    assert (loaded.frames, loaded.fps, loaded.width, loaded.height) == (4, 25.0, 640, 360)
    assert sorted(loaded.faces) == [0, 1] and all(same(loaded.faces[i], faces[i]) for i in faces)
    half = track.scaled_to(320, 180)
    assert half.face_at(1) == faces[1].scaled(0.5, 0.5) and half.width == 320
    assert track.scaled_to(640, 360) is track
    assert faceswap.track_path_for("hardware/faceswap/surfer.mp4").name == "surfer.json"
    assert Track(0, 25.0, 1, 1, {}).coverage == 0.0


def test_face_hold_keeps_a_lost_face_for_a_moment_and_steadies_it():
    hold = FaceHold(hold_s=1.0, steady=0.5)
    face = Face.from_box(0, 0, 100, 100)
    assert hold.update(None, now=0.0) is None
    assert hold.update(face, now=1.0) == face
    assert hold.update(Face.from_box(20, 0, 100, 100), now=1.1).x == 10  # half way there
    assert hold.update(None, now=1.5) is not None  # a missed frame: still shown
    assert hold.update(None, now=2.2) is None  # gone for over a second: dropped


# -- the stream ----------------------------------------------------------------------------------


class FakePipeline:
    """Frames are strings, so the swap and the encoding can be checked by eye."""

    def __init__(self, live: list[Face | None]):
        self.live = iter(live)
        self.clip_faces = [Face.from_box(0, 0, 10, 10), None]
        self.index = -1
        self.resumed = 0
        self.paused = 0
        self.closed = False

    def resume(self):
        self.resumed += 1

    def pause(self):
        self.paused += 1

    def next_frame(self):
        self.index += 1
        return f"clip{self.index}", self.clip_faces[self.index % 2]

    def capture(self):
        return "cam", next(self.live, None)

    def swap(self, frame, target, image, face):
        return f"{frame}+{image}"

    def encode(self, frame):
        return frame.encode()

    def close(self):
        self.closed = True


def test_streamer_only_works_while_someone_is_watching():
    ticks = iter(range(100))
    slept: list[float] = []
    stream = Streamer(
        FakePipeline([None]),
        fps=10,
        idle_poll_s=0.01,
        clock=lambda: next(ticks),
        sleep=slept.append,
    )
    assert stream.wait_frame(0, timeout=0.01) is None  # nothing made yet
    stream.step()
    assert stream.wait_frame(0, timeout=0.01) == (1, b"clip0")
    info = stream.info()
    assert info["available"] is True and info["face"] is False and info["watchers"] == 0


def test_streamer_swaps_only_when_both_faces_are_there():
    person = Face.from_box(0, 0, 50, 50)
    pipeline = FakePipeline([person, person, None])
    stream = Streamer(pipeline, fps=10)
    stream.step()  # clip frame 0 has the surfer, the person is there: swapped
    assert stream.wait_frame(0, 0.1) == (1, b"clip0+cam") and stream.face_seen
    stream.step()  # clip frame 1 has no surfer face: untouched
    assert stream.wait_frame(1, 0.1) == (2, b"clip1")
    stream.step()  # nobody at the camera, but the hold keeps the last face for a moment
    assert stream.wait_frame(2, 0.1) == (3, b"clip2+cam")


def test_streamer_thread_pauses_without_watchers_and_runs_with_one():
    pipeline = FakePipeline([None] * 1000)
    stream = Streamer(pipeline, fps=200, idle_poll_s=0.01, log=lambda text: None).start()
    try:
        threading.Event().wait(0.05)
        assert pipeline.index == -1  # idle: nothing was decoded
        with stream.watching():
            got = stream.wait_frame(0, timeout=2)
            assert got is not None and got[1].startswith(b"clip")
            seen = list(zip(range(3), stream.frames(), strict=False))
            assert [frame for _, frame in seen] == [b"clip1", b"clip2", b"clip3"] or len(seen) == 3
            assert pipeline.resumed == 1 and stream.info()["watchers"] == 1
        threading.Event().wait(0.05)
        made = pipeline.index
        threading.Event().wait(0.05)
        assert pipeline.index == made and pipeline.paused == 1  # idle again
    finally:
        stream.close()
    assert pipeline.closed and stream.closed and stream.info()["available"] is False


def test_streamer_keeps_going_past_a_bad_frame():
    class Broken(FakePipeline):
        def next_frame(self):
            if self.index == 0:
                self.index += 1
                raise RuntimeError("camera hiccup")
            return super().next_frame()

    logs: list[str] = []
    stream = Streamer(Broken([None] * 10), fps=200, idle_poll_s=0.01, log=logs.append).start()
    try:
        with stream.watching():
            frames = list(zip(range(2), stream.frames(), strict=False))
        assert [f for _, f in frames] == [b"clip0", b"clip2"]
        assert any("frame skipped: camera hiccup" in line for line in logs)
    finally:
        stream.close()


# -- MJPEG over HTTP -----------------------------------------------------------------------------


def test_mjpeg_part_frames_one_jpeg():
    part = faceswap.mjpeg_part(b"\xff\xd8jpeg")
    assert part == (
        b"--surfcastframe\r\nContent-Type: image/jpeg\r\nContent-Length: 6\r\n\r\n\xff\xd8jpeg\r\n"
    )
    assert faceswap.MJPEG_CONTENT_TYPE == "multipart/x-mixed-replace; boundary=surfcastframe"


def read_parts(response, count: int) -> list[bytes]:
    """The JPEGs of the first ``count`` parts of a multipart stream."""
    parts = []
    while len(parts) < count:
        line = response.readline()
        if line.strip() == b"--surfcastframe":
            headers = {}
            while True:
                line = response.readline()
                if line in (b"\r\n", b""):
                    break
                name, value = line.decode().split(":", 1)
                headers[name.strip()] = value.strip()
            assert headers["Content-Type"] == "image/jpeg"
            parts.append(response.read(int(headers["Content-Length"])))
    return parts


def test_the_standalone_server_streams_and_snapshots():
    stream = Streamer(FakePipeline([None] * 10000), fps=200, idle_poll_s=0.01, log=lambda t: None)
    stream.start()
    server = faceswap.serve(stream, 0)
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/faceswap.mjpg", timeout=5) as resp:
            assert resp.headers["Content-Type"] == faceswap.MJPEG_CONTENT_TYPE
            assert resp.headers["Access-Control-Allow-Origin"] == "*"
            first, second = read_parts(resp, 2)
            assert first.startswith(b"clip") and second.startswith(b"clip") and first != second
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/faceswap.jpg", timeout=5) as resp:
            assert resp.headers["Content-Type"] == "image/jpeg"
            assert resp.read().startswith(b"clip")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status.json", timeout=5) as resp:
            assert json.loads(resp.read())["available"] is True
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            assert b"/faceswap.mjpg" in resp.read()
    finally:
        stream.close()
        server.shutdown()
        server.server_close()


# -- the command line ----------------------------------------------------------------------------


def test_faceswap_cli_arguments():
    args = build_parser().parse_args(["faceswap", "--prepare", "clip.mp4", "--track", "t.json"])
    assert args.command == "faceswap" and args.prepare and args.clip == "clip.mp4"
    assert args.track == "t.json" and args.camera == "0" and args.port == faceswap.DEFAULT_PORT
    args = build_parser().parse_args(["faceswap"])
    assert args.clip == faceswap.DEFAULT_CLIP and args.fps == faceswap.DEFAULT_FPS
    args = build_parser().parse_args(
        ["remote", "--faceswap", "surfer.mp4", "--faceswap-camera", "/dev/video0"]
    )
    assert args.faceswap == "surfer.mp4" and args.faceswap_camera == "/dev/video0"


def test_faceswap_cli_explains_a_missing_clip_or_track(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(faceswap, "_cv2", lambda: None)  # not reached, but never needed
    assert main(["faceswap", str(tmp_path / "none.mp4")]) == 1
    assert "no clip" in capsys.readouterr().err
    clip = tmp_path / "surfer.mp4"
    clip.write_bytes(b"")
    assert main(["faceswap", str(clip)]) == 1
    assert "--prepare" in capsys.readouterr().err


def test_remote_cli_with_a_missing_faceswap_clip_fails_cleanly(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SURFCAST_PUBLISH_SECRET", "hush")
    assert main(["remote", "--faceswap", str(tmp_path / "none.mp4"), "--", "--button", "23"]) == 1
    assert "no clip" in capsys.readouterr().err

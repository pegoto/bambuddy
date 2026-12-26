"""H.264 passthrough of the printer camera (#2706)."""

import asyncio
import os
import shutil
import struct

import pytest

from backend.app.services import camera_h264
from backend.app.services.camera_h264 import H264Hub, Mp4Splitter, Session, watch


def box(kind: bytes, body: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(body)) + kind + body


def fragment(key: bool, payload: bytes = b"x", style="first") -> bytes:
    flags = 0x2000000 if key else 0x1010000
    if style == "first":
        tfhd = box(b"tfhd", struct.pack(">II", 0x020000, 1))
        trun = box(b"trun", struct.pack(">IIiI", 0x5, 1, 0, flags))
    elif style == "default":
        tfhd = box(b"tfhd", struct.pack(">IIIII", 0x020038, 1, 1, 1, flags))
        trun = box(b"trun", struct.pack(">II", 0, 1))
    else:
        tfhd = box(b"tfhd", struct.pack(">II", 0x020000, 1))
        trun = box(b"trun", struct.pack(">IIIII", 0x700, 1, 1, 1, flags))
    return box(b"moof", box(b"mfhd", b"\0" * 8) + box(b"traf", tfhd + trun)) + box(b"mdat", payload)


INIT = box(b"ftyp", b"iso5") + box(b"moov", b"avcC")


@pytest.fixture(autouse=True)
def clean():
    yield
    camera_h264._hubs.clear()
    camera_h264._mjpeg_viewers.clear()


@pytest.mark.parametrize("style", ["first", "default", "sample"])
@pytest.mark.parametrize("step", [1, 7, 10_000])
def test_splits_at_any_chunk_size(style, step):
    data = INIT + fragment(True, style=style) + fragment(False, style=style)
    splitter, out = Mp4Splitter(), []
    for at in range(0, len(data), step):
        out += splitter.feed(data[at : at + step])
    assert [kind for kind, _ in out] == ["init", "key", "delta"]
    assert b"".join(part for _, part in out) == data


def test_garbage_is_refused():
    with pytest.raises(ValueError):
        Mp4Splitter().feed(b"\0\0\0\1junkjunk")


def _drain(viewer):
    out = list(viewer.queue)
    viewer.queue.clear()
    return out


def test_a_late_viewer_starts_at_the_last_keyframe():
    hub = H264Hub()
    for kind, data in (("init", b"I"), ("key", b"K1"), ("delta", b"d1"), ("key", b"K2"), ("delta", b"d2")):
        hub.publish(kind, data)
    with hub.viewer() as viewer:
        hub.publish("delta", b"d3")
        assert _drain(viewer) == [b"I", b"K2", b"d2", b"d3"]
    assert not hub.watched


def test_a_slow_viewer_resumes_at_a_keyframe():
    hub = H264Hub()
    with hub.viewer() as viewer:
        hub.publish("init", b"I")
        hub.publish("key", b"K1")
        for _ in range(camera_h264._QUEUE_FRAGMENTS):
            hub.publish("delta", b"d")
        hub.publish("key", b"K2")
        got = _drain(viewer)
        assert got[0] == b"I" and got[-1] == b"K2" and b"d" not in got


def test_a_new_session_sends_a_new_init_and_no_old_video():
    hub = H264Hub()
    with hub.viewer() as viewer:
        hub.publish("init", b"I1")
        hub.publish("key", b"K1")
        hub.reset()
        hub.publish("delta", b"stray")
        hub.publish("init", b"I2")
        hub.publish("delta", b"undecodable")
        hub.publish("key", b"K2")
        assert _drain(viewer) == [b"I1", b"K1", b"I2", b"K2"]


BASE = ["ffmpeg", "-i", "url", "-f", "mjpeg", "-r", "10", "-an", "-"]


async def test_ffmpeg_runs_as_before_without_h264_viewers():
    with camera_h264.mjpeg_viewer(1):
        assert Session(1).command(BASE) == (BASE, {})
    assert Session(None).command(BASE) == (BASE, {})


async def test_outputs_follow_the_viewers():
    with camera_h264.hub(1).viewer():
        alone = Session(1)
        cmd, kwargs = alone.command(BASE)
        assert cmd[1:3] == ["-skip_frame", "nokey"] and "-r" not in cmd
        assert cmd[-1] == f"pipe:{kwargs['pass_fds'][0]}"
        assert not alone.outgrown()
        with camera_h264.mjpeg_viewer(1):
            assert alone.outgrown()
            both = Session(1)
            cmd, _ = both.command(BASE)
            assert "-skip_frame" not in cmd and "-r" in cmd
            assert not both.outgrown()
            await both.aclose()
        assert not both.outgrown()  # more than needed is not worth a restart
        await alone.aclose()
    with camera_h264.mjpeg_viewer(1):
        plain = Session(1)
        assert not plain.outgrown()
        with camera_h264.hub(1).viewer():
            assert plain.outgrown()


async def test_no_file_descriptors_leak():
    before = len(os.listdir("/proc/self/fd"))
    with camera_h264.hub(1).viewer():
        for _ in range(5):
            session = Session(1)
            session.command(BASE)
            await session.aclose()
        for _ in range(5):
            session = Session(1)
            session.command(BASE)
            session.start()
            await asyncio.sleep(0)
            await session.aclose()
    await asyncio.sleep(0.05)
    assert len(os.listdir("/proc/self/fd")) == before


async def test_watch_ends_with_its_seat_and_releases_it():
    released = []

    async def seat():
        try:
            for _ in range(3):
                await asyncio.sleep(0.01)
                yield b"jpeg"
        finally:
            released.append(True)

    async def take():
        assert camera_h264.hub(1).watched  # joined before ffmpeg could start
        return seat()

    camera_h264.hub(1).publish("init", b"I")
    assert [part async for part in watch(1, take)] == [b"I"]
    assert released == [True]
    assert not camera_h264.hub(1).watched

    # The client leaving first releases it too.
    segments = watch(1, take)
    await anext(segments)
    await asyncio.sleep(0.005)
    await segments.aclose()
    assert not camera_h264.hub(1).watched


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_with_real_ffmpeg(tmp_path):
    """The added output is a playable stream and leaves the pictures alone."""
    source = tmp_path / "in.mkv"
    made = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=3",
        "-c:v", "libx264", "-g", "30", "-bf", "0", str(source),
    )  # fmt: skip
    if await made.wait():
        pytest.skip("this ffmpeg has no libx264")
    base = ["ffmpeg", "-loglevel", "error", "-i", str(source), "-f", "mjpeg", "-q:v", "5", "-r", "10", "-an", "-"]
    with camera_h264.hub(1).viewer() as viewer:
        session = Session(1)
        cmd, kwargs = session.command(base)
        process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, **kwargs)
        session.start()
        pictures = await process.stdout.read()
        assert await process.wait() == 0
        await session._task
        await session.aclose()
        out = _drain(viewer)
    assert pictures.count(b"\xff\xd8\xff") == 3  # one per keyframe
    result = tmp_path / "out.mp4"
    result.write_bytes(b"".join(out))
    probe = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=codec_name,nb_read_frames",
        "-of", "csv=p=0", str(result), stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    assert (await probe.stdout.read()).decode().strip() == "h264,90"


async def test_an_external_camera_restarts_at_once_for_an_h264_viewer(monkeypatch):
    """Its ffmpeg starts again with the output, without the wait after a drop."""
    from backend.app.services import external_camera

    sessions = []

    async def fake_stream(url, fps, *, on_process, freeze, h264):
        sessions.append(h264.h264)
        while not h264.outgrown():
            yield b"jpeg"
            await asyncio.sleep(0)

    monkeypatch.setattr(external_camera, "_stream_rtsp", fake_stream)
    monkeypatch.setattr(external_camera.asyncio, "sleep", asyncio.sleep)
    stream = external_camera.generate_mjpeg_stream("rtsp://cam/x", "rtsp", h264_printer_id=1)
    with camera_h264.mjpeg_viewer(1):
        await anext(stream)
        with camera_h264.hub(1).viewer():
            await asyncio.wait_for(anext(stream), 1)
            await asyncio.wait_for(anext(stream), 1)
            assert sessions == [False, True]
    await stream.aclose()


async def test_a_live_view_switch_does_not_touch_an_external_picture(monkeypatch):
    monkeypatch.setattr(camera_h264.camera_switch, "is_stale", lambda *_: True)
    with camera_h264.hub(1).viewer():
        for built_in in (True, False):
            session = Session(1, built_in=built_in)
            session.command(BASE)
            session.start()
            await asyncio.sleep(0)
            assert camera_h264.hub(1).outdated() is built_in
            await session.aclose()


@pytest.mark.parametrize(
    ("enabled", "relays", "external"), [(True, False, True), (True, True, False), (False, False, False)]
)
def test_a_relayed_feed_follows_the_live_view_switch(enabled, relays, external):
    from types import SimpleNamespace

    from backend.app.utils.printer_cameras import live_view_is_external

    printer = SimpleNamespace(
        external_camera_enabled=enabled, external_camera_url="rtsp://relay/h2d", external_camera_relays_printer=relays
    )
    assert live_view_is_external(printer) is external


async def test_detection_waits_for_its_camera_on_a_relayed_feed(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from backend.app.services import external_camera, failure_detection_camera as detection

    printer = SimpleNamespace(
        external_camera_enabled=True,
        external_camera_url="rtsp://relay/h2d",
        external_camera_type="rtsp",
        external_camera_snapshot_url=None,
        external_camera_relays_printer=True,
        detection_camera=None,
        ip_address="192.0.2.1",
    )
    db = MagicMock(get=AsyncMock(return_value=printer))
    session = MagicMock(__aenter__=AsyncMock(return_value=db), __aexit__=AsyncMock(return_value=False))
    monkeypatch.setattr(external_camera, "capture_frame", AsyncMock(return_value=b"jpeg"))
    monkeypatch.setattr("backend.app.api.routes.camera.live_frame_for_capture", lambda _id: (False, None))
    live = {"camera": "birdseye"}
    monkeypatch.setattr(detection, "live_camera_for", lambda _state: live["camera"])
    views: list[str] = []

    with pytest.raises(detection.CameraNotLiveError):
        await detection.capture_detection_frame(1, session_factory=lambda: session, on_view=views.append)
    live["camera"] = "chamber"
    assert await detection.capture_detection_frame(1, session_factory=lambda: session, on_view=views.append) == b"jpeg"
    printer.external_camera_relays_printer = False
    live["camera"] = "birdseye"
    assert await detection.capture_detection_frame(1, session_factory=lambda: session, on_view=views.append) == b"jpeg"
    assert views == ["chamber", detection.EXTERNAL]

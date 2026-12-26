"""The printer camera's own H.264, passed on without re-encoding (#2706).

A printer allows one camera connection, so the passthrough is a second output
of the ffmpeg behind the MJPEG stream, not a stream of its own: while someone
watches H.264, that ffmpeg also copies the video into fragmented MP4 on an
extra pipe, and ``H264Hub`` hands the fragments to the viewers. Without H.264
viewers ffmpeg runs exactly as before. With only H.264 viewers it decodes just
the keyframes, for the snapshots and print checks that read the last picture.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from collections import Counter, deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator

from backend.app.services import camera_switch

logger = logging.getLogger(__name__)

# ffmpeg closes a fragment at every keyframe and at least this often (us).
_FRAGMENT_US = "200000"
# About 12 s of video. A viewer this far behind restarts at the next keyframe.
_QUEUE_FRAGMENTS = 60
# One keyframe interval is about 1 s; more than this is not kept for joiners.
_MAX_BACKLOG = 50
_MAX_BOX = 32 * 1024 * 1024

# pass_fds does not exist on Windows.
SUPPORTED = sys.platform != "win32"


def _boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """``(type, body start, end)`` of the MP4 boxes in ``data[start:end]``."""
    while start + 8 <= end:
        size = int.from_bytes(data[start : start + 4], "big")
        if size < 8 or start + size > end:
            return
        yield data[start + 4 : start + 8], start + 8, start + size
        start += size


def starts_with_keyframe(moof: bytes) -> bool:
    """Whether the first sample of a movie fragment can be decoded on its own."""
    for kind, start, end in _boxes(moof, 8, len(moof)):
        if kind != b"traf":
            continue
        default: int | None = None
        for sub, body, _end in _boxes(moof, start, end):
            flags = int.from_bytes(moof[body + 1 : body + 4], "big")
            if sub == b"tfhd" and flags & 0x20:
                # After the track id: the optional fields that are present.
                at = body + 8 + 8 * bool(flags & 0x1) + 4 * bool(flags & 0x2)
                at += 4 * bool(flags & 0x8) + 4 * bool(flags & 0x10)
                default = int.from_bytes(moof[at : at + 4], "big")
            elif sub == b"trun":
                at = body + 8 + 4 * bool(flags & 0x1)
                if flags & 0x4:
                    default = int.from_bytes(moof[at : at + 4], "big")
                elif flags & 0x400:
                    at += 4 * bool(flags & 0x100) + 4 * bool(flags & 0x200)
                    default = int.from_bytes(moof[at : at + 4], "big")
                break
        # sample_is_non_sync_sample
        return default is not None and not default & 0x10000
    return False


class Mp4Splitter:
    """Cuts ffmpeg's output into the init segment and whole fragments."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._head = b""
        self._moof = b""

    def feed(self, data: bytes) -> list[tuple[str, bytes]]:
        """The segments completed by ``data``: ``("init" | "key" | "delta", bytes)``."""
        self._buffer += data
        out: list[tuple[str, bytes]] = []
        while len(self._buffer) >= 8:
            size = int.from_bytes(self._buffer[:4], "big")
            if size < 8 or size > _MAX_BOX:
                raise ValueError(f"Unexpected MP4 box size {size}")
            if len(self._buffer) < size:
                break
            box = bytes(self._buffer[:size])
            del self._buffer[:size]
            kind = box[4:8]
            if kind == b"ftyp":
                self._head = box
            elif kind == b"moov":
                out.append(("init", self._head + box))
            elif kind == b"moof":
                self._moof = box
            elif kind == b"mdat" and self._moof:
                out.append(("key" if starts_with_keyframe(self._moof) else "delta", self._moof + box))
                self._moof = b""
        return out


class _Viewer:
    def __init__(self) -> None:
        self.queue: deque[bytes] = deque()
        self.ready = asyncio.Event()
        # Until the next keyframe nothing it is sent could be shown.
        self.waiting = True

    def put(self, data: bytes) -> None:
        self.queue.append(data)
        self.ready.set()


class H264Hub:
    """One printer's H.264 fragments and who watches them."""

    def __init__(self) -> None:
        self._viewers: set[_Viewer] = set()
        self._init: bytes | None = None
        self._backlog: list[bytes] = []
        # Whether the running session still shows the camera before a switch.
        self.outdated: Callable[[], bool] = lambda: False

    @property
    def watched(self) -> bool:
        return bool(self._viewers)

    def reset(self) -> None:
        """A new ffmpeg session: its init segment and a keyframe come first."""
        self._init = None
        self._backlog = []
        for viewer in self._viewers:
            viewer.waiting = True

    def publish(self, kind: str, data: bytes) -> None:
        if kind == "init":
            self.reset()
            self._init = data
            for viewer in self._viewers:
                viewer.put(data)
            return
        if self._init is None:
            return
        if kind == "key":
            self._backlog = [data]
        elif self._backlog:
            if len(self._backlog) < _MAX_BACKLOG:
                self._backlog.append(data)
            else:
                self._backlog = []
        for viewer in self._viewers:
            if len(viewer.queue) >= _QUEUE_FRAGMENTS:
                viewer.queue.clear()
                viewer.waiting = True
                # An init segment may have been among what was dropped.
                viewer.put(self._init)
            if kind == "key":
                viewer.waiting = False
            if not viewer.waiting:
                viewer.put(data)

    @contextlib.contextmanager
    def viewer(self) -> Iterator[_Viewer]:
        viewer = _Viewer()
        if self.outdated():
            self.reset()
        if self._init is not None:
            viewer.put(self._init)
            if self._backlog:
                viewer.waiting = False
                for fragment in self._backlog:
                    viewer.put(fragment)
        self._viewers.add(viewer)
        try:
            yield viewer
        finally:
            self._viewers.discard(viewer)


_hubs: dict[int, H264Hub] = {}
_mjpeg_viewers: Counter[int] = Counter()


def hub(printer_id: int) -> H264Hub:
    return _hubs.setdefault(printer_id, H264Hub())


@contextlib.contextmanager
def mjpeg_viewer(printer_id: int) -> Iterator[None]:
    """Someone watches the MJPEG stream, so it needs its full frame rate."""
    _mjpeg_viewers[printer_id] += 1
    try:
        yield
    finally:
        _mjpeg_viewers[printer_id] -= 1
        if _mjpeg_viewers[printer_id] <= 0:
            del _mjpeg_viewers[printer_id]


class Session:
    """What one ffmpeg run sends for its printer, chosen when it starts."""

    def __init__(self, printer_id: int | None, *, built_in: bool = True) -> None:
        self._printer_id = printer_id
        # A live-view switch changes only the printer's own camera (#3870).
        self._built_in = built_in
        self.h264 = SUPPORTED and printer_id is not None and printer_id in _hubs and _hubs[printer_id].watched
        self.keyframes_only = self.h264 and not _mjpeg_viewers[printer_id]
        self._started = time.monotonic()
        self._read_fd: int | None = None
        self._write_fd: int | None = None
        self._task: asyncio.Task | None = None

    def outgrown(self) -> bool:
        """Whether a viewer who came since needs an output this run lacks."""
        if self._printer_id is None:
            return False
        if self.keyframes_only and _mjpeg_viewers[self._printer_id]:
            return True
        found = _hubs.get(self._printer_id)
        return SUPPORTED and not self.h264 and found is not None and found.watched

    def command(self, base: list[str]) -> tuple[list[str], dict]:
        """``base`` with this run's outputs, and the arguments to spawn it with."""
        if not self.h264:
            return base, {}
        self._read_fd, self._write_fd = os.pipe()
        cmd = list(base)
        if self.keyframes_only:
            at = cmd.index("-i")
            cmd[at:at] = ["-skip_frame", "nokey"]
            rate = cmd.index("-r")
            # As they come: about one per second.
            cmd[rate : rate + 2] = ["-fps_mode", "passthrough"]
        cmd += ["-map", "0:v:0", "-c:v", "copy", "-an", "-f", "mp4"]
        # delay_moov: the header waits for the first frame, which may be the
        # only place the camera gives the decoder settings.
        cmd += ["-movflags", "empty_moov+delay_moov+default_base_moof+frag_keyframe"]
        cmd += ["-frag_duration", _FRAGMENT_US, "-flush_packets", "1", f"pipe:{self._write_fd}"]
        return cmd, {"pass_fds": (self._write_fd,)}

    def start(self) -> None:
        """ffmpeg runs: read its H.264 output, always, or it would block."""
        self._close_write()
        if self._read_fd is not None:
            fd, self._read_fd = self._read_fd, None
            self._task = asyncio.create_task(self._pump(os.fdopen(fd, "rb", buffering=0)))

    def _close_write(self) -> None:
        if self._write_fd is not None:
            os.close(self._write_fd)
            self._write_fd = None

    async def _pump(self, pipe) -> None:
        feed = hub(self._printer_id)
        feed.reset()
        feed.outdated = lambda: self._built_in and camera_switch.is_stale(self._printer_id, self._started)
        reader = asyncio.StreamReader()
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), pipe
        )
        splitter: Mp4Splitter | None = Mp4Splitter()
        try:
            while data := await reader.read(65536):
                # The picture of the camera before a switch (#3870).
                if splitter is None or feed.outdated():
                    continue
                try:
                    for kind, segment in splitter.feed(data):
                        feed.publish(kind, segment)
                except ValueError as e:
                    logger.error("H.264 output of printer %s is not usable: %s", self._printer_id, e)
                    splitter = None
        finally:
            transport.close()
            # Its last picture is no start for whoever joins next.
            feed.reset()

    async def aclose(self) -> None:
        self._close_write()
        if self._read_fd is not None:
            os.close(self._read_fd)
            self._read_fd = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None


async def watch(
    printer_id: int, take_seat: Callable[[], Awaitable[AsyncGenerator[bytes, None]]]
) -> AsyncGenerator[bytes, None]:
    """One viewer's H.264, for as long as its seat at the MJPEG stream lasts.

    The seat keeps the shared ffmpeg running and ends with everything that ends
    an MJPEG viewer: the client leaving, /camera/stop, the printer deleted. It
    is taken after joining the hub, so a run started for it has the output.
    """

    async def hold_seat() -> None:
        async with contextlib.aclosing(await take_seat()) as frames:
            async for _ in frames:
                pass

    with hub(printer_id).viewer() as viewer:
        seat = asyncio.create_task(hold_seat())
        seat.add_done_callback(lambda _task: viewer.ready.set())
        try:
            while not seat.done():
                await viewer.ready.wait()
                viewer.ready.clear()
                while viewer.queue and not seat.done():
                    yield viewer.queue.popleft()
        finally:
            seat.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await seat

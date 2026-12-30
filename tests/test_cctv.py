import asyncio
import re
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

import server
from core import cctv
from core.media import ffmpeg_exe, probe_video
from core.video import open_video

ROOT = Path(__file__).resolve().parent.parent
FPS, FRAMES = 15, 60
START = 1_000_000   # a time in seconds, as the recorder's clock had it


def encode(path, *options, rate=FPS, frames=FRAMES):
    """A video that gets brighter from start to end."""
    subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i",
                    f"color=black:size=320x240:rate={rate},format=yuv420p,geq=lum='16+N*3':cb=128:cr=128",
                    "-frames:v", str(frames), *options, "-y", str(path)], check=True)


def pictures(codec: str, folder: Path) -> list[bytes]:
    """The coded pictures of a video, one by one."""
    raw = folder / "raw.bin"
    if codec == "h264":
        encode(raw, "-c:v", "libx264", "-bf", "0", "-x264-params", "aud=1", "-f", "h264")
        mark = b"\0\0\0\1\x09"
    else:
        encode(raw, "-c:v", "libx265", "-x265-params", "aud=1:bframes=0:log-level=none", "-f", "hevc")
        mark = b"\0\0\0\1\x46"
    data = raw.read_bytes()
    raw.unlink()
    starts = [m.start() for m in re.finditer(re.escape(mark), data)] + [len(data)]
    return [data[a:b] for a, b in zip(starts, starts[1:])]


def clock(seconds: int) -> int:
    """The way Dahua and XMEye write a time: one day in January 2025."""
    seconds -= START
    return 25 << 26 | 1 << 22 | 1 << 17 | seconds // 3600 << 12 | seconds // 60 % 60 << 6 | seconds % 60


def dav(frames, codec="h264", times=None, start=b"") -> bytes:
    """A Dahua recording, laid out as FFmpeg's libavformat/dhav.c reads it."""
    out = bytearray(start)
    for n, frame in enumerate(frames):
        at = times[n] if times else n / FPS
        extra = struct.pack("<BBBB", 0x81, 0, {"h264": 2, "hevc": 0xC}[codec], FPS)
        extra += struct.pack("<BBBBHH", 0x82, 0, 0, 0, 320, 240)
        length = 24 + len(extra) + len(frame) + 8
        out += b"DHAV" + struct.pack("<BBBBIIIHBB", 0xFD if n == 0 else 0xFC, 0, 0, 0, n, length,
                                     clock(START + int(at)), int(at * 1000) % 65535, len(extra), 0)
        out += extra + frame + b"dhav" + struct.pack("<I", length)
    return bytes(out)


def xm(frames, codec=2) -> bytes:
    """A recording of an XMEye recorder, with sound in between."""
    out = bytearray()
    for n, frame in enumerate(frames):
        if n == 0:
            out += b"\0\0\1\xfc" + struct.pack("<BBBBII", codec, FPS, 40, 30, clock(START), len(frame))
        else:
            out += b"\0\0\1\xfd" + struct.pack("<I", len(frame))
        # Sound that looks like the start of a packet must not end up in the video.
        sound = b"\0\0\1\xfd\0\0\1\x67" * 20
        out += frame + b"\0\0\1\xfa" + struct.pack("<BBH", 0xE, 2, len(sound)) + sound
    return bytes(out)


class CctvTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.h264 = pictures("h264", Path(tmp.name))
        cls.hevc = pictures("hevc", Path(tmp.name))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def convert(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return cctv.make_ordinary(path)

    def check(self, path, suffix=".mp4", tolerance=0.03):
        """Every picture once, in order, with the right frame rate and length."""
        self.assertEqual(path.suffix, suffix)
        self.assertEqual(list(self.dir.iterdir()), [path])   # the first file is gone
        cap = open_video(str(path))
        self.addCleanup(cap.release)
        self.assertAlmostEqual(cap.get(cv2.CAP_PROP_FPS), FPS, delta=FPS * tolerance)
        self.assertAlmostEqual(cap.get(cv2.CAP_PROP_FRAME_COUNT), FRAMES, delta=1)
        light = []
        while True:
            ok, picture = cap.read()
            if not ok:
                break
            light.append(picture.mean())
        self.assertEqual(len(light), FRAMES)
        self.assertEqual(light, sorted(light))

    def test_the_test_has_a_picture_per_frame(self):
        self.assertEqual((len(self.h264), len(self.hevc)), (FRAMES, FRAMES))

    def test_dav(self):
        for codec, frames in (("h264", self.h264), ("hevc", self.hevc)):
            with self.subTest(codec):
                path = self.convert("a.dav", dav(frames, codec))
                self.assertEqual(probe_video(path)[1], codec)
                self.check(path)
                path.unlink()

    def test_dav_with_something_else_in_front(self):
        self.check(self.convert("a.dav", dav(self.h264, start=b"DAHUA".ljust(0x400, b"\0"))))

    def test_dav_that_starts_in_the_middle(self):
        self.check(self.convert("a.dav", dav(self.h264, start=b"rubbish" * 9)))

    def test_dav_that_was_cut_off(self):
        path = self.convert("a.dav", dav(self.h264)[:-3000])
        cap = cv2.VideoCapture(str(path))
        self.addCleanup(cap.release)
        self.assertGreater(cap.get(cv2.CAP_PROP_FRAME_COUNT), FRAMES / 3)

    def test_pauses_and_a_changed_clock_do_not_count(self):
        for change in (5, 3600, -3600):
            with self.subTest(change):
                times = [3600 + n / FPS + (change if n >= FRAMES // 2 else 0) for n in range(FRAMES)]
                path = self.convert("a.dav", dav(self.h264, times=times))
                self.check(path, tolerance=0.05)
                path.unlink()

    def test_xmeye(self):
        for codec, frames in ((2, self.h264), (3, self.hevc)):
            with self.subTest(codec):
                path = self.convert("a.h264", xm(frames, codec))
                self.check(path)
                path.unlink()

    def test_xmeye_that_starts_in_the_middle_and_is_damaged(self):
        data = xm(self.h264)
        sound = data.rindex(b"\0\0\1\xfa")
        self.check(self.convert("a.264", b"\0\0\1\xfd rest of a packet" + data[:sound] + b"damage"))

    def test_raw(self):
        for name, frames in (("a.264", self.h264), ("a.265", self.hevc), ("a.dav", self.h264)):
            with self.subTest(name):
                path = self.convert(name, b"".join(frames))
                self.check(path)
                path.unlink()

    def test_raw_pictures_in_another_order(self):
        for name in ("a.h264", "a.asf"):
            with self.subTest(name):
                encode(self.dir / name, "-c:v", "libx264", "-bf", "3")
                path = cctv.make_ordinary(self.dir / name)
                self.check(path, suffix=".mkv")
                path.unlink()

    def test_containers_that_recorders_use(self):
        for name, fmt in (("a.ts", "mpegts"), ("a.mp4", "mpeg"), ("a.asf", "asf"), ("a.flv", "flv")):
            with self.subTest(name):
                encode(self.dir / name, "-c:v", "libx264", "-bf", "0", "-f", fmt)
                path = cctv.make_ordinary(self.dir / name)
                self.check(path)
                path.unlink()

    def test_ordinary_videos_stay_as_they_are(self):
        for name in ("a.mp4", "a.mov", "a.mkv", "a.avi"):
            path = self.dir / name
            encode(path, "-c:v", "libx264", "-pix_fmt", "yuv420p")
            before = path.read_bytes()
            self.assertEqual(cctv.make_ordinary(path), path)
            self.assertEqual(path.read_bytes(), before)

    def test_an_ordinary_video_with_another_name(self):
        encode(self.dir / "a.mp4", "-c:v", "libx264")
        self.assertEqual(cctv.make_ordinary((self.dir / "a.mp4").rename(self.dir / "a.dav")),
                         self.dir / "a.mp4")

    def test_what_cannot_be_read(self):
        for name, data in (("a.dav", b"4HKH" + bytes(range(256)) * 50), ("a.h264", b""), ("a.mp4", b"x" * 5000)):
            with self.subTest(name), self.assertRaisesRegex(cctv.UnreadableVideo, "recorder's own player"):
                self.convert(name, data)

    def test_a_full_disk_is_not_taken_for_a_short_video(self):
        fake = mock.Mock(wait=lambda: 1)

        def popen(cmd, stderr, **_):
            stderr.write(b"Error writing: No space left on device")
            Path(cmd[-1]).write_bytes(b"part")
            return fake

        with mock.patch.object(cctv.subprocess, "Popen", popen), mock.patch("builtins.print"), \
                mock.patch.object(cctv, "probe_video", return_value=("dhav", "h264", None)), \
                self.assertRaisesRegex(cctv.UnreadableVideo, "free space"):
            self.convert("a.dav", dav(self.h264))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["a.dav"])

    def test_the_upload_page_has_the_same_list(self):
        script = (ROOT / "interface/file-input/js/app.js").read_text(encoding="utf-8")
        listed = re.search(r"const EXTENSIONS = \[(.*?)\]", script, re.S).group(1)
        self.assertEqual(set(re.findall(r"'(\.\w+)'", listed)), cctv.EXTENSIONS)

    def upload(self, name, data, cancelled=False):
        async def stream():
            for at in range(0, len(data), 1000):
                yield data[at:at + 1000]
            if cancelled:
                raise ClientDisconnect

        with mock.patch.object(server, "UPLOAD_DIR", self.dir), \
                mock.patch.object(server, "_UPLOAD_BLOCK", 3500), \
                mock.patch.object(server.video_queue, "add"), \
                mock.patch.dict(server.video_store), \
                mock.patch.object(server, "_make_preview"), mock.patch.object(server, "_test_speed"):
            return asyncio.run(server.upload_video(mock.Mock(stream=stream), name))

    def test_upload(self):
        meta = self.upload("Gate A.DAV", dav(self.h264))
        self.assertEqual((meta["filename"], meta["frames"], meta["width"]), ("Gate A.DAV", FRAMES, 320))
        self.assertAlmostEqual(meta["duration"], FRAMES / FPS, delta=0.1)
        self.assertTrue(meta["original_playable"])   # shown at once, without a preview

    def test_a_failed_upload_leaves_nothing_behind(self):
        for name in ("a.dav", "a.g64x"):
            with self.assertRaises(HTTPException):
                self.upload(name, b"nothing" * 100)
        with self.assertRaisesRegex(HTTPException, "cancelled"):
            self.upload("a.dav", dav(self.h264), cancelled=True)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_the_file_is_kept_as_it_was_sent(self):
        path = self.dir / "original.mp4"
        encode(path, "-c:v", "libx264")
        data = path.read_bytes()
        path.unlink()
        meta = self.upload("a.mp4", data)
        self.assertEqual(Path(meta["path"]).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()

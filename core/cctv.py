"""Turns the files that CCTV recorders write into ordinary videos.

Recorders save in formats of their own. Dahua, and the brands that sell its
recorders under their own name, use .dav. Hikvision gives its files the name .mp4 although they are
something else. Cheap recorders that work with the XMEye app write .h264 files.
The video inside is nearly always ordinary H.264 or H.265, but the length and
the frame rate are missing or wrong, and counting relies on both.

So the video is put into an ordinary file as soon as it is uploaded, without
changing the pictures. That is about as quick as copying the file. Nothing
after it, drawing, counting or results, has to know about recorders.
"""
import mmap
import re
import subprocess
import tempfile
from pathlib import Path

from core.media import ffmpeg_exe, probe_video

# What an ordinary file is called, by what FFmpeg calls it. The first name is
# for a file that had a different one.
_ORDINARY = {
    "mov,mp4,m4a,3gp,3g2,mj2": (".mp4", ".mov"),
    "matroska,webm": (".mkv", ".webm"),
    "avi": (".avi",),
}

# Recorder files do not always begin the way FFmpeg expects. This is what to
# read them as when it does not recognise one.
_READ_AS = {
    ".dav": "dhav",
    ".h264": "h264", ".264": "h264", ".avc": "h264",
    ".h265": "hevc", ".265": "hevc", ".hevc": "hevc",
    ".ts": "mpegts", ".mts": "mpegts", ".m2ts": "mpegts",
    ".ps": "mpeg", ".mpg": "mpeg", ".mpeg": "mpeg", ".mp4": "mpeg",
    ".ifv": "ifv", ".lvf": "lvf",
}

# The upload page has the same list, in interface/file-input/js/app.js.
EXTENSIONS = {
    ".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v", ".3gp",
    ".asf", ".wmv", ".flv", ".vob", ".dat", ".mjpg", ".mjpeg",
    *_READ_AS,
}

_RAW = ("h264", "hevc")   # only pictures, with no times
_RAW_FPS = 25.0           # what recorders use in India and Europe when a file does not say

# A recorder that only records movement, or whose clock was set, leaves a jump
# in the times. Longer than this and it is taken out, or the frame rate would
# come out far too low.
_LONGEST_GAP_SECONDS = 2

EXPORT_HINT = ("If it comes from a CCTV recorder, open it in the recorder's own player "
               "and export it as MP4 or AVI.")


class UnreadableVideo(Exception):
    """The message is shown to the user."""


def make_ordinary(src: Path) -> Path:
    """Returns an ordinary video with the same pictures. That is the file itself
    if it is one already. Otherwise the new file takes its place."""
    packets = xm_start(src)
    if packets is not None:
        read_as, codec, fps = _xm_format(src, packets)
        return _convert(src, read_as, codec, fps, packets, known_times=False)

    usual = _READ_AS.get(src.suffix.lower())
    read_as = None
    try:
        fmt, codec, _ = probe_video(src)
        # A recorder file can be taken for the raw video that is inside it.
        unsure = fmt in _RAW and usual not in (None, fmt)
    except RuntimeError:
        fmt = codec = None
        unsure = usual is not None
    if unsure:
        try:
            fmt, codec, _ = probe_video(src, usual)
            read_as = usual
        except RuntimeError:
            pass
    if codec in (None, "none"):
        raise UnreadableVideo(f"This video could not be read. {EXPORT_HINT}")

    if fmt in _ORDINARY:
        names = _ORDINARY[fmt]
        return src if src.suffix.lower() in names else src.replace(src.with_suffix(names[0]))
    # ASF only has the time at which each picture is stored.
    return _convert(src, read_as, codec, _raw_fps(src, fmt) if fmt in _RAW else None,
                    known_times=fmt not in (*_RAW, "asf"))


def _convert(src: Path, read_as: str | None, codec: str, fps: float | None = None,
             packets: int | None = None, known_times: bool = True) -> Path:
    """Put the video of src into a new file and delete src.

    fps: for a video without times. packets: where the first XMEye packet is.
    known_times: whether src says when each picture is shown.
    """
    # Computers read MP4 fastest, but it needs correct times and does not take
    # every kind of video.
    mp4 = codec in ("h264", "hevc", "mpeg4")
    # Not with_suffix: src may have the name of the new file.
    dest = src.with_name(f"{src.stem}_video{'.mp4' if mp4 else '.mkv'}")
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
           "-dts_delta_threshold", str(_LONGEST_GAP_SECONDS)]
    if read_as:
        cmd += ["-f", read_as]
    cmd += ["-i", str(src) if packets is None else "pipe:0", "-map", "0:v:0", "-c", "copy"]
    if fps:
        cmd += ["-bsf:v", f"setts=ts=N/({fps}*TB)"]
    if codec == "hevc" and mp4:
        cmd += ["-tag:v", "hvc1"]   # the only name for H.265 that a Mac accepts
    cmd += ["-y", str(dest)]

    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL if packets is None else subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=errors)
        if packets is not None:
            try:
                with process.stdin:
                    for frame in xm_frames(src, packets):
                        process.stdin.write(frame)
            except OSError:
                pass   # FFmpeg stopped early, and says why
        process.wait()
        errors.seek(0)
        said = errors.read().decode("utf-8", "replace").strip()

    # A recording that was cut off ends with an error too, and what came before
    # is good. A full disk is different: the rest would be missing unnoticed.
    problem = None
    if "No space left" in said:
        problem = "There is not enough free space on the disk to prepare this video."
    elif not dest.is_file() or not _has_video(dest):
        problem = f"This video could not be read. {EXPORT_HINT}"
    if problem:
        print(f"[Upload] Could not convert {src.name}: {said[-500:]}")
        dest.unlink(missing_ok=True)
        raise UnreadableVideo(problem)
    src.unlink()
    if mp4 and not known_times and _out_of_order(dest):
        # The Mac's reader goes by the times, and would show these pictures in
        # the wrong order. It does not open MKV, and the normal reader has it right.
        return _convert(dest, None, "unordered")
    return dest


def _out_of_order(path: Path) -> bool:
    """Whether pictures are stored in another order than they are shown in,
    judging by the first few seconds."""
    return " type:B " in _ffmpeg_says("-i", str(path), "-frames:v", "100", "-vf", "showinfo",
                                      "-f", "null", "-")


def _has_video(path: Path) -> bool:
    try:
        return probe_video(path)[1] not in (None, "none")
    except RuntimeError:
        return False


def _raw_fps(src: Path, fmt: str) -> float:
    """The frame rate that the pictures themselves mention, if they do."""
    said = _ffmpeg_says("-f", fmt, "-i", str(src), "-map", "0:v:0", "-c", "copy",
                        "-bsf:v", "trace_headers", "-frames:v", "1", "-f", "null", "-")
    tick = re.search(r"num_units_in_tick\s.*= (\d+)", said)
    scale = re.search(r"time_scale\s.*= (\d+)", said)
    if not tick or not scale or int(tick.group(1)) == 0:
        return _RAW_FPS
    fps = int(scale.group(1)) / int(tick.group(1))
    if fmt == "h264":
        fps /= 2   # it counts half pictures
    return fps if 1 <= fps <= 120 else _RAW_FPS


def _ffmpeg_says(*args) -> str:
    return subprocess.run([ffmpeg_exe(), "-hide_banner", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf-8", errors="replace").stderr


# ── XMEye recorders ────────────────────────────────────────────────────────
#
# Their .h264 files are packets, each 00 00 01, a letter for the kind, and:
#   FC  whole picture:  codec, frames a second, width/8, height/8, time (4 bytes), length (4)
#   FD  changes since:  length (4)
#   FA, F9  sound and other information:  2 bytes, length (2)

# What to have FFmpeg read it as, and the codec.
_XM_CODECS = {1: ("m4v", "mpeg4"), 2: ("h264", "h264"), 3: ("hevc", "hevc")}
_XM_HEADERS = {0xFC: 16, 0xFD: 8, 0xFA: 8, 0xF9: 8}
_XM_SEARCH = 1 << 20   # a file can begin in the middle of a packet


def _xm_packet(data, at: int):
    """(kind, start, end) of what is in the packet at this place, or None."""
    header = data[at:at + 16]
    if len(header) < 8 or header[:3] != b"\0\0\1":
        return None
    size = _XM_HEADERS.get(header[3])
    if size is None or len(header) < size:
        return None
    length = int.from_bytes(header[size - 4:size] if size == 16 or header[3] == 0xFD
                            else header[6:8], "little")
    return header[3], at + size, at + size + length


def _xm_next(data, at: int, limit: int):
    """Where the next packet is that another packet, or the end, comes right after."""
    while (at := data.find(b"\0\0\1", at, limit)) >= 0:
        packet = _xm_packet(data, at)
        if packet and (packet[2] == len(data) or _xm_packet(data, packet[2])):
            return at
        at += 1
    return None


def xm_start(path: Path) -> int | None:
    """Where the first whole picture is, or None if this is not such a file."""
    if path.stat().st_size == 0:
        return None
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        at = _xm_next(data, 0, _XM_SEARCH)
        while at is not None:
            kind, _, end = _xm_packet(data, at)
            if kind == 0xFC:
                return at if data[at + 4] in _XM_CODECS else None
            at = end if _xm_packet(data, end) else None
    return None


def _xm_format(path: Path, start: int) -> tuple[str, str, float]:
    with open(path, "rb") as file:
        file.seek(start + 4)
        codec, fps = file.read(2)
    return *_XM_CODECS[codec], float(fps) if 1 <= fps <= 120 else _RAW_FPS


def xm_frames(path: Path, start: int):
    """The pictures in the file, without anything around them."""
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        at = start
        while at is not None:
            packet = _xm_packet(data, at)
            if packet is None:   # damaged: go on at the next good packet
                at = _xm_next(data, at + 1, len(data))
                continue
            kind, begin, at = packet
            if kind in (0xFC, 0xFD):
                yield data[begin:at]
            if at >= len(data):
                return

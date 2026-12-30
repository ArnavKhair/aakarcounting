"""FastAPI server for the Vehicle Counting AI web interface.

Serves the HTML/CSS/JS frontend and exposes REST + WebSocket endpoints for
video upload, the processing queue, and results.

Usage:
    python server.py          # starts on port 8080
    python server.py 9090     # starts on custom port
"""
import asyncio
import base64
import json
import os
import re
import statistics
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import cv2
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect

from core import cctv, final_results, prediction, uploads
from core.estimate import ProcessingSpeed
from core.media import create_preview, is_browser_playable, probe_video
from core.video_queue import DONE, PROCESSING, QueueError, QueueItem, Run, UnknownVideo, VideoQueue

# ── Paths ──────────────────────────────────────────────────────────────────

PROJECT_ROOT = Path(__file__).parent
INTERFACE_DIR = PROJECT_ROOT / "interface"
OUTPUT_DIR = PROJECT_ROOT / "outputs"
FINAL_RESULTS_DIR = PROJECT_ROOT / "Final Results"
CHANGELOG_DIR = PROJECT_ROOT / "changelog"

# Temp directory for uploaded videos
_upload_folder = uploads.UploadFolder()
UPLOAD_DIR = _upload_folder.path

_SEMVER_HEADING = re.compile(
    r"^\s{0,3}#{1,6}\s+.*?\bv?(\d+)\.(\d+)\.(\d+)\b",
    re.MULTILINE,
)


def get_latest_version() -> Optional[str]:
    """Return the highest semver found in changelog headings, e.g. 'v1.2.1'."""
    latest = None
    for path in CHANGELOG_DIR.glob("*.md"):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in _SEMVER_HEADING.finditer(text):
            version = tuple(int(part) for part in match.groups())
            if latest is None or version > latest:
                latest = version
    return "v" + ".".join(map(str, latest)) if latest else None

# ── App state ──────────────────────────────────────────────────────────────

app = FastAPI(title="Vehicle Counting AI")

# In-memory store: video_id -> metadata
video_store: dict[str, dict] = {}


COUNTING_METHOD = "Line crossing (ByteTrack + LineZone)"


_VIDEO_ID = re.compile(r"[0-9a-f]{12}")


def _load_summary(video_id: str) -> Optional[dict]:
    """The saved summary of a finished run, or None.

    The id comes from the request, so anything that is not an id this server
    hands out is refused before it is used in a path.
    """
    if not _VIDEO_ID.fullmatch(video_id):
        return None
    path = OUTPUT_DIR / video_id / final_results.SUMMARY_NAME
    if not path.is_file():
        folder = final_results.find_folder(FINAL_RESULTS_DIR, video_id)
        if folder is None:
            return None
        path = folder / final_results.RAW_DIR / final_results.SUMMARY_NAME
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _final_dir(video_id: str) -> Optional[Path]:
    """The Final Results folder of a finished run, or None."""
    if not _VIDEO_ID.fullmatch(video_id):
        return None
    summary = _load_summary(video_id)
    name = summary.get("results_folder") if summary else None
    if name and (FINAL_RESULTS_DIR / name).is_dir():
        return FINAL_RESULTS_DIR / name
    return final_results.find_folder(FINAL_RESULTS_DIR, video_id)


# ── REST endpoints ─────────────────────────────────────────────────────────

@app.get("/")
async def root():
    return RedirectResponse(url="/file-input/")


@app.get("/api/version")
async def get_version():
    """Return the latest version parsed from the changelog."""
    return {"version": get_latest_version()}


# How much of an upload is collected before it is written to the disk.
_UPLOAD_BLOCK = 4 * 1024 * 1024


@app.post("/upload")
async def upload_video(request: Request, filename: str = "video.mp4"):
    """Accept a video file, save it to the temp dir and add it to the queue as
    a draft. Returns its metadata.

    The file is the whole body of the request. As a form it would be written
    to the disk twice: once to take the form apart, and once to keep it.
    """
    ext = Path(filename).suffix.lower()
    if ext not in cctv.EXTENSIONS:
        raise HTTPException(400, f"{ext or 'Such'} files are not supported. {cctv.EXPORT_HINT}")

    video_id = uuid.uuid4().hex[:12]
    dest = UPLOAD_DIR / f"{video_id}{ext}"

    try:
        await _save_body(request, dest)
    except BaseException as exc:
        dest.unlink(missing_ok=True)
        if isinstance(exc, ClientDisconnect):
            raise HTTPException(400, "The upload was cancelled")
        raise
    return await run_in_threadpool(_add_video, video_id, filename, dest)


async def _save_body(request: Request, dest: Path):
    # Written on another thread, so that a slow disk does not hold up the live
    # view of the video being processed at the same time.
    with open(dest, "wb") as f:
        block = bytearray()
        async for chunk in request.stream():
            block += chunk
            if len(block) >= _UPLOAD_BLOCK:
                await run_in_threadpool(f.write, block)
                block = bytearray()
        await run_in_threadpool(f.write, block)


def _add_video(video_id: str, filename: str, dest: Path) -> dict:
    """Read an uploaded video and add it to the queue. Returns its metadata."""
    # Recordings from CCTV recorders become ordinary videos here, so nothing
    # after this has to deal with them.
    try:
        dest = cctv.make_ordinary(dest)
    except cctv.UnreadableVideo as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, str(exc))
    ext = dest.suffix

    # Extract metadata with OpenCV
    cap = cv2.VideoCapture(str(dest))
    if not cap.isOpened():
        os.remove(dest)
        raise HTTPException(400, "Could not open video file")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()

    try:
        fmt, video_codec, audio_codec = probe_video(dest)
    except Exception as exc:
        os.remove(dest)
        raise HTTPException(400, f"Could not read video metadata: {exc}")

    if not video_codec:
        os.remove(dest)
        raise HTTPException(400, "No video stream found")

    original_playable = ext == ".mp4" and is_browser_playable(fmt, video_codec, audio_codec)
    preview_path = dest
    if not original_playable:
        preview_path = dest.with_name(f"{dest.stem}_preview.mp4")

    first_frame_path = dest.with_name(f"{dest.stem}_first.jpg")
    if not _save_first_frame(dest, first_frame_path):
        os.remove(dest)
        raise HTTPException(400, "Could not read a frame from the video")

    duration = frame_count / fps if fps > 0 else 0

    meta = {
        "video_id": video_id,
        "filename": filename,
        "path": str(dest),
        "first_frame_path": str(first_frame_path),
        "preview_path": str(preview_path),
        "preview_ready": original_playable,
        "preview_failed": False,
        "original_playable": original_playable,
        "width": width,
        "height": height,
        "fps": round(fps, 2),
        "frames": frame_count,
        "duration": round(duration, 2),
    }
    video_store[video_id] = meta

    # Making a playable preview of an hour of CCTV takes a while, and the
    # upload does not have to wait for it: the line drawing screen asks for
    # the preview when it is ready. A file the browser can already play is
    # served as it is, with no transcode at all.
    if not original_playable:
        threading.Thread(
            target=_make_preview,
            args=(video_id, dest, preview_path, video_codec),
            daemon=True,
        ).start()

    video_queue.add(video_id, meta)
    # Making a preview slows everything down, so the speed is measured again after it.
    if original_playable or not processing_speed.known:
        threading.Thread(target=_test_speed, args=(video_id,), daemon=True).start()
    return meta


# The drawing screen is as wide as this in video pixels at most. Enough to
# place a line precisely, without sending 4K stills to a grid of thumbnails.
FIRST_FRAME_MAX_WIDTH = 1920


def _save_first_frame(src: Path, dest: Path) -> bool:
    """Save the first frame as a JPEG, read with the decoder processing uses.

    The drawing screen shows this at once instead of waiting for a playable
    preview, and the queue screens use it as the thumbnail.
    """
    cap = cv2.VideoCapture(str(src))
    try:
        ok, frame = cap.read()
    finally:
        cap.release()
    if not ok or frame is None:
        return False
    h, w = frame.shape[:2]
    if w > FIRST_FRAME_MAX_WIDTH:
        size = (FIRST_FRAME_MAX_WIDTH, round(h * FIRST_FRAME_MAX_WIDTH / w))
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if ok:
        dest.write_bytes(buf.tobytes())
    return bool(ok)


# One preview at a time. A batch of videos would otherwise start as many
# transcodes at once, all competing with the counting.
_preview_slot = threading.Semaphore(1)


def _make_preview(video_id: str, src: Path, dest: Path, video_codec: str):
    """Transcode a browser-playable preview in the background."""
    with _preview_slot:
        meta = video_store.get(video_id)
        if meta is None:
            return  # removed while it was waiting its turn
        try:
            create_preview(src, dest, video_codec)
        except Exception as exc:
            meta["preview_failed"] = True
            print(f"[Preview] Could not prepare a preview for {video_id}: {exc}")
            _test_speed(video_id)
            return
        if video_id not in video_store:
            dest.unlink(missing_ok=True)
            return
        meta["preview_ready"] = True
    print(f"[Preview] Ready for {video_id}")
    _test_speed(video_id)


def _delete_upload(video_id: str):
    """Forget an uploaded video and free the disk space it took. Results are
    kept elsewhere and are not touched."""
    video_store.pop(video_id, None)
    for path in UPLOAD_DIR.glob(f"{video_id}*"):
        try:
            path.unlink()
        except OSError as exc:
            # Windows will not delete a file that is still open. The whole
            # folder goes when the app closes.
            print(f"[Queue] Could not delete {path.name}: {exc}")


@app.get("/api/video/{video_id}/frame")
def get_first_frame(video_id: str):
    """The first frame of the video, without any lines on it."""
    meta = video_store.get(video_id)
    if not meta:
        raise HTTPException(404, "Video not found")
    return FileResponse(meta["first_frame_path"], media_type="image/jpeg")


@app.get("/api/video/{video_id}/status")
async def get_video_status(video_id: str):
    """Report whether the browser-playable preview is ready to serve."""
    meta = video_store.get(video_id)
    if not meta:
        raise HTTPException(404, "Video not found")
    return {
        "preview_ready": bool(meta.get("preview_ready")),
        "preview_failed": bool(meta.get("preview_failed")),
        "original_playable": bool(meta.get("original_playable")),
    }


@app.get("/api/video/{video_id}")
async def get_video(video_id: str):
    """Serve uploaded video file for playback."""
    meta = video_store.get(video_id)
    if not meta:
        raise HTTPException(404, "Video not found")

    if meta.get("preview_ready"):
        video_path = Path(meta.get("preview_path") or meta["path"])
    elif meta.get("original_playable"):
        video_path = Path(meta["path"])
    else:
        # The preview is still being made. The client polls for it.
        raise HTTPException(503, "Preview is still being prepared")

    media_type = "video/webm" if video_path.suffix.lower() == ".webm" else "video/mp4"
    return FileResponse(str(video_path), media_type=media_type)


def _render_processing_view(meta: dict, annotations: list, time_s: float):
    """Draw one frame the way the processing screen will: same decoder, same
    line conversion, same overlay code. Returns (image, info)."""
    from core import overlay

    t = max(0.0, float(time_s or 0.0))
    cap = cv2.VideoCapture(meta["path"])
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frame_num = min(int(round(t * fps)), max(total - 1, 0))
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_num)
        ok, frame = cap.read()
        if not ok or frame is None:
            # Seeking can fail near the end of some files; fall back to frame 0.
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            frame_num = 0
            ok, frame = cap.read()
    finally:
        cap.release()
    if not ok or frame is None:
        raise HTTPException(500, "Could not read a frame from the video")

    h, w = frame.shape[:2]
    lines, labels = _convert_annotations(annotations, w, h)
    annotated = overlay.draw(
        frame, [], None, "Preview", frame_num, total,
        counted=0,
        counting_lines=[(sx, sy, ex, ey) for (sx, sy), (ex, ey) in lines] or None,
        road_labels=labels,
        road_counts={label: 0 for label in labels},
    )
    info = {"frame_num": frame_num, "frame_size": [w, h], "lines_px": lines,
            "labels": labels}
    return annotated, info


DEBUG_DIR = PROJECT_ROOT / "debug"

# The pictures are only of use soon after a problem. report.json is small and
# stays, because tools/ reads the counting lines from it.
DEBUG_PICTURES_KEPT = 10
DEBUG_PICTURES = ("drawing.jpg", "drawing.png", "processing_view.jpg")
DEBUG_PICTURE_MAX_WIDTH = 1600


def _remove_old_debug_pictures():
    folders = sorted((p for p in DEBUG_DIR.iterdir() if p.is_dir()), reverse=True)
    for folder in folders[DEBUG_PICTURES_KEPT:]:
        for name in DEBUG_PICTURES:
            try:
                (folder / name).unlink(missing_ok=True)
            except OSError as exc:
                print(f"[Debug] Could not delete {folder.name}/{name}: {exc}")


@app.post("/api/debug/snapshot/{video_id}")
def debug_snapshot(video_id: str, payload: dict = Body(...)):
    """Save what the drawing screen showed next to what processing will use.

    Written when the user opens the preview, so a mismatch on someone's
    machine can be inspected from the files instead of described:
      drawing.jpg          -- the drawing canvas as the browser had it, scaled down
      processing_view.jpg  -- the server's render of the same moment, scaled down
      report.json          -- browser geometry, clicks, annotations, video info
    """
    import datetime
    meta = video_store.get(video_id)
    if meta is None:
        raise HTTPException(404, "Video not found")

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = DEBUG_DIR / f"{stamp}_{video_id}"
    os.makedirs(out, exist_ok=True)

    canvas_url = payload.pop("canvas_jpeg", None) or ""
    if canvas_url.startswith("data:image/jpeg;base64,"):
        with open(out / "drawing.jpg", "wb") as f:
            f.write(base64.b64decode(canvas_url.split(",", 1)[1]))

    annotations = payload.get("annotations") or []
    try:
        annotated, info = _render_processing_view(meta, annotations, payload.get("time") or 0.0)
        h, w = annotated.shape[:2]
        if w > DEBUG_PICTURE_MAX_WIDTH:
            size = (DEBUG_PICTURE_MAX_WIDTH, round(h * DEBUG_PICTURE_MAX_WIDTH / w))
            annotated = cv2.resize(annotated, size, interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(out / "processing_view.jpg"), annotated,
                    [cv2.IMWRITE_JPEG_QUALITY, 85])
    except Exception as exc:
        info = {"error": str(exc)}

    preview_size = None
    try:
        pcap = cv2.VideoCapture(meta.get("preview_path") or meta["path"])
        preview_size = [int(pcap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(pcap.get(cv2.CAP_PROP_FRAME_HEIGHT))]
        pcap.release()
    except Exception:
        pass

    report = {
        "client": payload.get("client"),
        "clicks": payload.get("clicks"),
        "annotations": annotations,
        "video_meta": {k: meta.get(k) for k in ("filename", "width", "height", "fps",
                                                "original_playable", "preview_path", "path")},
        "preview_file_size": preview_size,
        "server_render": info,
    }
    with open(out / "report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    _remove_old_debug_pictures()
    print(f"[Debug] Snapshot saved to {out}")
    return {"saved": str(out)}


@app.post("/api/line-preview/{video_id}")
def line_preview(video_id: str, payload: dict = Body(...)):
    """Render one frame exactly as the processing screen will show it.

    The frame is read from the original video with OpenCV -- the same decoder
    the model reads -- and the counting lines go through the same conversion
    (_convert_annotations) and the same drawing code (core.overlay.draw) as a
    real run. What this returns is therefore what processing will count
    against, not a browser-side approximation of it.

    payload: {"annotations": [...], "time": seconds into the video}
    """
    meta = video_store.get(video_id)
    if meta is None:
        raise HTTPException(404, "Video not found")
    annotated, _info = _render_processing_view(
        meta, payload.get("annotations") or [], payload.get("time") or 0.0
    )
    ok, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise HTTPException(500, "Could not encode the preview frame")
    return Response(content=buf.tobytes(), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/results/{video_id}")
async def get_results(video_id: str):
    """Return the saved summary of a completed run."""
    summary = _load_summary(video_id)
    if summary is None:
        raise HTTPException(404, "Results not found")
    return JSONResponse(summary)


# ── Queue endpoints ────────────────────────────────────────────────────────

def _queue_call(action, *args):
    """Run a queue action and return the queue as it is afterwards."""
    try:
        action(*args)
    except UnknownVideo as exc:
        raise HTTPException(404, str(exc))
    except QueueError as exc:
        raise HTTPException(409, str(exc))
    return video_queue.snapshot()


@app.get("/api/queue")
def get_queue():
    return video_queue.snapshot()


@app.put("/api/queue/{video_id}/annotations")
def save_annotations(video_id: str, annotations: list[dict] = Body(...)):
    """Save the roads and counting lines drawn on one video."""
    return _queue_call(video_queue.set_annotations, video_id, annotations)


@app.put("/api/queue/accuracy")
def set_accuracy(high_accuracy: bool = Body(..., embed=True)):
    """The switch on the first page, for every video still being set up."""
    return _queue_call(video_queue.set_high_accuracy, high_accuracy)


@app.put("/api/queue/prediction")
def set_prediction(on: bool = Body(..., embed=True, alias="prediction")):
    """The other switch on the first page, for every video still being set up."""
    return _queue_call(video_queue.set_prediction, on)


@app.post("/api/queue/submit")
def submit_queue():
    """Queue every newly set-up video and start processing."""
    return _queue_call(video_queue.submit)


@app.post("/api/queue/order")
def order_queue(video_ids: list[str] = Body(...)):
    return _queue_call(video_queue.reorder, video_ids)


@app.post("/api/queue/start")
def start_queue():
    return _queue_call(video_queue.start)


@app.post("/api/queue/stop")
def stop_queue():
    return _queue_call(video_queue.stop_all)


@app.post("/api/queue/pause")
def pause_queue():
    return _queue_call(video_queue.pause)


@app.post("/api/queue/resume")
def resume_queue():
    return _queue_call(video_queue.unpause)


@app.post("/api/queue/{video_id}/stop")
def stop_video(video_id: str):
    return _queue_call(video_queue.stop_video, video_id)


@app.post("/api/queue/{video_id}/retry")
def retry_video(video_id: str):
    return _queue_call(video_queue.retry, video_id)


@app.post("/api/queue/{video_id}/count-rest")
def count_rest(video_id: str):
    """Turn a prediction into a count, by counting what was left out."""
    return _queue_call(video_queue.count_rest, video_id)


@app.delete("/api/queue/{video_id}")
def remove_video(video_id: str):
    """Take a video off the queue. A finished video keeps its results."""
    snapshot = _queue_call(video_queue.remove, video_id)
    _delete_upload(video_id)
    final_results.remove_leftovers(OUTPUT_DIR / video_id)
    return snapshot


@app.get("/api/download")
def download_queue_results():
    """Download every finished video in the queue as one ZIP."""
    return _send_zip(_finished_videos())


@app.get("/api/download/{video_id}")
def download_results(video_id: str):
    """Download the ZIP offered on one video's results page: the same one as
    for the whole queue. Only a video that is no longer in the queue, such as
    one from before the app was last started, comes on its own."""
    finished = _finished_videos()
    if video_id not in finished:
        finished = {video_id: video_id}
    return _send_zip(finished)


def _finished_videos() -> dict:
    """The videos in the queue that are done: video_id -> file name."""
    return {item["video_id"]: str(item["filename"])
            for item in video_queue.snapshot()["items"] if item["status"] == DONE}


def _send_zip(videos: dict):
    """Build the ZIP in a temporary file and send it. The detections of long
    videos are too large to hold in memory."""
    import datetime
    folders, missing = [], []
    for video_id, name in videos.items():
        folder = _final_dir(video_id)
        if folder is not None and final_results.report_in(folder) is not None:
            folders.append(folder)
        else:
            missing.append(name)
    if not folders:
        raise HTTPException(404, "There is no Excel report to download. "
                                 "Its folder may have been moved or renamed.")
    if len(videos) == 1:
        zip_name = final_results.zip_name(FINAL_RESULTS_DIR, folders[0])
    else:
        zip_name = final_results.name_with_time("Traffic Count Results", datetime.datetime.now())
    handle, zip_path = tempfile.mkstemp(prefix="vcai_results_", suffix=".zip")
    os.close(handle)
    try:
        final_results.write_zip(FINAL_RESULTS_DIR, folders, zip_path, missing)
    except Exception as exc:
        os.unlink(zip_path)
        raise HTTPException(500, f"Could not create the ZIP file: {exc}")
    return FileResponse(zip_path, media_type="application/zip",
                        filename=f"{zip_name}.zip",
                        background=BackgroundTask(os.unlink, zip_path))


# ── Static file serving ────────────────────────────────────────────────────

import mimetypes
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")


class InterfaceFiles(StaticFiles):
    """The files of one folder in interface/, and nothing outside of it."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        # no-cache: the browser must revalidate on every load, so an updated
        # interface file is never silently replaced by a stale cached copy.
        response.headers["Cache-Control"] = "no-cache"
        return response


for _folder in ("shared", "file-input", "queue-setup", "option1", "processing", "results"):
    app.mount(f"/{_folder}", InterfaceFiles(directory=INTERFACE_DIR / _folder, html=True))


# ── Live view ──────────────────────────────────────────────────────────────

class Viewer:
    """One open page. Holds only the newest message of each type.

    Every message describes how things are now, so a page that falls behind
    skips to the latest instead of working through a backlog, and a slow
    browser can never hold up the counting.
    """

    def __init__(self, websocket: WebSocket):
        self._websocket = websocket
        self._pending: dict[str, object] = {}
        self._wake = asyncio.Event()

    def put(self, msg_type: str, data):
        # Taken out first, so messages go out in the order they last changed.
        self._pending.pop(msg_type, None)
        self._pending[msg_type] = data
        self._wake.set()

    async def send_forever(self):
        while True:
            await self._wake.wait()
            self._wake.clear()
            pending, self._pending = self._pending, {}
            for msg_type, data in pending.items():
                await self._websocket.send_text(json.dumps({"type": msg_type, "data": data}))


class Broadcaster:
    """Passes messages from the worker thread to every open page."""

    def __init__(self):
        self._viewers: set[Viewer] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def has_viewers(self) -> bool:
        return bool(self._viewers)

    def add(self, viewer: Viewer):
        self._loop = asyncio.get_running_loop()
        self._viewers.add(viewer)

    def remove(self, viewer: Viewer):
        self._viewers.discard(viewer)

    def send(self, msg_type: str, data):
        """Safe to call from any thread. Never blocks."""
        if not self._viewers:
            return
        try:
            self._loop.call_soon_threadsafe(self._deliver, msg_type, data)
        except RuntimeError:
            pass  # the server is shutting down

    def _deliver(self, msg_type: str, data):
        for viewer in self._viewers:
            viewer.put(msg_type, data)


broadcaster = Broadcaster()

# The newest annotated frame, so a page opened while a video is paused has a
# picture to show: (video_id, frame)
_live_frame: Optional[tuple] = None


def _encode_live_frame(video_id: str, frame) -> dict:
    _, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return {"video_id": video_id, "jpeg": base64.b64encode(buffer).decode("ascii")}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """Show the queue and the video being processed, live.

    A page only watches. Connecting starts nothing and leaving stops nothing:
    the queue is changed through the /api/queue endpoints.
    """
    # Browsers let any website open this, so it has to be refused here.
    origin = websocket.headers.get("origin")
    if origin and urlsplit(origin).netloc != websocket.headers.get("host"):
        await websocket.close(1008)
        return
    await websocket.accept()
    viewer = Viewer(websocket)
    broadcaster.add(viewer)
    viewer.put("queue", video_queue.snapshot())
    if _live_frame is not None:
        viewer.put("frame", _encode_live_frame(*_live_frame))
    sender = asyncio.create_task(viewer.send_forever())
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        broadcaster.remove(viewer)
        sender.cancel()


# ── Processing ─────────────────────────────────────────────────────────────

_models = {}   # high accuracy or not -> its model
_model_lock = threading.Lock()


def _get_model(high_accuracy: bool = False):
    """The detection model, loaded once and kept for the videos that follow.
    Call with _model_lock held."""
    if high_accuracy not in _models:
        if high_accuracy:
            from accurate.models import yolov11s_uvh26
            model = yolov11s_uvh26.create()
        else:
            from models import create
            model = create("yolov11s_uvh26")
        model.load()
        if not high_accuracy:
            processing_speed.use(model.name, model.device)
        _models[high_accuracy] = model
    return _models[high_accuracy]


processing_speed = ProcessingSpeed()
processing_speed.load(OUTPUT_DIR)


# On an M2 Pro, estimates from this many were 4% off on average and 6% at worst, and
# from 7 frames 6% and 13%.
_FRAMES_TO_TIME = 30
_SECONDS_TO_TIME = 2   # enough on a slow computer


def _time_detector(model, frame_path, high_accuracy: bool, worked: float) -> Optional[float]:
    """Measure how fast the computer is at this moment, in a second or two.

    Call with _model_lock held, and never while a video is being processed: the
    two would slow each other down."""
    frame = cv2.imread(str(frame_path)) if frame_path else None
    if frame is None:
        return None
    model.detect(frame)   # the first call also sets the model up
    times = []
    for _ in range(_FRAMES_TO_TIME):
        started = time.perf_counter()
        model.detect(frame)
        times.append(time.perf_counter() - started)
        if sum(times) > _SECONDS_TO_TIME:
            break
    h, w = frame.shape[:2]
    return processing_speed.check(statistics.median(times), w, h, high_accuracy, worked)


def _test_speed(video_id: str):
    """Bring the estimates up to date with what the computer is up to now. The
    first time it also loads the model, which takes a few seconds. A run that is
    started meanwhile waits for it, as both use the model."""
    meta = video_store.get(video_id)
    try:
        with _model_lock:
            if meta is None or video_queue.processing:
                return  # removed, or timed as it goes
            _time_detector(_get_model(), meta["first_frame_path"], False, video_queue.worked)
        video_queue.changed()
    except Exception as exc:
        # Only the estimate is lost. A model that will not load is reported
        # when a video is processed.
        print(f"[Estimate] The speed test failed: {exc}")


def _process_video(item: QueueItem, run: Run) -> Optional[dict]:
    """Count one video from start to finish. Called by the queue's worker.

    Returns the summary, or None if the run was stopped before the end. Any
    exception marks the video as failed.
    """
    global _live_frame
    video_id = item.video_id
    meta = item.meta
    annotations = item.annotations
    video_path = meta["path"]

    output_dir = OUTPUT_DIR / video_id
    os.makedirs(output_dir, exist_ok=True)
    # The switch on the first page: v1.4.4's own code, or today's.
    if item.high_accuracy:
        from accurate.core import processor
    else:
        from core import processor

    # A stopped run carries on from its checkpoint. Anything else starts from
    # the beginning: the detections written after the last checkpoint of a run
    # that failed would otherwise be in the file twice.
    resume_frame = None
    if run.resume:
        checkpoint = processor.load_checkpoint(str(output_dir))
        if checkpoint:
            resume_frame = checkpoint["frame_num"]
    if not resume_frame:
        processor.delete_checkpoint(str(output_dir))
        item.live_state.clear()

    # Convert annotations to processor format (normalized -> pixel coords)
    # Scale against the frames the model will actually see, read from
    # the video itself rather than the size recorded at upload.
    frame_w, frame_h = _decoded_frame_size(
        video_path, meta.get("width", 1920), meta.get("height", 1080)
    )
    counting_lines, road_labels = _convert_annotations(
        annotations, frame_w, frame_h,
    )
    run_line = (f"[Processing] video={video_path} frame={frame_w}x{frame_h}, "
                f"normalized={[a.get('normalized', False) for a in annotations]}, "
                f"annotations={json.dumps(annotations)}, "
                f"lines={counting_lines}, labels={road_labels}, "
                f"resume_frame={resume_frame}, high_accuracy={item.high_accuracy}, "
                f"share_to_count={item.share_to_count:.3f}")
    print(run_line)
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        with open(DEBUG_DIR / "processing.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + run_line + "\n")
    except Exception:
        pass

    def on_status(text):
        run.on_status(text)
        broadcaster.send("status", {"video_id": video_id, "text": text})

    # For a prediction, the run ends itself after the first part, the way the
    # stop button would. That leaves a checkpoint to count the rest from.
    whole_video = 0

    def frames_wanted(total_frames):
        return prediction.frames_to_count(total_frames, meta.get("duration")) \
            if item.share_to_count < 1 else total_frames

    def on_progress(frame_num, total_frames):
        nonlocal whole_video
        whole_video = total_frames
        wanted = frames_wanted(total_frames)
        if 0 < wanted <= frame_num and wanted < total_frames:
            run.stop_event.set()
        if frame_num % 10 != 0 and frame_num != wanted:
            return
        progress = run.on_progress(frame_num, wanted)
        broadcaster.send("progress", {"video_id": video_id, **progress})

    def on_frame(annotated_frame, frame_num, total_frames):
        global _live_frame
        _live_frame = (video_id, annotated_frame)
        if broadcaster.has_viewers:
            broadcaster.send("frame", _encode_live_frame(video_id, annotated_frame))

    def on_checkpoint(frame_num, total_frames):
        broadcaster.send("quicksaved", {"frame": frame_num, "total": frames_wanted(total_frames)})

    try:
        on_status("Loading model...")
        with _model_lock:
            model = _get_model(item.high_accuracy)
            try:
                check = _time_detector(model, meta.get("first_frame_path"), item.high_accuracy,
                                       run.pace.worked_before)
            except Exception as exc:  # only the estimates are worse without it
                print(f"[Estimate] The speed test failed: {exc}")
                check = None
        run.pace.expected_slowdown = processing_speed.slowdown(item.high_accuracy)
        video_queue.changed()
        on_status("Processing...")

        single_result = processor.run_single_model(
            model, video_path, str(output_dir),
            progress_callback=on_progress,
            status_callback=on_status,
            frame_callback=on_frame,
            stop_event=run.stop_event,
            counting_lines=counting_lines if counting_lines else None,
            road_labels=road_labels if road_labels else None,
            checkpoint_callback=on_checkpoint,
            resume_frame=resume_frame,
            pause_event=run.pause_event,
            resume_event=run.resume_event,
            pause_callback=run.on_paused,
            resume_callback=run.on_resumed,
            live_state=item.live_state,
        )
    finally:
        _live_frame = None

    # Ask the result, not the stop button: a stop that arrives as the last
    # frame is counted has a finished run in its hands, not a partial one.
    share = 1.0
    if single_result["partial"]:
        counted = single_result["total_frames"]
        if item.share_to_count < 1 and 0 < frames_wanted(whole_video) <= counted:
            share = counted / whole_video
    if single_result["partial"] and share == 1.0:
        print(f"[Processing] {video_id} stopped by the user")
        return None

    # What the estimates learn from it. The time leaves out pauses and sleep.
    single_result["speed"] = {
        "seconds": round(run.pace.seconds, 2), "frames": run.pace.frames,
        "check": check, "worked_before": round(run.pace.worked_before, 1),
        "slowdown": run.pace.slowdown,
    }
    return _publish_results(item, model.name, single_result, road_labels, output_dir, share)


def _publish_results(item: QueueItem, model_name: str, single_result: dict,
                     road_labels: list, output_dir: Path, share: float = 1.0) -> dict:
    """Save a finished run where the user will find it, and return its summary.

    share is how much of the video was counted. Below 1, the results are a
    prediction for the whole video.
    """
    import datetime
    video_path = item.meta["path"]
    finished_at = datetime.datetime.now()
    cap = cv2.VideoCapture(video_path)
    video_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    video_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    # The upload is stored under its id, so the name the user knows the
    # video by is the one recorded at upload.
    source_filename = item.meta.get("filename") or os.path.basename(video_path)
    # Wrap into the multi-model envelope the results page expects
    result = {
        "video_id": item.video_id,
        "video": video_path,
        "video_name": os.path.splitext(os.path.basename(source_filename))[0],
        "source_filename": source_filename,
        "processed_at": finished_at.isoformat(timespec="seconds"),
        "resolution": f"{int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))}x{int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))}",
        "fps": video_fps,
        "total_frames": video_frames,
        "duration_seconds": round(video_frames / video_fps, 2) if video_fps > 0 else 0,
        "counting_method": COUNTING_METHOD,
        "app_version": get_latest_version(),
        "high_accuracy": item.high_accuracy,
        "models": {model_name: single_result},
    }
    cap.release()

    if share < 1:
        prediction.apply(result, share)
    # Aakar's categories and the message for WhatsApp travel with the
    # results, so the page, the report and the message agree.
    final_results.add_categories(result)
    result["share_text"] = final_results.build_share_text(result)
    processing_speed.add_run(result)

    # Hand the run over: Final Results/<day>/<time>/<video>/
    folder = final_results.publish(
        output_dir, result, road_labels, FINAL_RESULTS_DIR,
        datetime.datetime.fromtimestamp(item.submitted_at),
    )
    if folder is not None:
        print(f"[Processing] Final results saved to {folder}")
    else:
        print(f"[Processing] The Excel report could not be written: {result['report_error']}. "
              f"The CSV files are in {output_dir}")

    print(f"[Processing] Complete. Crossings: {single_result.get('total_crossings', 0)}")
    return result


video_queue = VideoQueue(
    _process_video,
    on_change=lambda snapshot: broadcaster.send("queue", snapshot),
    estimate=processing_speed.estimate,
)


def _decoded_frame_size(video_path: str, fallback_w: int, fallback_h: int) -> tuple:
    """Return (width, height) of the frames the processor will decode.

    Read from an actual frame, not CAP_PROP_FRAME_WIDTH/HEIGHT: with a rotated
    phone video OpenCV rotates the frames it decodes, and the reported
    properties do not always follow.
    """
    cap = cv2.VideoCapture(str(video_path))
    try:
        ok, frame = cap.read()
        if ok and frame is not None:
            h, w = frame.shape[:2]
            return w, h
    finally:
        cap.release()
    return fallback_w, fallback_h


def _convert_annotations(annotations: list, frame_width: int, frame_height: int) -> tuple:
    """Convert frontend annotation format to processor counting_lines format.

    The frontend sends each point as a fraction (0-1) of the video frame box:
    [{line: {start:{x,y}, end:{x,y}}, label: "...", normalized: true, ...}]
    Fractions are resolution-independent, so they are scaled here to the size
    of the frames the processor decodes.

    Older clients sent pixels in the preview's resolution, with an optional
    frame: {width, height}; those are still scaled from that frame size.

    Processor expects: [((sx, sy), (ex, ey)), ...] and a list of labels.
    """
    lines = []
    labels = []
    for road in annotations:
        line = road.get("line")
        if not (line and line.get("start") and line.get("end")):
            continue
        if road.get("normalized"):
            sx_scale, sy_scale = frame_width, frame_height
        else:
            frame = road.get("frame") or {}
            sx_scale = frame_width / (frame.get("width") or frame_width)
            sy_scale = frame_height / (frame.get("height") or frame_height)
        start = line["start"]
        end = line["end"]
        lines.append((
            (start["x"] * sx_scale, start["y"] * sy_scale),
            (end["x"] * sx_scale, end["y"] * sy_scale),
        ))
        labels.append(road.get("label", "Unnamed Road"))
    return lines, labels


# ── Cleanup on exit ────────────────────────────────────────────────────────

import atexit

def _cleanup():
    """Remove what is of no use once the app is closed: the uploaded videos, and
    what stopped, failed and predicted runs keep to be carried on from. The run
    that is still going is left alone, as it may be saving its results."""
    try:
        _upload_folder.remove()
        for item in video_queue.snapshot()["items"]:
            if item["status"] != PROCESSING:
                final_results.remove_leftovers(OUTPUT_DIR / item["video_id"])
    except Exception:
        pass

atexit.register(_cleanup)


def remove_old_uploads():
    """Free the space of videos that earlier runs left behind. In the
    background, because it can be many gigabytes. Called when the app starts
    and not on import, so that a test or a tool never deletes anything."""
    def work():
        freed = uploads.remove_leftovers()
        if freed:
            print(f"[Cleanup] Removed {freed / 1e9:.1f} GB of old uploaded videos")
    threading.Thread(target=work, daemon=True).start()


# ── Entry point ────────────────────────────────────────────────────────────

def start_server(port: int = 8080):
    """Start the FastAPI server (blocking)."""
    remove_old_uploads()
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    start_server(port)

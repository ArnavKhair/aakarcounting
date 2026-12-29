# Vehicle Counting AI

Web-based vehicle detection and counting tool for Indian roads. Users annotate road areas and counting lines on video, then the system tracks and counts vehicles per road with per-vehicle-type breakdowns.

## Quick Start

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python server.py
```

Open **http://localhost:8080** in your browser.

### Windows

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python server.py
```

Or double-click `start.bat`.

## How It Works

### 1. Add Videos
Choose or drop one or more video files. They form a queue. Besides MP4, AVI, MOV, MKV and WebM, recordings straight from a CCTV recorder work:

| Files | Where they come from |
|---|---|
| `.dav` | Dahua, and brands that sell its recorders, such as many from CP Plus |
| `.mp4`, `.mpg`, `.ps` | Hikvision. Its `.mp4` files are often not real MP4 files |
| `.h264`, `.264`, `.h265`, `.265`, `.hevc`, `.avc` | Recorders that work with the XMEye app, and raw video |
| `.ts`, `.mts`, `.m2ts` | Uniview and others |
| `.asf`, `.wmv`, `.flv`, `.3gp`, `.m4v`, `.mpeg`, `.vob`, `.mjpg`, `.mjpeg` | Various recorders and cameras |
| `.ifv`, `.lvf`, `.dat` | Some older recorders |

These are put into an ordinary MP4 or MKV file during the upload (`core/cctv.py`). The pictures stay the same. Longer pauses in a recording are taken out, so times in the results count from the start of the video without them.

Formats that only the manufacturer's own player opens do not work, such as Genetec's `.g64x`, Digital Watchdog's `.psf`, encrypted files and Hikvision recordings from around 2010. Export those as MP4 or AVI in that player.

### 2. Annotate Roads
A grid shows the first frame of every video. Click one to draw on it. Processing can start once every video has a road area and a counting line. The screen shows the estimated processing time, which is worked out in `core/estimate.py` from earlier runs on the same computer, how fast it is at that moment, and how much it slows down once it is hot. Until the first video is finished, it shows a range.

- **Pen Tool (P):** Draw polygons around road areas
- **Line Tool (L):** Draw counting lines across each road
- **Label:** Name each road (e.g., "Main Street Northbound")

### 3. Process
The AI model detects and tracks vehicles across all frames. Live preview shows annotated frames with road labels and running counts.

Videos are processed one at a time. While the queue runs, the waiting videos can be reordered or removed and new ones added. The queue belongs to the server, not the browser tab, so closing the page does not stop it. It is kept in memory: closing the app ends it, and unfinished videos have to be added again.

### 4. Results
View per-road crossing counts broken down by Aakar's vehicle categories. Every finished run is saved to its own folder under `Final Results/` with an Excel report. **Copy for WhatsApp** puts an overview of the run on the clipboard, formatted to paste into a chat.

## Architecture

```
server.py                   FastAPI server (REST + WebSocket)
interface/                  Web frontend (HTML/CSS/JS)
  file-input/               Upload screen: add videos to the queue
  queue-setup/              Grid of all new videos with their roads and lines
  option1/                  Annotation tool (pen + line drawing)
  processing/               Live processing preview and the queue
  results/                  Per-road results display
  shared/                   CSS variables, base styles, WebSocket and queue clients
core/
  base.py                   BaseModel interface
  taxonomy.py               Canonical vehicle classes
  processor.py              Detection → tracking → counting pipeline
  cctv.py                   Turns files from CCTV recorders into ordinary videos
  video.py                  Opens a video, on a Mac with the part made for it
  feed.py                   Reads and detects ahead, so that the steps overlap
  video_queue.py            The processing queue and its worker thread
  prediction.py             Predicts a whole video from its first part
  estimate.py               How long a video will take on this computer
  pace.py                   How fast a video is being processed right now, and the effect of heat
  overlay.py                Annotated frame rendering
models/
  __init__.py               MODEL_REGISTRY
  _device.py                Picks the graphics chip when there is one
  _boxes.py                 One box per vehicle
  _helper.py                A second detector that shares the frames, on Apple's chip
  _openvino.py              Faster detection without an NVIDIA card or Apple's chip
  _ultralytics.py           Shared YOLO loading + inference
  yolov11s_uvh26.py         YOLOv11-S (14 Indian vehicle types)
  _rtdetr.py                RT-DETR loading + inference
  rtdetrv2s_uvh26.py        RT-DETRv2-S, being evaluated; the app does not use it yet
tools/
  compare_models.py         Compares models and counting rules with a manual count
  line_strips.py            Pictures for counting a video by eye, without a detector
  motion_heatmap.py         Shows where traffic moves, for placing lines
  setup_graphics.py         Installs the PyTorch for NVIDIA cards (used by setup.bat)
  speed_test.py             How fast this computer processes a video
```

## Model

| Model | File | Native classes | Source |
|-------|------|----------------|--------|
| YOLOv11-S (UVH-26) | `models/yolov11s_uvh26.py` | 14 Indian vehicle types | AIM@IISc (HuggingFace) |

Model weights are not in the repo. Each model downloads its own from HuggingFace on first use into `models/weights/`.

The model runs on an NVIDIA card or Apple's graphics chip when there is one. Otherwise it runs with OpenVINO, on the graphics built into an Intel processor or on the processor itself, whichever is faster.

On Apple's chip, a second detector takes turns with the first when at least 2.5 GB of memory is free. This is about a third faster, gives the same counts, and needs about 1.5 GB more memory. It stops by itself when memory runs low. To switch it off, set `SECOND_DETECTOR = False` in `core/config.py`. Processing two videos at once was tried too and is no faster, so videos still run one after another.

To see how fast a computer is, close other programs and run:

```sh
python tools/speed_test.py path/to/video.mp4
```

It takes about a minute. It says how long 15 minutes of that video would take, and which step is the slowest: reading the video, finding vehicles, or counting.

## Canonical Taxonomy

Models disagree on vocabulary. Every model maps its native labels onto one shared set (`core/taxonomy.py`):

```
two_wheeler  three_wheeler  car  lcv  bus  truck  multi_axle  tractor  bicycle  other
```

## Counting Method

**ByteTrack** (via supervision) assigns IDs across frames, **DetectionsSmoother** stabilises boxes, and **LineZone** counts crossings of user-drawn lines.

Counting measures **vehicles that cross the line**, not vehicles present in the frame. A crossing only counts if its track was seen at least `MIN_TRACK_FRAMES_TO_COUNT` (3) frames, which filters out flicker and false positives.

Two more things are left out:

- **Things that do not move.** The detector takes some huts and stalls for trucks. Something that is still standing on the line `STILL_SECONDS` after it seemed to cross, and never went anywhere, is not counted. A vehicle that drives over the line and then parks counts once.
- **The same vehicle a second time.** A large car close to the camera can get several boxes. If two boxes stay on top of each other, they count once.

The live preview only draws a box around something once it has moved, so huts and vehicles that stay parked have no box. Every crossing that was left out is listed with its reason in `summary.json`, under `rejected_crossings`.

### Higher accuracy

The switch on the first page decides how the videos being set up are counted. Videos already in the queue keep what they were started with. The results page and the Excel report say which one was used.

| Switch | What it does | Code |
|---|---|---|
| Off, higher speed | Counts videos on about 15 frames a second | `core/`, `models/` |
| On, higher accuracy | Counts every frame, exactly as v1.4.4 did | `accurate/`, a copy of v1.4.4 |

`accurate/` must not be edited: it is what new ideas are compared with. `tests/test_accurate.py` fails if it changes.

### Prediction

With the **Prediction** switch on the first page, only the first third of a video is counted (at least 3 minutes), and the counts are scaled up to the whole video. It takes about a third of the time and works with **Higher accuracy** on or off. The results are estimates and are marked as such everywhere, down to the file name `Traffic Count Prediction.xlsx`. **Count the Rest of the Video** on the results page turns a prediction into a full count without starting over, as long as the video is still in the queue.

How far off it was in tests is described in `core/prediction.py`.

### Per-Road Counting

Each road is annotated with:
- A **polygon** defining the road area
- A **counting line** across the road
- A **label** (road name)

Crossings are tracked per line zone. Results show total crossings per road with vehicle type breakdown.

## Tuning

These settings, in `core/config.py`, apply when **Higher accuracy** is off:

| Setting | Default | Description |
|---------|---------|-------------|
| `INFERENCE_SIZE` | 1280 | Larger videos are scaled down to this before detection. Bigger is not better: see the comment in the file |
| `COUNTING_FPS` | 15 | With **Higher accuracy** off, videos with more frames a second are counted on about this many, so 30 becomes 15. Videos below 30 use every frame. `None` always uses every frame: slower, and a little more is counted |
| `DEFAULT_CONFIDENCE` | 0.25 | Detection confidence threshold |
| `MAX_BOX_OVERLAP` | 0.7 | Boxes that overlap more than this are taken for one vehicle |
| `MAX_HEAVY_OVERLAP` | 0.3 | The same for two boxes that are both a truck, bus or LCV |
| `MIN_TRACK_FRAMES_TO_COUNT` | 3 | Minimum track frames to count a crossing |
| `MIN_MEAN_CONFIDENCE_TO_COUNT` | 0.45 | Minimum average confidence of a vehicle to count its crossing |
| `MIN_MOVE` | 0.3 | How far something must go, in multiples of its own size, to count as having moved |
| `STILL_SECONDS` | 5 | Something that is still in the same place this many seconds after crossing a line is not counted |
| `SAME_VEHICLE_OVERLAP`, `SAME_VEHICLE_SECONDS`, `SAME_VEHICLE_SHARE` | 0.3, 1, 0.5 | How much, for how long and for what share of the time two boxes must overlap to count as one vehicle |
| `LINE_POSITION` | 0.35 | Fallback line position (fraction of frame height) |

## Output Files

Each finished video gets one folder, under the day and time at which processing was started. Videos that were started together are in the same time folder:

```
Final Results/
  25-12-2026/
    14.30/
      MG Road cam2/
        Traffic Count Report.xlsx
        detections.csv
      Gate A/
        ...
```

| File | Contents |
|------|----------|
| `Traffic Count Report.xlsx` | **By Road** (every vehicle category against every road, with totals), **Crossings** (one row per counted vehicle) |
| `Traffic Count Prediction.xlsx` | Instead of the report, in a folder named `<video> - Prediction`: the predicted numbers, what was counted so far, and the vehicles counted in that part. Without `detections.csv` |
| `detections.csv` | Every per-frame detection with tracker_id |

**Download results** on the processing screen and the results pages gives one ZIP with the same folders for every finished video in the queue. A finished video whose report is missing is named in `Not included.txt`. Videos removed from the queue are not in the ZIP, but stay in `Final Results/`.

While a run is in progress its files and checkpoint live in `outputs/<video id>/`; the results move to `Final Results/` when the run completes. `outputs/<video id>/summary.json` stays behind, because the results page reads it.

Up to v1.4.4 the folders were named like `MG Road cam2 - 2026-12-25 14.30`. They keep working. To move them into the new folders, close the app and run `python tools/move_old_results.py`, which lists what it would move, and then the same with `--move`.

### Vehicle categories

Results use Aakar's 16 categories. The mapping from the model's own labels lives in `core/aakar_categories.py`, and each category is shown with the model's classification in brackets, e.g. `Cars/Vans/Jeeps (Hatchback, Sedan, SUV, Van)`.

Six categories describe a distinction the model cannot make yet. They are listed with a dash, and their vehicles are counted in a neighbouring category:

| Category | Counted in |
|----------|------------|
| Taxi | Cars/Vans/Jeeps |
| Govt. Bus | Private Bus |
| Goods Auto | Auto Rickshaw |
| Mini LCV | LCV |
| 3 Axle Truck, MAV | 2 Axle Truck |

## Tests

```
venv\Scripts\python -m unittest discover tests
```

## Requirements

- Python 3.11+
- macOS, Linux, or Windows
- ~2GB disk for model weights (downloaded on first run)

## Versioning & Changelog

The version shown in the app is the highest `vX.Y.Z` heading in `changelog/*.md`. Every push needs a new version entry. The `.githooks/pre-push` hook enforces this, and the setup scripts turn it on. See `CLAUDE.md` for the full workflow, which humans and agents both follow. Each new version is also published automatically to the repo's [Releases](https://github.com/ArnavKhair/aakarcounting/releases) page, with that version's changelog section as the release notes.

## License

See repository for license details.

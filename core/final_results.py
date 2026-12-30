"""What a finished run hands to the user.

A run works in outputs/<video_id>/ so that checkpoints and resume keep a
stable address. When it completes, publish() turns that working folder into

    Final Results/
      <day>/
        <time>/
          <video name>/
            Traffic Count Report.xlsx
            detections.csv

A prediction (core/prediction.py) gets a folder and a report of its own name,
"<video name> - Prediction" and "Traffic Count Prediction.xlsx", so that nobody
takes it for a count.

The day and time are those at which the user started it, so that videos
started together are found together. write_zip() packs them for download in the same
layout. The run summary stays behind in outputs/<video_id>/summary.json, where
the results page reads it.
build_share_text() writes the overview that the results page copies to
the clipboard for WhatsApp.

Everything here works from the run summary (the dict the server sends to the
results page), so the report, the message and the page show the same numbers.
"""
import csv
import datetime
import json
import os
import re
import shutil
import zipfile
from pathlib import Path

from core import aakar_categories, prediction

REPORT_NAME = "Traffic Count Report.xlsx"
PREDICTION_NAME = "Traffic Count Prediction.xlsx"
RAW_DIR = "raw data"  # only in folders written by v1.3.0
DETECTIONS_NAME = "detections.csv"
NOT_INCLUDED_NAME = "Not included.txt"
SUMMARY_NAME = "summary.json"

DASH = "-"
_MAX_NAME = 80
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# ── Names and small formats ────────────────────────────────────────────────

def safe_name(video_name) -> str:
    """The name of a video, safe to use as a Windows folder."""
    name = _FORBIDDEN.sub("", str(video_name or "")).strip(" .")[:_MAX_NAME].strip(" .")
    return name or "Video"


def name_with_time(name, moment: datetime.datetime) -> str:
    """"<name> - 25-12-2026 14.30", safe to use as a Windows file."""
    return f"{safe_name(name)} - {moment:%d-%m-%Y %H.%M}"


def time_dir(final_root, moment: datetime.datetime) -> Path:
    """Final Results/25-12-2026/14.30. Names cannot have a / or, on Windows, a : in them."""
    return Path(final_root) / f"{moment:%d-%m-%Y}" / f"{moment:%H.%M}"


def unique_dir(parent, name: str) -> Path:
    """A path under parent that does not exist yet: name, then "name (2)"..."""
    parent = Path(parent)
    candidate = parent / name
    number = 2
    while candidate.exists():
        candidate = parent / f"{name} ({number})"
        number += 1
    return candidate


def format_video_length(seconds) -> str:
    seconds = float(seconds or 0)
    if seconds < 60:
        return f"{int(round(seconds))} sec"
    minutes = int(round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def format_time_in_video(seconds) -> str:
    total = int(float(seconds or 0))
    return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _processed_at(summary: dict):
    try:
        return datetime.datetime.fromisoformat(summary.get("processed_at") or "")
    except ValueError:
        return None


def _date(moment) -> str:
    return f"{moment.day} {moment:%b %Y}" if moment else ""


def _model_data(summary: dict) -> dict:
    """The app runs one model per video; its results are the run's results."""
    models = summary.get("models") or {}
    return next(iter(models.values()), {})


# ── Aakar categories on the summary ────────────────────────────────────────

def add_categories(summary: dict) -> dict:
    """Add Aakar's categories beside the model's own counts.

    The model's breakdown (by_type, vehicle_counts) is left as it is; the
    categories are a second view of the same vehicles.
    """
    for data in (summary.get("models") or {}).values():
        data["category_counts"] = aakar_categories.count_by_category(
            data.get("vehicle_counts"))
        for road in (data.get("road_counts") or {}).values():
            road["by_category"] = aakar_categories.count_by_category(road.get("by_type"))
    counted = (summary.get("prediction") or {}).get("counted") or {}
    for road in (counted.get("road_counts") or {}).values():
        road["by_category"] = aakar_categories.count_by_category(road.get("by_type"))
    summary["category_headings"] = {
        c: aakar_categories.heading(c) for c in aakar_categories.CATEGORIES
    }
    summary["category_legend"] = aakar_categories.legend()
    return summary


def _road_categories(road: dict) -> dict:
    return road.get("by_category") or aakar_categories.count_by_category(road.get("by_type"))


# ── The copied message ─────────────────────────────────────────────────────

def _plain(text) -> str:
    """A name as it can sit inside WhatsApp bold: its own formatting
    characters would end the bold early or start italics."""
    text = re.sub(r"[*~`]", "", str(text or ""))
    return " ".join(text.replace("_", " ").split())


def _category_lines(counts: dict, predicted: bool = False) -> list:
    listed = [(c, n) for c, n in counts.items() if n]
    listed.sort(key=lambda item: -item[1])  # stable: ties stay in Aakar's order
    if not predicted:
        return [f"- {category}: {count}" for category, count in listed]
    return [f"- {category}: {'about ' if count >= prediction.A_FEW else ''}{prediction.show(count)}"
            for category, count in listed]


def prediction_text(summary: dict) -> str:
    """What a prediction is based on, for everything that shows one."""
    counted = format_video_length(summary["prediction"]["counted_seconds"])
    whole = format_video_length(summary.get("duration_seconds"))
    return (f"Prediction, not a full count. Only the first {counted} of this {whole} video "
            "was counted, and the numbers for the whole video are estimated from that.")


def build_share_text(summary: dict) -> str:
    """The overview for WhatsApp: *bold*, _italic_ and "- " lists."""
    data = _model_data(summary)
    total = data.get("total_crossings") or 0
    roads = data.get("road_counts") or {}

    subtitle = " - ".join(part for part in (
        _date(_processed_at(summary)),
        f"{format_video_length(summary.get('duration_seconds'))} video",
    ) if part)

    predicted = "prediction" in summary
    name = _plain(summary.get("video_name")) or "Video"
    vehicles = "vehicle" if total == 1 else "vehicles"
    blocks = [
        f"*Traffic Count Prediction - {name}*\n_{subtitle}_",
        f"_{prediction_text(summary)}_",
        f"*Predicted total: about {total} {vehicles}*",
    ] if predicted else [
        f"*Traffic Count - {name}*\n_{subtitle}_",
        f"*Total: {total} {vehicles}*",
    ]
    for label, road in roads.items():
        lines = [f"*{_plain(label)} - {'about ' if predicted else ''}{road.get('total') or 0}*"]
        lines += _category_lines(_road_categories(road), predicted)
        blocks.append("\n".join(lines))
    if not roads:
        lines = _category_lines(
            aakar_categories.count_by_category(data.get("vehicle_counts")), predicted)
        if lines:
            blocks.append("\n".join(lines))

    overall = data.get("category_counts") or aakar_categories.count_by_category(
        data.get("vehicle_counts"))
    notes = aakar_categories.notes_for(overall) if total else []
    if notes:
        blocks.append(f"_{'; '.join(notes)}._")
    return "\n\n".join(blocks)


def accuracy_name(summary: dict) -> str:
    """How the switch on the first page was set."""
    return "Higher accuracy" if summary["high_accuracy"] else "Higher speed"


# ── The Excel report ───────────────────────────────────────────────────────

def write_report(path, summary: dict, crossings_rows: list, road_labels: list):
    """Write the workbook: By Road, Crossings. For a prediction: Predicted by
    road, Counted so far, and the crossings in the part that was counted."""
    # Imported here so a machine that has not installed openpyxl yet can
    # still finish a run and keep its raw results.
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    bold = Font(bold=True)
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", start_color="1F4E78")
    total_fill = PatternFill("solid", start_color="DDEBF7")
    muted = Font(italic=True, color="595959")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    right = Alignment(horizontal="right")

    def header(sheet, row, values):
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=row, column=column, value=value)
            cell.font, cell.fill, cell.border = head_font, head_fill, border
            if column > 1:
                cell.alignment = right

    def body(sheet, row, values, total=False):
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=row, column=column, value=value)
            cell.border = border
            if column > 1:
                cell.alignment = right
            if total:
                cell.font, cell.fill = bold, total_fill

    def widths(sheet, sizes):
        for column, size in enumerate(sizes, start=1):
            sheet.column_dimensions[get_column_letter(column)].width = size

    data = _model_data(summary)
    roads = data.get("road_counts") or {}

    book = Workbook()

    def by_road(sheet, roads, row=1, show=lambda count: count):
        """Every category against every road. Returns the row below the table."""
        labels = list(roads)
        header(sheet, row, ["Vehicle category"] + labels + ["Total"])
        sheet.freeze_panes = f"B{row + 1}"
        per_road = [_road_categories(roads[label]) for label in labels]
        for category in aakar_categories.CATEGORIES:
            row += 1
            counts = [road[category] for road in per_road]
            if category in aakar_categories.COUNTED_IN:
                values = [DASH] * (len(labels) + 1)
            else:
                values = [show(count) for count in counts + [sum(counts)]]
            body(sheet, row, [aakar_categories.heading(category)] + values)
        row += 1
        road_totals = [roads[label].get("total") or 0 for label in labels]
        body(sheet, row, ["Total"] + road_totals + [sum(road_totals)], total=True)
        widths(sheet, [46] + [max(12, len(str(label)) + 2) for label in labels] + [12])
        return row + 2

    # By Road
    sheet = book.active
    predicted = summary.get("prediction")
    if predicted:
        sheet.title = "Predicted by road"
        sheet["A1"], sheet["A1"].font = "PREDICTION, NOT A FULL COUNT", Font(bold=True, color="C00000", size=14)
        sheet["A2"], sheet["A2"].font = prediction_text(summary), bold
        sheet["A3"], sheet["A3"].font = predicted["accuracy_note"], muted
        row = by_road(sheet, roads, row=5, show=prediction.show)
        sheet.cell(row=row, column=1,
                   value=f"a few = fewer than {prediction.A_FEW}, too few to predict a number. "
                         "They are included in the totals. none seen = none so far; "
                         "there may be some later in the video.").font = muted
        row += 1
    else:
        sheet.title = "By Road"
        row = by_road(sheet, roads)
    sheet.cell(row=row, column=1,
               value=f"{DASH} = not yet separated by the software. "
                     "These vehicles are counted in another row:").font = muted
    for line in aakar_categories.legend():
        row += 1
        sheet.cell(row=row, column=1, value=line).font = muted
    if "high_accuracy" in summary:
        sheet.cell(row=row + 2, column=1,
                   value=f"Counted with: {accuracy_name(summary)}").font = muted

    if predicted:
        sheet = book.create_sheet("Counted so far")
        by_road(sheet, predicted["counted"]["road_counts"])

    # Crossings
    sheet = book.create_sheet("Crossings counted so far" if predicted else "Crossings")
    columns = ["#", "Time in video", "Road", "Vehicle category",
               "Model classification", "Confidence"]
    header(sheet, 1, columns)
    for number, event in enumerate(crossings_rows, start=1):
        index = int(float(event.get("line_zone_index") or 0))
        road = road_labels[index] if road_labels and 0 <= index < len(road_labels) \
            else f"Road {index + 1}"
        model_type = event.get("vehicle_type") or ""
        try:
            confidence = round(float(event.get("mean_confidence")), 4)
        except (TypeError, ValueError):
            confidence = None
        sheet.append([
            number,
            format_time_in_video(event.get("timestamp")),
            road,
            aakar_categories.to_category(model_type),
            model_type,
            confidence,
        ])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max(sheet.max_row, 1)}"
    widths(sheet, [8, 15, 24, 22, 22, 12])

    book.save(str(path))


# ── Publishing a finished run ──────────────────────────────────────────────

def report_in(folder):
    """The report in a Final Results folder, a count or a prediction, or None."""
    return next((Path(folder) / name for name in (REPORT_NAME, PREDICTION_NAME)
                 if (Path(folder) / name).is_file()), None)


def _first(folder: Path, pattern: str):
    return next(iter(sorted(folder.glob(pattern))), None)


def _read_csv(path) -> list:
    if path is None or not Path(path).exists():
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def publish(work_dir, summary: dict, road_labels: list, final_root,
            started_at: datetime.datetime = None):
    """Turn a finished run's working folder into its Final Results folder.

    started_at is when the user started it. Returns the folder, or None if the report could not be written. In that
    case the reason is left in summary["report_error"] and the run's CSV files
    stay in the working folder, so nothing that was counted is lost.

    The summary is written to the working folder either way.
    """
    work_dir = Path(work_dir)
    parent = time_dir(final_root, started_at or datetime.datetime.now())
    predicted = "prediction" in summary
    name = safe_name(summary.get("video_name"))
    folder = unique_dir(parent, f"{name} - Prediction" if predicted else name)
    crossings = _first(work_dir, "crossings_*.csv")
    detections = _first(work_dir, "vehicle_counts_*.csv")

    # These point at files that are about to be moved or deleted.
    for data in (summary.get("models") or {}).values():
        data.pop("csv_path", None)
        data.pop("crossings_csv_path", None)

    os.makedirs(folder)
    try:
        write_report(folder / (PREDICTION_NAME if predicted else REPORT_NAME), summary, _read_csv(crossings), road_labels)
    except Exception as exc:  # the run's numbers matter more than the workbook
        summary["report_error"] = f"{type(exc).__name__}: {exc}"
        shutil.rmtree(folder, ignore_errors=True)
        remove_if_empty(parent, parent.parent)
        folder = None
    else:
        summary["results_folder"] = folder.relative_to(final_root).as_posix()
        # After a prediction they stay behind: counting the rest adds to them.
        if detections is not None and not predicted:
            shutil.move(str(detections), str(folder / DETECTIONS_NAME))

    with open(work_dir / SUMMARY_NAME, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in summary.items() if not k.startswith("_")}, f, indent=2)

    # The report's Crossings sheet now lists the same vehicles.
    if folder is not None and crossings is not None:
        crossings.unlink()
    return folder


def remove_leftovers(work_dir):
    """Delete what a run that will not be carried on left in its working folder:
    its checkpoint and its logs. A video that was stopped, failed or was only
    predicted has them, and the logs of a long one are large.

    The logs of a finished run without a Final Results folder are its only
    ones, so they stay.
    """
    work_dir = Path(work_dir)
    summary = work_dir / SUMMARY_NAME
    try:
        if summary.exists() and not json.loads(summary.read_text(encoding="utf-8")).get("results_folder"):
            return
        for pattern in ("checkpoint.json*", "vehicle_counts_*.csv", "crossings_*.csv"):
            for path in work_dir.glob(pattern):
                path.unlink()
    except (OSError, ValueError, AttributeError) as exc:
        print(f"[Cleanup] Could not clean up {work_dir.name}: {exc}")
    remove_if_empty(work_dir)


def remove_if_empty(*folders):
    for folder in folders:
        try:
            os.rmdir(folder)
        except OSError:  # something is in it
            return


def zip_name(final_root, folder) -> str:
    """What to call the ZIP of a single video: "<video name> - <day> <time>"."""
    *when, name = Path(folder).relative_to(final_root).parts
    return f"{name} - {' '.join(when)}" if when else name


def write_zip(final_root, folders: list, target, missing: list = ()):
    """Pack the results of one or more videos into one ZIP file.

    Every video has the same place in it as in Final Results, with
    its report and its per-frame detections. missing names finished videos
    that have no report to pack: they are listed in a text file, so a video is
    never left out without a word.
    """
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for folder in map(Path, folders):
            name = folder.relative_to(final_root).as_posix()
            detections = folder / DETECTIONS_NAME
            if not detections.is_file():
                detections = folder / RAW_DIR / DETECTIONS_NAME
            report = report_in(folder)
            archive.write(report, f"{name}/{report.name}")
            if detections.is_file():
                archive.write(detections, f"{name}/{DETECTIONS_NAME}")
        if missing:
            archive.writestr(NOT_INCLUDED_NAME, "\r\n".join([
                "These videos were processed, but their Excel report is missing.",
                "It could not be written, or its folder was moved or renamed.",
                "", *missing, "",
            ]))


def find_folder(final_root, video_id: str):
    """The folder of a run finished by v1.3.0, which kept the summary inside
    the Final Results folder. Found by the id in that summary."""
    final_root = Path(final_root)
    if not final_root.is_dir():
        return None
    candidates = sorted(final_root.rglob(f"{RAW_DIR}/{SUMMARY_NAME}"),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                if json.load(f).get("video_id") == video_id:
                    return path.parent.parent
        except (OSError, ValueError):
            continue
    return None

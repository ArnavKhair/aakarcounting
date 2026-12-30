#!/usr/bin/env python3
"""Move results from before v1.4.5 into the folders used now.

They were in "Final Results/<video> - 2026-12-25 14.30", and go to
"Final Results/25-12-2026/14.30/<video>". The time stays the one in the old name,
which is when the video was finished: when it was started was not saved.

Close the app first. Without --move, this only shows what would be moved.

    python tools/move_old_results.py
    python tools/move_old_results.py --move
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import final_results, paths  # noqa: E402

# The number is there if one video was finished twice in the same minute.
OLD_NAME = re.compile(r"(?P<video>.+) - (?P<when>\d{4}-\d\d-\d\d \d\d\.\d\d)(?: \(\d+\))?")


def old_folders(final_root) -> list:
    """(folder, video name, time) for every folder with a name of the old kind."""
    found = []
    for folder in sorted(Path(final_root).iterdir()):
        match = OLD_NAME.fullmatch(folder.name)
        if not match or not folder.is_dir():
            continue
        try:
            when = datetime.datetime.strptime(match["when"], "%Y-%m-%d %H.%M")
        except ValueError:  # looks like a time, but is not one
            continue
        found.append((folder, match["video"], when))
    return found


def summaries(outputs_dir) -> dict:
    """{results folder: its summary.json}. The results page finds a folder by it."""
    found = {}
    for path in Path(outputs_dir).glob(f"*/{final_results.SUMMARY_NAME}"):
        try:
            name = json.loads(path.read_text(encoding="utf-8")).get("results_folder")
        except (OSError, ValueError, AttributeError):
            continue
        if name:
            found[name] = path
    return found


def point_to(summary_path: Path, name: str):
    """Change the folder in a summary. It is replaced whole or not at all."""
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["results_folder"] = name
    new = summary_path.with_name(summary_path.name + ".tmp")
    # Earlier runs are learnt from oldest first, by the time of this file.
    times = summary_path.stat()
    new.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    os.utime(new, ns=(times.st_atime_ns, times.st_mtime_ns))
    os.replace(new, summary_path)


def move_all(final_root, outputs_dir) -> list:
    """Move every old folder. Returns [(old name, new name)]."""
    final_root, moved = Path(final_root), []
    known = summaries(outputs_dir)
    for folder, video, when in old_folders(final_root):
        parent = final_results.time_dir(final_root, when)
        target = final_results.unique_dir(parent, video)
        name = target.relative_to(final_root).as_posix()
        parent.mkdir(parents=True, exist_ok=True)
        folder.rename(target)
        try:
            if folder.name in known:
                point_to(known[folder.name], name)
        except BaseException:
            target.rename(folder)
            final_results.remove_if_empty(parent, parent.parent)
            raise
        moved.append((folder.name, name))
    return moved


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--move", action="store_true", help="move them, not just list them")
    args = parser.parse_args()
    final_root = Path(paths.FINAL_RESULTS_DIR)
    if not final_root.is_dir():
        raise SystemExit("There is no Final Results folder.")
    if args.move:
        moves = move_all(final_root, paths.OUTPUT_DIR)
    else:
        moves = [(folder.name,
                  (final_results.time_dir(final_root, when) / video).relative_to(final_root).as_posix())
                 for folder, video, when in old_folders(final_root)]
    for old, new in moves:
        print(f"{old}\n    -> {new}")
    print(f"{len(moves)} {'moved' if args.move else 'to move. Run again with --move to do it'}.")


if __name__ == "__main__":
    main()

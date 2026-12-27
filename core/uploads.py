"""The temporary folder that holds uploaded videos while the app is open.

The folder goes when the app closes. A crash, a force quit or a power cut skips
that, and an hour of CCTV is gigabytes, so the next start removes what earlier
ones left. A folder that is still in use must survive that: two copies of the
app can be open at once. Each app therefore holds a lock on a file in its own
folder, which the system lets go of however the app ends.
"""
import os
import shutil
import tempfile
import time
from pathlib import Path

PREFIX = "vcai_uploads_"
LOCK_NAME = "in_use.lock"

# A folder without a lock file is from a version before the lock, which may
# still be open, or from an app that is starting right now.
UNLOCKED_MAX_AGE = 24 * 3600


def _lock(handle) -> bool:
    """Take the lock without waiting. False when another app holds it."""
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


class UploadFolder:
    """This app's own upload folder, locked for as long as the app runs."""

    def __init__(self, root=None):
        self.path = Path(tempfile.mkdtemp(prefix=PREFIX, dir=root))
        self._handle = open(self.path / LOCK_NAME, "a+b")
        _lock(self._handle)

    def remove(self):
        self._handle.close()   # Windows does not delete an open file
        shutil.rmtree(self.path, ignore_errors=True)


def _in_use(folder: Path) -> bool:
    try:
        handle = open(folder / LOCK_NAME, "r+b")
    except FileNotFoundError:
        newest = max(p.stat().st_mtime for p in [folder, *folder.iterdir()])
        return time.time() - newest < UNLOCKED_MAX_AGE
    with handle:
        return not _lock(handle)


def remove_leftovers(root=None) -> int:
    """Delete upload folders of apps that are no longer running. Returns how
    many bytes that freed."""
    freed = 0
    for folder in Path(root or tempfile.gettempdir()).glob(PREFIX + "*"):
        try:
            if folder.is_symlink() or not folder.is_dir() or _in_use(folder):
                continue
            size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
            shutil.rmtree(folder)
            freed += size
        except OSError as exc:
            print(f"[Cleanup] Could not remove {folder.name}: {exc}")
    return freed

"""Disk and memory use for the Storage & Memory panel.

Everything the app writes lives in a handful of folders (mostly under the
user's AppData on Windows). This module measures them, clears the parts that
are safe to clear, and opens a folder in the system file browser.
"""

from __future__ import annotations

import gc
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from abogen.studio.store import StudioStore

logger = logging.getLogger(__name__)

# Files younger than this are left alone when clearing, in case something is
# writing them right now.
_SETTLE_SECONDS = 300


def folder_size(path: Optional[Path]) -> int:
    """Total size in bytes of every file under ``path`` (0 if missing)."""
    if path is None:
        return 0
    path = Path(path)
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _count_files(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for p in path.rglob("*") if p.is_file())


def _old_enough(path: Path, now: float) -> bool:
    try:
        return now - path.stat().st_mtime > _SETTLE_SECONDS
    except OSError:
        return False


def model_cache_dir() -> Optional[Path]:
    """Where downloaded voice models live."""
    for name in ("HF_HOME", "HUGGINGFACE_HUB_CACHE"):
        value = os.environ.get(name)
        if value:
            return Path(value)
    try:
        from abogen.utils import get_user_cache_root

        return Path(get_user_cache_root()) / "huggingface"
    except Exception:
        return None


# --------------------------------------------------------------------------
# memory


def process_memory() -> Optional[int]:
    """Resident memory of this process in bytes, if it can be read."""
    try:
        import psutil  # type: ignore

        return int(psutil.Process().memory_info().rss)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        except Exception:
            return None
    try:
        with open("/proc/self/statm", "r", encoding="ascii") as handle:
            pages = int(handle.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        return None


def gpu_memory() -> Optional[Dict[str, Any]]:
    """Graphics card memory held by this app, if PyTorch is loaded with CUDA."""
    torch = sys.modules.get("torch")
    if torch is None:
        return None
    try:
        if not torch.cuda.is_available():
            return None
        index = torch.cuda.current_device()
        total = int(torch.cuda.get_device_properties(index).total_memory)
        return {
            "name": torch.cuda.get_device_name(index),
            "used": int(torch.cuda.memory_reserved(index)),
            "total": total,
        }
    except Exception:
        return None


def free_gpu_memory() -> None:
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is None:
        return
    try:
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


# --------------------------------------------------------------------------
# report


def _project_report(store: StudioStore, project_id: str) -> Dict[str, Any]:
    directory = store.project_dir(project_id)
    parts = {
        "audio": folder_size(directory / "audio"),
        "cache": folder_size(directory / "cache"),
        "exports": folder_size(directory / "exports"),
        "source": folder_size(directory / "source"),
    }
    title = project_id
    try:
        title = store.load(project_id).title
    except Exception:
        pass
    return {
        "id": project_id,
        "title": title,
        "path": str(directory),
        "parts": parts,
        "total": folder_size(directory),
    }


def project_ids(store: StudioStore) -> List[str]:
    if not store.root.exists():
        return []
    return sorted(p.name for p in store.root.iterdir() if (p / "project.json").exists())


def storage_report(
    store: StudioStore,
    *,
    uploads: Optional[Path],
    outputs: Optional[Path],
    voice_loaded: bool = False,
) -> Dict[str, Any]:
    projects = [_project_report(store, pid) for pid in project_ids(store)]
    projects.sort(key=lambda p: p["total"], reverse=True)

    def total(part: str) -> int:
        return sum(p["parts"][part] for p in projects)

    models = model_cache_dir()
    locations = [
        {
            "key": "documents",
            "label": "Documents and their audio",
            "path": str(store.root),
            "size": folder_size(store.root),
            "detail": "Your editor documents: paragraph audio, the copy you're listening to, exports and the uploaded file.",
            "clearable": False,
        },
        {
            "key": "models",
            "label": "Voice models",
            "path": str(models) if models else "",
            "size": folder_size(models),
            "detail": "Downloaded once. Deleting them means downloading them again.",
            "clearable": False,
        },
        {
            "key": "uploads",
            "label": "Temporary uploads",
            "path": str(uploads) if uploads else "",
            "size": folder_size(uploads),
            "detail": "Files waiting to be read. Normally removed straight away.",
            "clearable": True,
        },
        {
            "key": "outputs",
            "label": "Audiobook Builder output",
            "path": str(outputs) if outputs else "",
            "size": folder_size(outputs),
            "detail": "Finished audiobooks from the Audiobook Builder. Not cleared automatically.",
            "clearable": False,
        },
    ]
    return {
        "generated_at": time.time(),
        "locations": locations,
        "projects": projects,
        "totals": {
            "audio": total("audio"),
            "cache": total("cache"),
            "exports": total("exports"),
            "source": total("source"),
            "all": sum(loc["size"] for loc in locations),
            "clearable_cache": total("cache") + folder_size(uploads),
            "clearable_exports": total("exports"),
        },
        "memory": {
            "process": process_memory(),
            "gpu": gpu_memory(),
            "voice_loaded": voice_loaded,
        },
    }


# --------------------------------------------------------------------------
# clearing


def _remove(path: Path) -> int:
    size = folder_size(path)
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError:
        logger.warning("Could not remove %s", path)
        return 0
    return size


def clear_cache(
    store: StudioStore,
    *,
    uploads: Optional[Path],
    busy_projects: Iterable[str] = (),
) -> Dict[str, int]:
    """Remove files the app can always make again.

    * each document's ``cache`` folder (the joined-up listening copy)
    * audio files no paragraph uses any more (left behind by a crash)
    * leftover temporary uploads and export scratch files

    Documents that are rendering right now are skipped.
    """
    busy = set(busy_projects)
    now = time.time()
    freed = 0
    files = 0
    for pid in project_ids(store):
        if pid in busy:
            continue
        directory = store.project_dir(pid)
        cache = directory / "cache"
        if cache.exists():
            files += _count_files(cache)
            freed += _remove(cache)
        for scratch in (directory / "exports").glob("*.ffmeta"):
            if _old_enough(scratch, now):
                files += 1
                freed += _remove(scratch)
        audio_dir = directory / "audio"
        if not audio_dir.exists():
            continue
        try:
            project = store.load(pid)
        except Exception:
            continue
        in_use = {p.audio_file for _s, p in project.iter_paragraphs() if p.audio_file}
        for clip in audio_dir.iterdir():
            if clip.is_file() and clip.name not in in_use and _old_enough(clip, now):
                files += 1
                freed += _remove(clip)
    if uploads is not None and Path(uploads).exists():
        for item in Path(uploads).iterdir():
            if _old_enough(item, now):
                files += _count_files(item) if item.is_dir() else 1
                freed += _remove(item)
    return {"freed": freed, "files": files}


def clear_exports(store: StudioStore, *, busy_projects: Iterable[str] = ()) -> Dict[str, int]:
    """Remove exported files (they can be exported again any time)."""
    busy = set(busy_projects)
    freed = 0
    files = 0
    for pid in project_ids(store):
        if pid in busy:
            continue
        exports = store.project_dir(pid) / "exports"
        if exports.exists():
            files += _count_files(exports)
            freed += _remove(exports)
    return {"freed": freed, "files": files}


# --------------------------------------------------------------------------
# opening a folder


def open_folder(path: Path, runner: Callable[..., Any] = subprocess.Popen) -> None:
    """Show ``path`` in Explorer / Finder / the desktop's file manager."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        runner(["open", str(path)])
    else:
        runner(["xdg-open", str(path)])

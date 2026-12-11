"""Persistent licensed photos. Kiosk lookups queue misses on a single download worker."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from queue import Full, Queue
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from . import photo_sources
from .photo_sources import Photo, PhotoUnavailable

log = logging.getLogger(__name__)
STYLE = "online/photo"
_MAX_PIXELS = 16_000_000


class Pending(PhotoUnavailable):
    """A lookup is queued or waiting to retry."""


class BadImage(ValueError):
    """This candidate could not be safely decoded."""


def save_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def image_path(directory: Path, photo: Photo) -> Path:
    return directory / (hashlib.sha256(photo.src.encode()).hexdigest() + ".photo")


@lru_cache(maxsize=8192)
def _valid_image(path: Path, modified: int, size: int) -> bool:
    try:
        with Image.open(path) as image:
            if image.format != "WEBP" or max(image.size) > 1920:
                return False
            image.load()
            return True
    except (OSError, ValueError, Image.DecompressionBombError):
        log.warning("Unreadable cached photo %s", path.name)
        return False


def _usable(path: Path) -> bool:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return False
    return _valid_image(path, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=8192)
def _read_choice(path: Path, modified: int) -> tuple[Photo | None, int | None]:
    """Cached credit and when to check again in nanoseconds, or None for a settled choice."""
    try:
        value = json.loads(path.read_bytes())
        if value is None:
            return None, modified + 86_400_000_000_000
        version = value.pop("selection_version", 0)
        provisional = value.pop("provisional", False)
        photo = Photo(**value)
        if not all(isinstance(field, str) for field in asdict(photo).values()):
            raise ValueError("Invalid photo record")
        if provisional:
            return photo, modified + 3_600_000_000_000
        if not version and urlsplit(photo.src).hostname == "static.avicommons.org":
            return photo, 0
        return photo, None
    except (ValueError, TypeError, AttributeError):
        log.warning("Unreadable cached photo record %s", path.name)
        return None, 0


# Remember accesses between renders without writing to the Pi's SD card on every poll.
_BUDGET = 256 * 1024 * 1024
_disk_lock = threading.RLock()
_accessed: dict[Path, int] = {}
_checked: set[Path] = set()
_readers: Counter[Path] = Counter()
_dirty: set[Path] = set()


def _trim(directory: Path) -> None:
    """Called under _disk_lock. Each shared image and all its records are one eviction."""
    if _readers[directory]:
        _dirty.add(directory)
        return
    _dirty.discard(directory)
    files = (
        {p: p.stat() for p in directory.iterdir() if p.suffix in (".photo", ".json")}
        if directory.is_dir()
        else {}
    )
    total = sum(stat.st_size for stat in files.values())
    if total <= _BUDGET:
        return
    groups: dict[Path, list[Path]] = {}
    for path, stat in files.items():
        group = path
        if path.suffix == ".json":
            choice, _ = _read_choice(path, stat.st_mtime_ns)
            if choice is not None:
                image = image_path(directory, choice)
                if image in files:
                    group = image
        groups.setdefault(group, []).append(path)

    def last_used(paths: list[Path]) -> int:
        # Metadata records track the species' use; reading an image just to verify
        # it must not make an orphan newer than birds the kiosk actually looked up.
        records = [p for p in paths if p.suffix == ".json"]
        return max((max(files[p].st_atime_ns, _accessed.get(p, 0)) for p in records), default=0)

    for paths in sorted(groups.values(), key=last_used):
        for path in paths:
            path.unlink(missing_ok=True)
            _accessed.pop(path, None)
            total -= files[path].st_size
        if total <= _BUDGET:
            break


@contextmanager
def rendering(directory: Path) -> Iterator[None]:
    """Keep paths valid between selection and the last draw, including one-shot previews."""
    with _disk_lock:
        _readers[directory] += 1
    try:
        yield
    finally:
        with _disk_lock:
            _readers[directory] -= 1
            if not _readers[directory]:
                del _readers[directory]
                if directory in _dirty:
                    _trim(directory)


def _publish(path: Path, choice: Photo | None, *, provisional: bool = False) -> None:
    record = {**asdict(choice), "selection_version": 1} if choice else None
    if record and provisional:
        record["provisional"] = True
    with _disk_lock:
        save_atomic(path, json.dumps(record).encode())
        _accessed[path] = time.time_ns()
        _trim(path.parent)


def _lookup_record(directory: Path, path: Path) -> tuple[Photo | None, bool]:
    try:
        stat = path.stat()
        changed = stat.st_mtime_ns
    except FileNotFoundError:
        return None, False
    now = time.time_ns()
    _accessed[path] = now
    if now - stat.st_atime_ns > 3_600_000_000_000:
        os.utime(path, ns=(now, changed))
    choice, expires = _read_choice(path, changed)
    current = expires is None or now < expires
    if choice is None:
        return None, current
    if _usable(image_path(directory, choice)):
        return choice, current
    return None, False


def _cached(directory: Path, path: Path) -> tuple[Photo | None, bool]:
    with _disk_lock:
        if directory not in _checked:
            _trim(directory)
            _checked.add(directory)
        return _lookup_record(directory, path)


def _download(directory: Path, photo: Photo) -> None:
    path = image_path(directory, photo)
    if _usable(path):
        return
    data = photo_sources.get(photo.src)
    try:
        with Image.open(io.BytesIO(data)) as raw:
            if raw.width * raw.height > _MAX_PIXELS:
                raise BadImage("Photo exceeds the decoded pixel limit")
            raw.draft("RGB", (1920, 1920))
            raw.thumbnail((1920, 1920))
            image = ImageOps.exif_transpose(raw).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise BadImage(str(exc)) from exc
    encoded = io.BytesIO()
    image.save(encoded, "WEBP", quality=92)
    save_atomic(path, encoded.getvalue())


def _resolve(directory: Path, name: str, path: Path) -> Photo | None:
    # Keep a newly written blob until its metadata has been published too.
    with rendering(directory):
        return _fetch_choice(directory, name, path)


def _fetch_choice(directory: Path, name: str, path: Path) -> Photo | None:
    choice, current = _cached(directory, path)
    if current:
        return choice
    failed = None
    try:
        for candidate in photo_sources.candidates(name):
            if isinstance(candidate, PhotoUnavailable):
                failed = str(candidate)
                continue
            try:
                _download(directory, candidate)
            except BadImage as exc:
                log.warning("Skipping photo for %s: %s", name, exc)
                continue
            except HTTPError as exc:
                if exc.code not in (403, 404, 410):
                    failed = str(exc)
                continue
            except PhotoUnavailable as exc:
                failed = str(exc)
                continue
            _publish(path, candidate, provisional=failed is not None)
            return candidate
    except HTTPError as exc:
        raise PhotoUnavailable(f"Photo catalogue returned HTTP {exc.code} for {name}") from exc
    if failed:
        raise PhotoUnavailable(f"Photo download failed for {name}: {failed}")
    if choice is not None:  # A usable legacy photo survives an unsuccessful upgrade.
        _publish(path, choice)
        return choice
    _publish(path, None)
    return None


# Only scheduling takes the lock. Other requests can use disk hits during a download.
_jobs: Queue[tuple[Path, str, Path]] = Queue(maxsize=128)
_lock = threading.Lock()
_started = False
_active: set[Path] = set()
_retry: dict[Path, tuple[int, float]] = {}


def _worker() -> None:
    while True:
        directory, name, path = _jobs.get()
        try:
            _resolve(directory, name, path)
        except Exception as exc:  # Worker boundary: keep processing the other species.
            with _lock:
                delay = min(3600, 2 * _retry.get(path, (15, 0))[0])
                _retry[path] = (delay, time.monotonic() + delay)
            log.warning(
                "Photo for %s failed; retry in %ds: %s",
                name,
                delay,
                exc,
                exc_info=not isinstance(exc, PhotoUnavailable),
            )
        else:
            with _lock:
                _retry.pop(path, None)
        finally:
            with _lock:
                _active.discard(path)
            _jobs.task_done()


def find_or_none(
    directory: Path, name: str, *, background: bool = False, max_pending: int = 0
) -> Photo | None:
    """Return a cached photo or known miss. Pending distinguishes a background lookup."""
    global _started
    path = directory / (hashlib.sha256(name.encode()).hexdigest() + ".json")
    choice, current = _cached(directory, path)
    if current:
        return choice
    if not background:
        try:
            return _resolve(directory, name, path)
        except PhotoUnavailable:
            if choice is None:
                raise
            return choice  # A one-shot preview can still use its previous photograph.
    with _lock:
        # A limited page can check lower-ranked disk hits while its first choices download.
        room = not max_pending or len(_active) < max_pending
        if room and path not in _active and time.monotonic() >= _retry.get(path, (0, 0))[1]:
            if not _started:
                threading.Thread(target=_worker, name="photo-download", daemon=True).start()
                _started = True
            try:
                _jobs.put_nowait((directory, name, path))
            except Full:
                pass  # A later poll will schedule it after the current batch.
            else:
                _active.add(path)
    if choice is not None:
        return choice
    raise Pending(f"Waiting for a photograph of {name}")

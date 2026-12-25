"""Cooperative single-host JSONL transactions."""

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


@contextmanager
def locked(path: Path) -> Iterator[None]:
    lock = path.with_name(path.name + ".lock")
    if fcntl is not None:
        with lock.open("a") as handle:
            # Closing the descriptor releases flock, including on exceptions.
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
        return

    # Atomic creation excludes other processes even without advisory locks.
    marker = lock.with_suffix(".exclusive")
    deadline = time.monotonic() + 10
    while True:
        try:
            marker.touch(exist_ok=False)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Lock held: {marker}")
            time.sleep(0.02)
    try:
        yield
    finally:
        marker.unlink()


def events(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.endswith("\n"):
                raise ValueError("Incomplete journal entry")
            if line.strip():
                yield json.loads(line)


def append(path: Path, event: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

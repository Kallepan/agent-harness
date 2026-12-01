"""Workflow record serialization and locking."""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager


@contextmanager
def locked(path):
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state) + "\n")
    tmp.replace(path)

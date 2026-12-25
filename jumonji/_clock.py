"""A strictly increasing BSON Timestamp source, like mongod's cluster time."""

from __future__ import annotations

import threading
import time

from jumonji.timestamp import Timestamp

_lock = threading.Lock()
_last = (0, 0)


def next_timestamp() -> Timestamp:
    """The next (seconds, increment) pair; never repeats within a process."""
    global _last
    with _lock:
        now = int(time.time())
        seconds, increment = _last
        _last = (now, 1) if now > seconds else (seconds, increment + 1)
        return Timestamp(*_last)

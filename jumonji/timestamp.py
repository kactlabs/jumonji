"""BSON Timestamp, mirroring ``bson.timestamp.Timestamp``."""

from __future__ import annotations

import calendar
import datetime
from typing import Any

UPPERBOUND = 4294967296


class Timestamp:
    """A BSON timestamp: seconds since the epoch plus an ordinal increment."""

    __slots__ = ("__time", "__inc")

    _type_marker = 17

    def __init__(self, time: datetime.datetime | int, inc: int) -> None:
        if isinstance(time, datetime.datetime):
            offset = time.utcoffset()
            if offset is not None:
                time = time - offset
            time = int(calendar.timegm(time.timetuple()))
        if not isinstance(time, int) or isinstance(time, bool):
            raise TypeError(f"time must be an instance of int, not {type(time)}")
        if not isinstance(inc, int) or isinstance(inc, bool):
            raise TypeError(f"inc must be an instance of int, not {type(inc)}")
        if not 0 <= time < UPPERBOUND:
            raise ValueError("time must be contained in [0, 2**32)")
        if not 0 <= inc < UPPERBOUND:
            raise ValueError("inc must be contained in [0, 2**32)")
        self.__time = time
        self.__inc = inc

    @property
    def time(self) -> int:
        return self.__time

    @property
    def inc(self) -> int:
        return self.__inc

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, Timestamp):
            return self.__time == other.time and self.__inc == other.inc
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.time) ^ hash(self.inc)

    def __ne__(self, other: Any) -> bool:
        return not self == other

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, Timestamp):
            return (self.time, self.inc) < (other.time, other.inc)
        return NotImplemented

    def __le__(self, other: Any) -> bool:
        if isinstance(other, Timestamp):
            return (self.time, self.inc) <= (other.time, other.inc)
        return NotImplemented

    def __gt__(self, other: Any) -> bool:
        if isinstance(other, Timestamp):
            return (self.time, self.inc) > (other.time, other.inc)
        return NotImplemented

    def __ge__(self, other: Any) -> bool:
        if isinstance(other, Timestamp):
            return (self.time, self.inc) >= (other.time, other.inc)
        return NotImplemented

    def __repr__(self) -> str:
        return f"Timestamp({self.__time}, {self.__inc})"

    def as_datetime(self) -> datetime.datetime:
        """The time portion as a timezone-aware UTC datetime."""
        return datetime.datetime.fromtimestamp(self.__time, datetime.timezone.utc)

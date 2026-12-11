"""A BSON 64-bit integer, mirroring ``bson.int64.Int64``.

Plain Python ints are stored as BSON int32 when they fit and int64 otherwise, as PyMongo
does. Wrap a value in ``Int64`` to store it as a 64-bit integer regardless of size.
"""

from __future__ import annotations

from typing import Any


class Int64(int):
    """A BSON int64 value. Arithmetic returns plain ``int``, as in ``bson``."""

    __slots__ = ()

    _type_marker = 18

    def __getstate__(self) -> Any:
        return {}

    def __setstate__(self, state: Any) -> None:
        pass

    def __repr__(self) -> str:
        return f"Int64({int(self)})"

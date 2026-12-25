"""Immutable document snapshots for lock-free reads.

Documents are stored as immutable snapshots, allowing reads to proceed without locks.
When a document is modified, a new snapshot is created using copy-on-write semantics.
This provides:
- Lock-free reads with no contention
- Consistent point-in-time views during iteration
- Efficient memory usage through structural sharing
"""

from __future__ import annotations

from typing import Any

from jumonji._values import Document


class ImmutableDocument:
    """An immutable wrapper around a document that prevents modification.

    This uses a simple tuple-based immutable structure to ensure documents cannot
    be modified after creation. Reads are fast and lock-free since the data cannot change.
    """

    __slots__ = ("_data", "_hash")

    def __init__(self, data: Document) -> None:
        # Store as a frozen structure to prevent modification
        self._data = self._freeze(data)
        self._hash: int | None = None

    @staticmethod
    def _freeze(value: Any) -> Any:
        """Convert a mutable document structure to an immutable one."""
        if isinstance(value, dict):
            # Convert dict to tuple of (key, value) pairs for immutability
            return tuple(sorted((k, ImmutableDocument._freeze(v)) for k, v in value.items()))
        elif isinstance(value, list):
            # Convert list to tuple
            return tuple(ImmutableDocument._freeze(v) for v in value)
        else:
            # Primitives and other types are already immutable
            return value

    @staticmethod
    def _unfreeze(value: Any) -> Any:
        """Convert an immutable structure back to a mutable document."""
        if isinstance(value, tuple) and len(value) > 0:
            # Check if this looks like a frozen dict (tuple of (key, value) pairs)
            if all(isinstance(item, tuple) and len(item) == 2 for item in value):
                return {k: ImmutableDocument._unfreeze(v) for k, v in value}
            else:
                # It's a frozen list
                return [ImmutableDocument._unfreeze(v) for v in value]
        else:
            return value

    def to_dict(self) -> Document:
        """Convert back to a mutable document for reading."""
        return self._unfreeze(self._data)  # type: ignore

    def __hash__(self) -> int:
        if self._hash is None:
            self._hash = hash(self._data)
        return self._hash

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ImmutableDocument):
            return False
        return self._data == other._data


class DocumentSnapshot:
    """A lightweight snapshot that stores documents efficiently.

    For small to medium collections, we store the actual immutable document.
    For large-scale usage, this could be extended to use structural sharing or
    copy-on-write B-trees for memory efficiency.
    """

    __slots__ = ("_doc",)

    def __init__(self, doc: Document) -> None:
        """Create a snapshot from a mutable document."""
        # Store a deep copy to ensure immutability
        self._doc = self._deep_copy(doc)

    @staticmethod
    def _deep_copy(value: Any) -> Any:
        """Create a deep copy of the document structure."""
        if isinstance(value, dict):
            return {k: DocumentSnapshot._deep_copy(v) for k, v in value.items()}
        elif isinstance(value, list):
            return [DocumentSnapshot._deep_copy(v) for v in value]
        elif isinstance(value, bytes):
            # bytes are immutable but make a copy to be safe
            return bytes(value)
        else:
            # Immutable types can be shared
            return value

    def get(self) -> Document:
        """Get a copy of the document from this snapshot."""
        # Return a deep copy to maintain immutability guarantees
        return self._deep_copy(self._doc)

    def view(self) -> Document:
        """Get a read-only view of the document.

        WARNING: The returned document should not be modified. It's returned as-is
        for performance. Use get() if you need a modifiable copy.
        """
        return self._doc


class SnapshotManager:
    """Manages document snapshots for a collection.

    Provides versioned snapshots of documents, allowing readers to see a consistent
    view even as writers modify documents. Each write creates a new snapshot version.
    """

    def __init__(self) -> None:
        self._snapshots: dict[Any, DocumentSnapshot] = {}
        self._version = 0

    def put(self, doc_key: Any, doc: Document) -> None:
        """Store a new snapshot of a document."""
        self._snapshots[doc_key] = DocumentSnapshot(doc)
        self._version += 1

    def get(self, doc_key: Any) -> Document | None:
        """Get a copy of a document, or None if not found."""
        snapshot = self._snapshots.get(doc_key)
        return snapshot.get() if snapshot is not None else None

    def view(self, doc_key: Any) -> Document | None:
        """Get a read-only view of a document, or None if not found."""
        snapshot = self._snapshots.get(doc_key)
        return snapshot.view() if snapshot is not None else None

    def remove(self, doc_key: Any) -> None:
        """Remove a document snapshot."""
        self._snapshots.pop(doc_key, None)
        self._version += 1

    def get_all(self) -> list[tuple[Any, Document]]:
        """Get copies of all documents as (key, doc) pairs."""
        return [(key, snapshot.get()) for key, snapshot in self._snapshots.items()]

    def view_all(self) -> list[tuple[Any, Document]]:
        """Get read-only views of all documents as (key, doc) pairs.

        Returns a snapshot of the current state. The list itself is a copy,
        but the documents are views and should not be modified.
        """
        return [(key, snapshot.view()) for key, snapshot in list(self._snapshots.items())]

    def keys(self) -> list[Any]:
        """Get all document keys."""
        return list(self._snapshots.keys())

    def __len__(self) -> int:
        return len(self._snapshots)

    def version(self) -> int:
        """Get the current version number. Increments on each write."""
        return self._version

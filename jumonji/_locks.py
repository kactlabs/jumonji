"""Thread synchronization primitives for concurrent access.

This module provides read-write locks and collection-level locking to enable:
- Concurrent reads while blocking writes
- Collection-level lock granularity instead of store-wide
- Lock-free reads through immutable snapshots
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator


class ReadWriteLock:
    """A read-write lock allowing multiple concurrent readers or one exclusive writer.

    Readers can acquire the lock concurrently. Writers block until all readers release,
    and block new readers until the write completes. This prevents writer starvation while
    maximizing read concurrency.
    """

    def __init__(self) -> None:
        self._readers = 0
        self._writers = 0
        self._read_ready = threading.Condition(threading.Lock())
        self._write_ready = threading.Condition(threading.Lock())

    @contextmanager
    def read_lock(self) -> Iterator[None]:
        """Acquire a shared read lock. Multiple readers can hold this concurrently."""
        self._acquire_read()
        try:
            yield
        finally:
            self._release_read()

    @contextmanager
    def write_lock(self) -> Iterator[None]:
        """Acquire an exclusive write lock. Blocks readers and other writers."""
        self._acquire_write()
        try:
            yield
        finally:
            self._release_write()

    def _acquire_read(self) -> None:
        with self._read_ready:
            # Wait while any writer holds or waits for the lock
            while self._writers > 0:
                self._read_ready.wait()
            self._readers += 1

    def _release_read(self) -> None:
        with self._read_ready:
            self._readers -= 1
            # If this was the last reader, notify waiting writers
            if self._readers == 0:
                with self._write_ready:
                    self._write_ready.notify()

    def _acquire_write(self) -> None:
        # First mark that a writer is waiting
        with self._write_ready:
            self._writers += 1
        
        # Then wait for all readers to finish
        with self._read_ready:
            # Block new readers
            while self._readers > 0:
                # Temporarily release to let readers finish
                self._read_ready.wait_for(lambda: self._readers == 0)

    def _release_write(self) -> None:
        with self._write_ready:
            self._writers -= 1
            if self._writers == 0:
                # Notify all waiting readers
                with self._read_ready:
                    self._read_ready.notify_all()


class CollectionLockManager:
    """Manages per-collection read-write locks with lazy initialization.

    Each collection gets its own lock, allowing concurrent operations on different
    collections. Locks are created on-demand and cleaned up when collections are dropped.
    """

    def __init__(self) -> None:
        self._locks: dict[str, ReadWriteLock] = {}
        self._locks_lock = threading.Lock()

    def get_lock(self, db_name: str, coll_name: str) -> ReadWriteLock:
        """Get or create a read-write lock for a specific collection."""
        key = f"{db_name}.{coll_name}"
        
        # Fast path: lock already exists
        lock = self._locks.get(key)
        if lock is not None:
            return lock
        
        # Slow path: need to create the lock
        with self._locks_lock:
            # Check again in case another thread created it
            lock = self._locks.get(key)
            if lock is None:
                lock = ReadWriteLock()
                self._locks[key] = lock
            return lock

    def remove_lock(self, db_name: str, coll_name: str) -> None:
        """Remove a collection's lock when the collection is dropped."""
        key = f"{db_name}.{coll_name}"
        with self._locks_lock:
            self._locks.pop(key, None)

    def remove_database_locks(self, db_name: str) -> None:
        """Remove all locks for collections in a database."""
        prefix = f"{db_name}."
        with self._locks_lock:
            keys_to_remove = [key for key in self._locks if key.startswith(prefix)]
            for key in keys_to_remove:
                del self._locks[key]

    @contextmanager
    def read(self, db_name: str, coll_name: str) -> Iterator[None]:
        """Context manager for read operations on a collection."""
        lock = self.get_lock(db_name, coll_name)
        with lock.read_lock():
            yield

    @contextmanager
    def write(self, db_name: str, coll_name: str) -> Iterator[None]:
        """Context manager for write operations on a collection."""
        lock = self.get_lock(db_name, coll_name)
        with lock.write_lock():
            yield


class StoreLock:
    """A store-wide lock for database-level operations.

    Used for operations that affect multiple collections or database metadata,
    such as list_databases, drop_database, rename_collection.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()

    @contextmanager
    def acquire(self) -> Iterator[None]:
        """Acquire the store-wide lock."""
        with self._lock:
            yield

    def __enter__(self) -> StoreLock:
        self._lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self._lock.release()

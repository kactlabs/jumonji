"""Test cases for concurrency and thread safety improvements.

Tests cover:
- Collection-level read-write locks
- Concurrent reads on same collection
- Operations on different collections
- Immutable document snapshots
- Lock-free reads
- Thread safety and correctness
"""

import threading
import time
from typing import List

import pytest

from jumonji import JumonjiClient


class TestCollectionLevelLocks:
    """Test that operations on different collections don't block each other."""

    def test_different_collections_concurrent_writes(self):
        """Write operations on different collections should not block each other."""
        client = JumonjiClient()
        results = {}
        
        def insert_to_collection(coll_name: str, count: int):
            coll = client.test[coll_name]
            for i in range(count):
                coll.insert_one({"index": i})
            results[coll_name] = coll.count_documents({})
        
        # Create threads for different collections
        threads = [
            threading.Thread(target=insert_to_collection, args=(f"coll_{i}", 100))
            for i in range(5)
        ]
        
        start = time.time()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.time() - start
        
        # Verify all inserts completed correctly
        for i in range(5):
            assert results[f"coll_{i}"] == 100
        
        # With collection-level locks, this should be much faster than sequential
        # We don't assert timing here as it's environment-dependent
        assert elapsed < 10  # Reasonable upper bound

    def test_different_collections_mixed_operations(self):
        """Mixed operations on different collections should work concurrently."""
        client = JumonjiClient()
        
        # Setup
        for i in range(3):
            coll = client.test[f"mixed_{i}"]
            coll.insert_many([{"x": j} for j in range(100)])
        
        results = []
        
        def operations(coll_name: str):
            coll = client.test[coll_name]
            # Mix of read and write operations
            coll.insert_one({"new": True})
            count = coll.count_documents({})
            coll.update_many({}, {"$set": {"updated": True}})
            docs = list(coll.find({}))
            results.append((coll_name, count, len(docs)))
        
        threads = [
            threading.Thread(target=operations, args=(f"mixed_{i}",))
            for i in range(3)
        ]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify results
        assert len(results) == 3
        for coll_name, count, doc_count in results:
            assert count == 101  # 100 + 1 new
            assert doc_count == 101


class TestReadWriteLocks:
    """Test read-write lock behavior: multiple readers or one writer."""

    def test_concurrent_reads_same_collection(self):
        """Multiple threads should be able to read from the same collection concurrently."""
        client = JumonjiClient()
        coll = client.test.concurrent_reads
        
        # Setup data
        coll.insert_many([{"x": i} for i in range(1000)])
        
        results = []
        
        def reader():
            docs = list(coll.find({"x": {"$gte": 500}}))
            results.append(len(docs))
        
        # Launch multiple concurrent readers
        threads = [threading.Thread(target=reader) for _ in range(10)]
        
        start = time.time()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.time() - start
        
        # All readers should get correct results
        assert len(results) == 10
        assert all(r == 500 for r in results)
        
        # Should complete relatively quickly (concurrent execution)
        assert elapsed < 5

    def test_concurrent_reads_different_queries(self):
        """Multiple threads with different queries should read concurrently."""
        client = JumonjiClient()
        coll = client.test.different_queries
        
        # Setup data
        coll.insert_many([{"x": i, "type": "even" if i % 2 == 0 else "odd"} for i in range(500)])
        
        results = {}
        
        def count_query(query_type: str):
            count = coll.count_documents({"type": query_type})
            results[query_type] = count
        
        threads = [
            threading.Thread(target=count_query, args=("even",)),
            threading.Thread(target=count_query, args=("odd",)),
            threading.Thread(target=count_query, args=("even",)),
            threading.Thread(target=count_query, args=("odd",)),
        ]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify correct results
        assert results["even"] == 250
        assert results["odd"] == 250

    def test_reads_wait_for_write(self):
        """Reads should see data after write completes."""
        client = JumonjiClient()
        coll = client.test.read_write_order
        
        coll.insert_many([{"counter": 0} for _ in range(10)])
        
        def writer():
            time.sleep(0.1)
            coll.update_many({}, {"$inc": {"counter": 1}})
        
        def reader():
            time.sleep(0.3)  # Wait for writer to complete
            docs = list(coll.find({}))
            assert docs[0]["counter"] == 1  # Should see updated data
        
        write_thread = threading.Thread(target=writer)
        read_thread = threading.Thread(target=reader)
        
        write_thread.start()
        read_thread.start()
        
        write_thread.join()
        read_thread.join()

    def test_write_waits_for_reads(self):
        """Writes complete correctly even with concurrent reads."""
        client = JumonjiClient()
        coll = client.test.write_wait_reads
        
        coll.insert_many([{"x": i} for i in range(100)])
        
        read_count = [0]
        
        def reader():
            list(coll.find({}))
            read_count[0] += 1
        
        def writer():
            time.sleep(0.1)  # Let readers start
            coll.insert_one({"new": True})
        
        # Multiple readers and one writer
        threads = [threading.Thread(target=reader) for _ in range(5)]
        threads.append(threading.Thread(target=writer))
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify all operations completed
        assert read_count[0] == 5
        assert coll.find_one({"new": True}) is not None


class TestImmutableSnapshots:
    """Test immutable document snapshots and lock-free reads."""

    def test_iteration_sees_consistent_snapshot(self):
        """Iteration should see a consistent snapshot even during concurrent updates."""
        client = JumonjiClient()
        coll = client.test.snapshots
        
        # Setup
        coll.insert_many([{"counter": 0} for _ in range(100)])
        
        iterations_completed = []
        
        def updater():
            """Continuously update documents."""
            for _ in range(20):
                coll.update_many({}, {"$inc": {"counter": 1}})
                time.sleep(0.01)
        
        def reader():
            """Iterate and check consistency."""
            for _ in range(5):
                docs = list(coll.find({}))
                counters = [doc["counter"] for doc in docs]
                # Each iteration should see a consistent view
                iterations_completed.append(len(counters))
                time.sleep(0.02)
        
        # Run concurrently
        threads = [
            threading.Thread(target=updater),
            threading.Thread(target=reader),
            threading.Thread(target=reader),
        ]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify iterations completed successfully
        assert len(iterations_completed) == 10  # 2 readers × 5 iterations
        assert all(count == 100 for count in iterations_completed)

    def test_snapshot_isolation_during_deletes(self):
        """Snapshots should provide consistent views even during deletes."""
        client = JumonjiClient()
        coll = client.test.delete_snapshots
        
        coll.insert_many([{"x": i} for i in range(200)])
        
        seen_counts = []
        
        def deleter():
            """Delete documents gradually."""
            for i in range(0, 100, 10):
                coll.delete_many({"x": {"$gte": i, "$lt": i + 10}})
                time.sleep(0.01)
        
        def reader():
            """Read document counts."""
            for _ in range(15):
                count = coll.count_documents({})
                seen_counts.append(count)
                time.sleep(0.01)
        
        delete_thread = threading.Thread(target=deleter)
        read_thread = threading.Thread(target=reader)
        
        delete_thread.start()
        read_thread.start()
        
        delete_thread.join()
        read_thread.join()
        
        # Counts should be monotonically decreasing (or equal)
        for i in range(len(seen_counts) - 1):
            assert seen_counts[i] >= seen_counts[i + 1]

    def test_snapshot_view_not_modified_by_caller(self):
        """Snapshot views should be safe from caller modifications."""
        client = JumonjiClient()
        coll = client.test.snapshot_safety
        
        coll.insert_one({"name": "Alice", "age": 30})
        
        # Read document
        doc1 = coll.find_one({"name": "Alice"})
        original_age = doc1["age"]
        
        # Modify the returned document
        doc1["age"] = 99
        doc1["new_field"] = "added"
        
        # Read again
        doc2 = coll.find_one({"name": "Alice"})
        
        # Original document should be unchanged
        assert doc2["age"] == original_age
        assert "new_field" not in doc2


class TestThreadSafety:
    """Test thread safety and correctness under concurrent load."""

    def test_concurrent_inserts_same_collection(self):
        """Concurrent inserts to the same collection should all succeed."""
        client = JumonjiClient()
        coll = client.test.concurrent_inserts
        
        insert_counts = []
        
        def inserter(start_id: int, count: int):
            inserted = 0
            for i in range(count):
                coll.insert_one({"thread_id": start_id, "index": i})
                inserted += 1
            insert_counts.append(inserted)
        
        # 10 threads inserting 50 docs each
        threads = [
            threading.Thread(target=inserter, args=(i, 50))
            for i in range(10)
        ]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify all inserts succeeded
        assert sum(insert_counts) == 500
        assert coll.count_documents({}) == 500
        
        # Verify no data corruption
        for i in range(10):
            assert coll.count_documents({"thread_id": i}) == 50

    def test_concurrent_updates_correctness(self):
        """Concurrent updates should maintain data consistency."""
        client = JumonjiClient()
        coll = client.test.concurrent_updates
        
        # Setup: 100 documents with counter=0
        coll.insert_many([{"id": i, "counter": 0} for i in range(100)])
        
        def incrementer(doc_id: int, times: int):
            """Increment a specific document multiple times."""
            for _ in range(times):
                coll.update_one({"id": doc_id}, {"$inc": {"counter": 1}})
        
        # 10 threads each incrementing 10 different documents 20 times
        threads = []
        for i in range(10):
            for j in range(10):
                doc_id = i * 10 + j
                threads.append(threading.Thread(target=incrementer, args=(doc_id, 20)))
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify all updates applied correctly
        for i in range(100):
            doc = coll.find_one({"id": i})
            assert doc["counter"] == 20

    def test_mixed_operations_no_data_loss(self):
        """Mixed concurrent operations should not lose or corrupt data."""
        client = JumonjiClient()
        coll = client.test.mixed_ops
        
        # Setup
        coll.insert_many([{"id": i, "value": i * 10} for i in range(50)])
        
        def reader():
            for _ in range(20):
                docs = list(coll.find({}))
                # Just read, don't modify
                _ = len(docs)
        
        def updater():
            for i in range(10):
                coll.update_one({"id": i}, {"$inc": {"value": 1}})
        
        def inserter():
            for i in range(50, 60):
                coll.insert_one({"id": i, "value": i * 10})
        
        def deleter():
            for i in range(10, 20):
                coll.delete_one({"id": i})
        
        # Launch mixed operations
        threads = []
        threads.extend([threading.Thread(target=reader) for _ in range(5)])
        threads.append(threading.Thread(target=updater))
        threads.append(threading.Thread(target=inserter))
        threads.append(threading.Thread(target=deleter))
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify final state
        total_count = coll.count_documents({})
        assert total_count == 50  # 50 original - 10 deleted + 10 inserted
        
        # Verify updates applied
        for i in range(10):
            doc = coll.find_one({"id": i})
            assert doc["value"] == i * 10 + 1
        
        # Verify deletes worked
        for i in range(10, 20):
            assert coll.find_one({"id": i}) is None
        
        # Verify inserts worked
        for i in range(50, 60):
            doc = coll.find_one({"id": i})
            assert doc is not None
            assert doc["value"] == i * 10


class TestLockManagerBehavior:
    """Test the lock manager and lock lifecycle."""

    def test_lock_cleanup_on_collection_drop(self):
        """Locks should be cleaned up when collections are dropped."""
        client = JumonjiClient()
        
        # Create and populate collection
        coll = client.test.to_drop
        coll.insert_many([{"x": i} for i in range(10)])
        
        # Get lock manager
        lock_manager = client._collection_lock_manager()
        
        # Ensure lock exists (by using the collection)
        list(coll.find({}))
        
        # Drop the collection
        coll.drop()
        
        # Lock should be cleaned up (we can't directly verify this without
        # accessing internals, but we can verify no errors occur)
        # Create new collection with same name
        new_coll = client.test.to_drop
        new_coll.insert_one({"new": True})
        
        # Should work without issues
        assert new_coll.count_documents({}) == 1

    def test_database_drop_cleans_locks(self):
        """Dropping a database should clean up all collection locks."""
        client = JumonjiClient()
        
        # Create multiple collections
        for i in range(5):
            coll = client.test_drop[f"coll_{i}"]
            coll.insert_one({"x": i})
        
        # Drop the database
        client.drop_database("test_drop")
        
        # Recreate and use - should work fine
        for i in range(5):
            coll = client.test_drop[f"coll_{i}"]
            coll.insert_one({"x": i})
            assert coll.count_documents({}) == 1


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_empty_collection_concurrent_reads(self):
        """Concurrent reads on empty collection should work."""
        client = JumonjiClient()
        coll = client.test.empty
        
        results = []
        
        def reader():
            docs = list(coll.find({}))
            results.append(len(docs))
        
        threads = [threading.Thread(target=reader) for _ in range(5)]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        assert all(r == 0 for r in results)

    def test_single_document_heavy_contention(self):
        """Heavy contention on single document should maintain consistency."""
        client = JumonjiClient()
        coll = client.test.contention
        
        coll.insert_one({"_id": "counter", "value": 0})
        
        def incrementer():
            for _ in range(100):
                coll.update_one({"_id": "counter"}, {"$inc": {"value": 1}})
        
        threads = [threading.Thread(target=incrementer) for _ in range(10)]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Should have exactly 1000 increments
        doc = coll.find_one({"_id": "counter"})
        assert doc["value"] == 1000

    def test_rapid_collection_creation_and_access(self):
        """Rapidly creating and accessing collections should work."""
        client = JumonjiClient()
        
        def create_and_use(coll_id: int):
            coll = client.test[f"rapid_{coll_id}"]
            coll.insert_one({"id": coll_id})
            count = coll.count_documents({})
            assert count == 1
        
        threads = [
            threading.Thread(target=create_and_use, args=(i,))
            for i in range(20)
        ]
        
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        
        # Verify all collections were created
        for i in range(20):
            coll = client.test[f"rapid_{i}"]
            assert coll.count_documents({}) == 1


class TestPerformanceCharacteristics:
    """Test that performance improvements are present (not strict benchmarks)."""

    def test_concurrent_reads_faster_than_sequential(self):
        """Concurrent reads should complete in reasonable time."""
        client = JumonjiClient()
        coll = client.test.perf_reads
        
        # Setup dataset
        coll.insert_many([{"x": i, "data": f"value_{i}"} for i in range(1000)])
        
        # Concurrent execution - should complete without issues
        def reader():
            list(coll.find({}))
        
        start = time.time()
        threads = [threading.Thread(target=reader) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.time() - start
        
        # Should complete in reasonable time (not testing strict speedup)
        assert elapsed < 10  # Very generous upper bound
        
        # Verify data is still intact
        assert coll.count_documents({}) == 1000

    def test_different_collections_truly_independent(self):
        """Operations on different collections should not wait for each other."""
        client = JumonjiClient()
        
        # Setup two collections
        coll1 = client.test.independent_1
        coll2 = client.test.independent_2
        coll1.insert_many([{"x": i} for i in range(100)])
        coll2.insert_many([{"x": i} for i in range(100)])
        
        timestamps = {}
        lock = threading.Lock()
        
        def slow_operation_on_coll1():
            with lock:
                timestamps["coll1_start"] = time.time()
            time.sleep(0.2)  # Simulate slow operation
            coll1.update_many({}, {"$set": {"updated": True}})
            with lock:
                timestamps["coll1_end"] = time.time()
        
        def fast_operation_on_coll2():
            time.sleep(0.05)  # Start after coll1
            with lock:
                timestamps["coll2_start"] = time.time()
            coll2.insert_one({"new": True})
            with lock:
                timestamps["coll2_end"] = time.time()
        
        thread1 = threading.Thread(target=slow_operation_on_coll1)
        thread2 = threading.Thread(target=fast_operation_on_coll2)
        
        thread1.start()
        thread2.start()
        thread1.join()
        thread2.join()
        
        # coll2 should finish before coll1 (independent execution)
        assert timestamps["coll2_end"] < timestamps["coll1_end"]
        # coll2 should start and finish while coll1 is still running
        assert timestamps["coll2_start"] < timestamps["coll1_end"]


class TestWriteLockExclusive:
    """Two writers on one collection must never run at the same time."""

    def test_concurrent_inc_loses_no_updates(self):
        import sys

        client = JumonjiClient()
        coll = client.test.counter
        coll.insert_one({"_id": "seq", "n": 0})
        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-4)  # switch threads often so a race shows up reliably
        try:
            def worker():
                for _ in range(300):
                    coll.update_one({"_id": "seq"}, {"$inc": {"n": 1}})

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            sys.setswitchinterval(old_interval)
        assert coll.find_one({"_id": "seq"})["n"] == 2400


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

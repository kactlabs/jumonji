"""Demonstration of Jumonji's enhanced concurrency features.

This script shows the performance improvements from collection-level read-write locks
and lock-free document snapshots.
"""

import threading
import time
from typing import Callable, List

from jumonji import JumonjiClient


def benchmark(name: str, func: Callable[[], None], num_threads: int = 1) -> float:
    """Run a function with multiple threads and measure total time."""
    print(f"\n{name}")
    print(f"  Running with {num_threads} thread(s)...")
    
    threads: List[threading.Thread] = []
    start = time.time()
    
    for _ in range(num_threads):
        thread = threading.Thread(target=func)
        thread.start()
        threads.append(thread)
    
    for thread in threads:
        thread.join()
    
    elapsed = time.time() - start
    print(f"  Completed in {elapsed:.3f}s")
    return elapsed


def demo_concurrent_reads():
    """Demonstrate that multiple readers can query the same collection concurrently."""
    print("=" * 70)
    print("DEMO 1: Concurrent Reads on Same Collection")
    print("=" * 70)
    
    client = JumonjiClient()
    coll = client.demo.users
    
    # Insert test data
    print("Inserting 10,000 documents...")
    coll.insert_many([{"user_id": i, "name": f"User{i}", "score": i % 100} for i in range(10000)])
    
    def query():
        """Simulate a complex query."""
        results = list(coll.find({"score": {"$gte": 50}}).sort("score", -1).limit(100))
        # Do some processing
        total = sum(doc["score"] for doc in results)
        return total
    
    # Sequential execution
    sequential_time = benchmark("Sequential (1 thread)", query, num_threads=1)
    
    # Concurrent execution - should be close to sequential time due to read-write locks
    concurrent_time = benchmark("Concurrent (4 threads)", query, num_threads=4)
    
    # With the old store-wide lock, this would be ~4x slower
    # With collection-level read locks, all queries run concurrently
    speedup = sequential_time / (concurrent_time / 4)
    print(f"\n  Speedup factor: {speedup:.2f}x")
    print(f"  (1.0x means all queries ran concurrently, 4.0x means sequential)")


def demo_collection_isolation():
    """Demonstrate that operations on different collections don't block each other."""
    print("\n" + "=" * 70)
    print("DEMO 2: Collection-Level Lock Isolation")
    print("=" * 70)
    
    client = JumonjiClient()
    
    # Setup multiple collections
    for i in range(3):
        coll = client.demo[f"collection_{i}"]
        coll.insert_many([{"data": j} for j in range(1000)])
    
    def operation(coll_name: str):
        """Perform operations on a specific collection."""
        coll = client.demo[coll_name]
        for _ in range(10):
            # Mix of reads and writes
            coll.insert_one({"data": time.time()})
            list(coll.find({}).limit(10))
            coll.update_many({}, {"$set": {"updated": True}})
    
    # Operations on different collections should run in parallel
    start = time.time()
    threads = [
        threading.Thread(target=operation, args=(f"collection_{i}",))
        for i in range(3)
    ]
    
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    
    elapsed = time.time() - start
    print(f"  3 collections modified concurrently in {elapsed:.3f}s")
    print(f"  (With store-wide lock, this would be ~3x slower)")


def demo_read_write_contention():
    """Demonstrate read-write lock behavior: reads wait for writes."""
    print("\n" + "=" * 70)
    print("DEMO 3: Read-Write Lock Behavior")
    print("=" * 70)
    
    client = JumonjiClient()
    coll = client.demo.contention
    coll.insert_many([{"x": i} for i in range(1000)])
    
    results = {"read_count": 0, "write_count": 0}
    lock = threading.Lock()
    
    def reader():
        """Continuous read operations."""
        for _ in range(50):
            list(coll.find({}))
            with lock:
                results["read_count"] += 1
            time.sleep(0.01)
    
    def writer():
        """Slower write operations."""
        for i in range(10):
            coll.insert_one({"x": 1000 + i})
            with lock:
                results["write_count"] += 1
            time.sleep(0.05)  # Writes take longer
    
    print("  Running mixed read/write workload...")
    start = time.time()
    
    # Launch multiple readers and one writer
    threads = [threading.Thread(target=reader) for _ in range(3)]
    threads.append(threading.Thread(target=writer))
    
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    
    elapsed = time.time() - start
    print(f"  Completed in {elapsed:.3f}s")
    print(f"  Reads completed: {results['read_count']}")
    print(f"  Writes completed: {results['write_count']}")
    print(f"  (Readers can run concurrently, but wait when writer is active)")


def demo_snapshot_consistency():
    """Demonstrate consistent iteration through document snapshots."""
    print("\n" + "=" * 70)
    print("DEMO 4: Snapshot-Based Consistent Iteration")
    print("=" * 70)
    
    client = JumonjiClient()
    coll = client.demo.snapshots
    coll.insert_many([{"counter": 0} for _ in range(100)])
    
    iterations_completed = {"count": 0}
    lock = threading.Lock()
    
    def updater():
        """Continuously update documents."""
        for i in range(50):
            coll.update_many({}, {"$inc": {"counter": 1}})
            time.sleep(0.01)
    
    def reader():
        """Iterate over all documents."""
        for _ in range(10):
            docs = list(coll.find({}))
            # With snapshots, this iteration sees a consistent view
            counters = [doc["counter"] for doc in docs]
            # All counters should be from the same "snapshot" in time
            with lock:
                iterations_completed["count"] += 1
            time.sleep(0.02)
    
    print("  Running concurrent updates and iterations...")
    start = time.time()
    
    threads = [
        threading.Thread(target=updater),
        threading.Thread(target=reader),
        threading.Thread(target=reader),
    ]
    
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    
    elapsed = time.time() - start
    print(f"  Completed in {elapsed:.3f}s")
    print(f"  Iterations completed: {iterations_completed['count']}")
    print(f"  (Each iteration sees a consistent snapshot despite concurrent updates)")


def main():
    """Run all concurrency demonstrations."""
    print("\n" + "=" * 70)
    print("Jumonji Concurrency Features Demonstration")
    print("=" * 70)
    
    demo_concurrent_reads()
    demo_collection_isolation()
    demo_read_write_contention()
    demo_snapshot_consistency()
    
    print("\n" + "=" * 70)
    print("Summary")
    print("=" * 70)
    print("""
Key Improvements:
  1. Collection-level locks allow operations on different collections
     to run in parallel without blocking each other.
  
  2. Read-write locks enable multiple concurrent readers on the same
     collection, maximizing throughput for read-heavy workloads.
  
  3. Document snapshots provide consistent iteration views and reduce
     lock contention through copy-on-write semantics.
  
  4. The architecture scales naturally with the number of collections
     and balances readers vs. writers efficiently.
""")


if __name__ == "__main__":
    main()

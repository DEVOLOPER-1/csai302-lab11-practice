"""Runs the five required cases from STUDENT_TASK.md and prints the observed numbers.

    python cases.py        # the report's case table is written from this output
"""

import math
import random
import threading
import time

from student import MISSING, LearnedIndex, SharedStore, TieredCache


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def case1_cold_read_then_second_server():
    print("== Case 1: cold get, then the same key from a second app server")
    clock = FakeClock()
    calls = [0]

    def loader(key):
        calls[0] += 1
        return {"id": key, "price": 10}

    store = SharedStore(clock)
    a = TieredCache(loader, store, clock)
    b = TieredCache(loader, store, clock)
    a.get("p1")
    print(f"  a.get(p1) -> tier={a.last_tier}, loader calls={calls[0]}")
    value = b.get("p1")
    print(f"  b.get(p1) -> tier={b.last_tier}, value={value}, loader calls={calls[0]}")
    print(f"  a stats={a.stats}")
    print(f"  b stats={b.stats}")


def case2_single_flight():
    print("\n== Case 2: 32 threads ask for one missing key while the loader takes 0.2 s")

    def run(caches, key="hot"):
        barrier = threading.Barrier(len(caches))
        errors = []

        def worker(cache):
            barrier.wait()
            try:
                cache.get(key)
            except RuntimeError as exc:
                errors.append(str(exc))

        threads = [threading.Thread(target=worker, args=(c,)) for c in caches]
        start = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return time.perf_counter() - start, len(errors)

    def slow_loader(key):
        time.sleep(0.2)
        return key

    calls = [0]
    lock = threading.Lock()

    def counted(key):
        with lock:
            calls[0] += 1
        return slow_loader(key)

    shared = SharedStore()
    one = TieredCache(counted, shared)
    elapsed, _ = run([one] * 32)
    print(f"  with single flight (one cache, 32 threads): loader calls={calls[0]}, "
          f"{elapsed * 1000:.0f} ms")

    calls = [0]
    shared = SharedStore()
    caches = [TieredCache(counted, shared) for _ in range(32)]
    elapsed, _ = run(caches)
    print(f"  no single flight (32 caches, one per thread): loader calls={calls[0]}, "
          f"{elapsed * 1000:.0f} ms")

    gate, calls = threading.Event(), [0]

    def failing(key):
        with lock:
            calls[0] += 1
        gate.wait(5)
        raise RuntimeError("database timeout")

    cache = TieredCache(failing, SharedStore())
    results = []

    def worker():
        try:
            cache.get("hot")
        except RuntimeError as exc:
            results.append(str(exc))

    threads = [threading.Thread(target=worker) for _ in range(32)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in threads:
        t.join()
    print(f"  failing loader: loader calls={calls[0]}, callers with the exception={len(results)}")
    try:
        cache.get("hot")
    except RuntimeError:
        pass
    print(f"  next get after the failure tries the loader again: loader calls={calls[0]}")


def case3_stale_fill():
    print("\n== Case 3: stale-fill race (load starts, another server invalidates, load finishes)")
    clock = FakeClock()
    gate = threading.Event()
    db = {"p7": {"id": 7, "price": 17}}

    def loader(key):
        value = db.get(key)             # reads the old price, then stalls
        gate.wait(5)
        return value

    store = SharedStore(clock)
    a = TieredCache(loader, store, clock)
    b = TieredCache(loader, store, clock)
    got = []
    reader = threading.Thread(target=lambda: got.append(a.get("p7")))
    reader.start()
    time.sleep(0.1)
    print("  1. a.get(p7): misses L1 and L2, starts loading, read price 17")
    db["p7"] = {"id": 7, "price": 777}
    b.invalidate("p7")
    print("  2. the database changes to 777 and b.invalidate(p7) bumps the key's generation")
    gate.set()
    reader.join()
    print(f"  3. the load finishes and a's caller gets price {got[0]['price']}")
    print(f"  with rule 5: L2 holds the key? {store.get('p7') is not MISSING}")
    print(f"  next a.get(p7) -> price {a.get('p7')['price']}, tier={a.last_tier}")
    store.set("p7", {"id": 7, "price": 17}, 60)     # what an unconditional install would leave
    print(f"  without rule 5: L2 would hold price {store.get('p7')['price']} for l2_ttl=60 s")


def case4_negative_caching():
    print("\n== Case 4: a product that does not exist, looked up 1,000 times")
    clock = FakeClock()
    db = {}
    calls = [0]

    def loader(key):
        calls[0] += 1
        return db.get(key)

    cache = TieredCache(loader, SharedStore(clock), clock, negative_ttl=10)
    for _ in range(1000):
        cache.get("ghost")
    print(f"  with negative caching: loader calls={calls[0]}, "
          f"negative_hits={cache.stats['negative_hits']}")

    clock2, calls = FakeClock(), [0]
    cache2 = TieredCache(loader, SharedStore(clock2), clock2, negative_ttl=0)
    for _ in range(1000):
        cache2.get("ghost")
    print(f"  without negative caching (negative_ttl=0): loader calls={calls[0]}")

    clock, calls = FakeClock(), [0]
    db = {}
    cache = TieredCache(loader, SharedStore(clock), clock, negative_ttl=10)
    print(f"  t=0 get -> {cache.get('ghost')}, loader calls={calls[0]}")
    clock.now = 4
    db["ghost"] = {"id": "new"}
    print(f"  t=4 the product is created; get -> {cache.get('ghost')}, loader calls={calls[0]}")
    clock.now = 11
    print(f"  t=11 get -> {cache.get('ghost')}, loader calls={calls[0]}, tier={cache.last_tier}")


def case5_learned_index():
    print("\n== Case 5: learned index on 200,000 keys (same data as benchmark.py)")
    rng = random.Random(8)
    data = {
        "sequential": list(range(200_000)),
        "uniform": sorted({rng.randrange(10**12) for _ in range(200_000)}),
        "lognormal": sorted({int(rng.lognormvariate(0, 2) * 10**9) for _ in range(200_000)}),
    }
    sample_rng = random.Random(8)
    print(f"  {'keys':<11}{'eps':>4}{'segments':>10}{'avg probes':>12}"
          f"{'log2(n)':>9}{'max probes':>11}")
    for name, keys in data.items():
        for eps in (8, 64):
            index = LearnedIndex(keys, eps=eps)
            sample = [keys[sample_rng.randrange(len(keys))] for _ in range(5_000)]
            probes = 0
            worst = 0
            for k in sample:
                assert index.lookup(k) is not None
                probes += index.last_probes
                worst = max(worst, index.last_probes)
            print(f"  {name:<11}{eps:>4}{len(index.segments):>10,}{probes / len(sample):>12.1f}"
                  f"{math.log2(len(keys)):>9.1f}{worst:>11}")


if __name__ == "__main__":
    case1_cold_read_then_second_server()
    case2_single_flight()
    case3_stale_fill()
    case4_negative_caching()
    case5_learned_index()

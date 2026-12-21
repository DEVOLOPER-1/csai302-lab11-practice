"""Extra tests for Practice 11: the clauses the public suite does not cover."""

import threading
import time
import unittest

from student import MISSING, LearnedIndex, SharedStore, TieredCache


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class CountingDB:
    def __init__(self, data, delay=0.0):
        self.data, self.delay, self.calls = dict(data), delay, 0
        self.gate = None
        self.lock = threading.Lock()

    def __call__(self, key):
        with self.lock:
            self.calls += 1
        value = self.data.get(key)
        if self.gate is not None:
            self.gate.wait(5)
        if self.delay:
            time.sleep(self.delay)
        return value


class SharedStoreExtraTests(unittest.TestCase):
    def test_lru_eviction_order(self):
        s = SharedStore(max_keys=3)
        for k in "abc":
            s.set(k, k)
        s.get("a")                       # order is now b, c, a
        s.set("d", "d")                  # evicts b
        self.assertIs(s.get("b"), MISSING)
        s.set("a", "a2")                 # an existing key is refreshed, not duplicated
        s.set("e", "e")                  # order was c, d, a -> evicts c
        self.assertIs(s.get("c"), MISSING)
        self.assertEqual((s.get("a"), s.get("d"), s.get("e")), ("a2", "d", "e"))

    def test_set_replaces_value_and_ttl(self):
        clock = FakeClock()
        s = SharedStore(clock)
        s.set("k", 1, ttl=10)
        s.set("k", 2, ttl=1)
        self.assertEqual(s.get("k"), 2)
        clock.now = 2
        self.assertIs(s.get("k"), MISSING)

    def test_delete_of_expired_key_is_false(self):
        clock = FakeClock()
        s = SharedStore(clock)
        s.set("k", 1, ttl=5)
        clock.now = 5
        self.assertFalse(s.delete("k"))
        self.assertIs(s.get("k"), MISSING)


class TieredCacheExtraTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.db = CountingDB({"p1": "old", "p2": "two"})
        self.store = SharedStore(self.clock)
        self.a = TieredCache(self.db, self.store, self.clock, l1_size=4, l1_ttl=5, l2_ttl=60,
                             negative_ttl=10)
        self.b = TieredCache(self.db, self.store, self.clock, l1_size=4, l1_ttl=5, l2_ttl=60,
                             negative_ttl=10)

    def test_loader_failure_is_not_cached_and_is_retried(self):
        outcomes = [TimeoutError("down"), TimeoutError("down"), "ok"]
        calls = []

        def loader(key):
            calls.append(key)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        cache = TieredCache(loader, SharedStore(self.clock), self.clock)
        for _ in range(2):
            with self.assertRaises(TimeoutError):
                cache.get("k")
        self.assertIs(cache.store.get("k"), MISSING)
        self.assertEqual(cache.get("k"), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(cache.stats["loads"], 3)

    def test_stale_fill_from_a_different_instance(self):
        self.db.gate = threading.Event()
        got = []
        reader = threading.Thread(target=lambda: got.append(self.a.get("p1")))
        reader.start()
        time.sleep(0.1)                  # a is inside the loader with the old value
        self.db.data["p1"] = "new"
        self.b.invalidate("p1")          # another server invalidates while a loads
        self.db.gate.set()
        reader.join()
        self.assertEqual(got, ["old"])
        self.assertIs(self.store.get("p1"), MISSING)     # not installed in L2
        self.db.gate = None
        self.assertEqual(self.a.get("p1"), "new")
        self.assertEqual(self.a.last_tier, "loader")

    def test_put_on_one_server_is_read_from_another(self):
        self.b.get("p2")
        self.a.put("p2", "written")
        self.assertEqual(self.b.get("p2"), "written")
        self.assertEqual(self.b.last_tier, "L2")
        self.assertEqual(self.db.calls, 1)
        self.a.put("p2", "written again")
        self.assertEqual(self.b.get("p2"), "written again")
        self.assertEqual(self.b.last_tier, "L2")
        self.assertEqual(self.a.get("p2"), "written again")
        self.assertEqual(self.a.last_tier, "L1")

    def test_put_blocks_an_inflight_fill(self):
        self.db.gate = threading.Event()
        got = []
        reader = threading.Thread(target=lambda: got.append(self.a.get("p1")))
        reader.start()
        time.sleep(0.1)
        self.b.put("p1", "from put")     # rule 6 counts as an invalidation
        self.db.gate.set()
        reader.join()
        self.assertEqual(got, ["old"])
        self.assertEqual(self.store.get("p1"), "from put")
        self.db.gate = None
        self.assertEqual(self.a.get("p1"), "from put")

    def test_negative_entry_expires_in_both_tiers(self):
        cache = TieredCache(self.db, self.store, self.clock, l1_ttl=5, l2_ttl=60, negative_ttl=4)
        for _ in range(3):
            self.assertIsNone(cache.get("ghost"))
        self.assertEqual(self.db.calls, 1)
        self.clock.now = 5               # past negative_ttl in L1 and L2
        self.db.data["ghost"] = "created"
        self.assertEqual(cache.get("ghost"), "created")
        self.assertEqual(self.db.calls, 2)
        self.assertEqual(cache.last_tier, "loader")

    def test_shared_exception_in_single_flight(self):
        barrier, gate = threading.Barrier(6), threading.Event()
        errors, calls = [], [0]

        def loader(key):
            calls[0] += 1
            gate.wait(5)                 # hold the flight open so every thread joins it
            raise ValueError("bad row")

        cache = TieredCache(loader, SharedStore(self.clock), self.clock)

        def worker():
            barrier.wait()
            try:
                cache.get("k")
            except ValueError as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        time.sleep(0.1)
        gate.set()
        for t in threads:
            t.join()
        self.assertEqual((len(errors), calls[0]), (6, 1))
        self.assertEqual(cache.stats["loads"], 1)


class LearnedIndexExtraTests(unittest.TestCase):
    def test_single_key_and_buffer_retrain(self):
        index = LearnedIndex([42], eps=2, buffer_limit=2)
        self.assertEqual(len(index.segments), 1)
        self.assertEqual((index.lookup(42), index.predict(42)), (0, 0))
        self.assertIsNone(index.lookup(41))
        self.assertFalse(index.contains(41))
        index.insert(41)
        self.assertTrue(index.contains(41))
        self.assertIsNone(index.lookup(41))          # buffered keys have no position
        self.assertEqual(index.range(0, 100), [41, 42])
        index.insert(43)                             # buffer reaches the limit -> retrain
        self.assertEqual(index.retrains, 1)
        self.assertEqual((index.lookup(41), index.lookup(43)), (0, 2))
        self.assertEqual(len(index), 3)

    def test_duplicate_inserts_are_ignored(self):
        index = LearnedIndex([10, 20, 30], eps=2, buffer_limit=2)
        index.insert(10)                             # trained key
        index.insert(20)
        self.assertEqual((len(index), len(index.buffer), index.retrains), (3, 0, 0))
        index.insert(25)
        index.insert(25)                             # buffered key
        self.assertEqual((len(index), len(index.buffer), index.retrains), (4, 1, 0))
        self.assertEqual(index.range(20, 26), [20, 25])


if __name__ == "__main__":
    unittest.main(verbosity=2)

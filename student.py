"""Practice 11: two-tier cache, error-bounded learned index, and simple recommender."""

import bisect
import heapq
import math
import threading
import time
from collections import OrderedDict

MISSING = object()          # "no entry" marker returned by SharedStore.get


# ===================================================== Part A: the two-tier cache
class SharedStore:
    """The L2 tier (like Redis), shared by every TieredCache. Must be thread-safe."""

    def __init__(self, clock=time.monotonic, max_keys=None):
        self.clock = clock
        self.max_keys = max_keys
        self._lock = threading.RLock()
        self._data = OrderedDict()      # key -> (value, expires_at or None), LRU first
        self._subscribers = []
        # Per-key counter bumped by TieredCache.invalidate/put. A load reads it when it
        # starts and installs its result only if it is still the same (no stale fills).
        self._generations = {}

    def _live_value(self, key, now):
        entry = self._data.get(key)
        if entry is None:
            return MISSING
        value, expires_at = entry
        if expires_at is not None and now >= expires_at:
            del self._data[key]
            return MISSING
        return value

    def _drop_expired(self, now):
        for key in [k for k, (_, exp) in self._data.items() if exp is not None and now >= exp]:
            del self._data[key]

    def _store(self, key, value, ttl, now):
        """Insert or replace under the lock; evicts the LRU key to stay within max_keys."""
        if self.max_keys is not None and self.max_keys <= 0:
            return
        self._data.pop(key, None)
        if self.max_keys is not None:
            self._drop_expired(now)
            while len(self._data) >= self.max_keys:
                self._data.popitem(last=False)
        self._data[key] = (value, None if ttl is None else now + ttl)

    def _generation(self, key):
        with self._lock:
            return self._generations.get(key, 0)

    def _bump_generation(self, key):
        with self._lock:
            self._generations[key] = self._generations.get(key, 0) + 1

    def get(self, key):
        with self._lock:
            value = self._live_value(key, self.clock())
            if value is MISSING:
                return MISSING
            self._data.move_to_end(key)
            return value

    def set(self, key, value, ttl=None) -> None:
        with self._lock:
            self._store(key, value, ttl, self.clock())

    def delete(self, key) -> bool:
        with self._lock:
            if self._live_value(key, self.clock()) is MISSING:
                return False
            del self._data[key]
            return True

    def subscribe(self, callback) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def publish(self, message) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            callback(message)


class _Flight:
    """One load in progress, shared by every thread waiting for the same key."""

    __slots__ = ("done", "value", "error")

    def __init__(self):
        self.done = threading.Event()
        self.value = None
        self.error = None


class TieredCache:
    """One application server's cache: L1 (in process) -> L2 (SharedStore) -> loader."""

    def __init__(self, loader, store, clock=time.monotonic, l1_size=128, l1_ttl=5.0, l2_ttl=60.0,
                 negative_ttl=10.0):
        self.loader = loader
        self.store = store
        self.clock = clock
        self.l1_size = l1_size
        self.l1_ttl = l1_ttl
        self.l2_ttl = l2_ttl
        self.negative_ttl = negative_ttl
        self.stats = {"l1_hits": 0, "l2_hits": 0, "loads": 0, "negative_hits": 0}
        self.last_tier = None
        self._lock = threading.Lock()
        self._l1 = OrderedDict()        # key -> (value, expires_at, generation)
        self._flights = {}              # key -> _Flight
        store.subscribe(self._on_publish)

    # -- L1 ----------------------------------------------------------------
    def _l1_get(self, key):
        entry = self._l1.get(key)
        if entry is None:
            return MISSING
        value, expires_at, _ = entry
        if self.clock() >= expires_at:
            del self._l1[key]
            return MISSING
        self._l1.move_to_end(key)
        return value

    def _l1_put(self, key, value, ttl, generation):
        if self.l1_size <= 0 or ttl <= 0:
            return
        self._l1.pop(key, None)
        while len(self._l1) >= self.l1_size:
            self._l1.popitem(last=False)
        self._l1[key] = (value, self.clock() + ttl, generation)

    def _ttl(self, value):
        """L1 lifetime: l1_ttl for a value, never longer than negative_ttl for a miss."""
        return self.l1_ttl if value is not None else min(self.l1_ttl, self.negative_ttl)

    def _on_publish(self, key):
        generation = self.store._generation(key)
        with self._lock:
            entry = self._l1.get(key)
            if entry is not None and entry[2] < generation:
                del self._l1[key]

    def _record(self, tier_hit, value, tier):
        with self._lock:
            self.stats[tier_hit] += 1
            if value is None:
                self.stats["negative_hits"] += 1
        self.last_tier = tier

    # -- public API --------------------------------------------------------
    def get(self, key):
        with self._lock:
            value = self._l1_get(key)
        if value is not MISSING:
            self._record("l1_hits", value, "L1")
            return value

        generation = self.store._generation(key)
        value = self.store.get(key)
        if value is not MISSING:
            with self._lock:
                self._l1_put(key, value, self._ttl(value), generation)
            self._record("l2_hits", value, "L2")
            return value

        return self._load(key)

    def _load(self, key):
        with self._lock:
            flight = self._flights.get(key)
            if flight is None:
                flight = self._flights[key] = _Flight()
                leader = True
            else:
                leader = False
        if not leader:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            self.last_tier = "loader"
            return flight.value

        generation = self.store._generation(key)
        with self._lock:
            self.stats["loads"] += 1
        try:
            value = self.loader(key)
        except BaseException as exc:
            flight.error = exc
            with self._lock:
                self._flights.pop(key, None)
            flight.done.set()
            raise

        ttl = self.l2_ttl if value is not None else self.negative_ttl
        with self.store._lock:          # same lock invalidate/put take to bump the generation
            if self.store._generations.get(key, 0) == generation:
                self.store._store(key, value, ttl, self.store.clock())
                with self._lock:
                    self._l1_put(key, value, self._ttl(value), generation)
        flight.value = value
        flight.done.set()
        with self._lock:
            self._flights.pop(key, None)
        self.last_tier = "loader"
        return value

    def put(self, key, value) -> None:
        with self.store._lock:
            self.store._bump_generation(key)
            self.store._store(key, value, self.l2_ttl, self.store.clock())
            with self._lock:
                self._l1_put(key, value, self._ttl(value), self.store._generations.get(key, 0))
        self.store.publish(key)

    def invalidate(self, key) -> None:
        with self.store._lock:
            self.store._bump_generation(key)
            self.store.delete(key)
        self.store.publish(key)


# ========================================== Part B: an error-bounded learned index
class LearnedIndex:
    def __init__(self, keys, eps=32, buffer_limit=256):
        self.eps = eps
        self.buffer_limit = buffer_limit
        self.keys = sorted(set(keys))       # trained keys, ascending
        self.buffer = []                    # sorted insert buffer
        self.segments = []                  # (first key, first position, slope)
        self.last_probes = 0
        self.retrains = 0
        self._starts = []                   # first key of every segment
        self._build()

    def _build(self):
        keys, eps = self.keys, self.eps
        self.segments = []
        self._starts = []
        i, n = 0, len(keys)
        while i < n:
            k0, p0 = keys[i], i
            low, high = 0.0, math.inf
            j = i + 1
            while j < n:
                dx = keys[j] - k0
                new_low = max(low, (j - eps - p0) / dx)
                new_high = min(high, (j + eps - p0) / dx)
                if new_low > new_high:
                    break
                low, high = new_low, new_high
                j += 1
            slope = 0.0 if j == i + 1 else (low + high) / 2
            self.segments.append((k0, p0, slope))
            self._starts.append(k0)
            i = j

    def predict(self, key) -> int:
        if not self.segments:
            return 0
        s = max(bisect.bisect_right(self._starts, key) - 1, 0)
        k0, p0, slope = self.segments[s]
        return p0 + round(slope * (key - k0))

    def _search(self, key, lo, hi):
        keys = self.keys
        while lo < hi:
            mid = (lo + hi) // 2
            self.last_probes += 1
            if keys[mid] < key:
                lo = mid + 1
            else:
                hi = mid
        self.last_probes += 1
        return lo if lo < len(keys) and keys[lo] == key else None

    def lookup(self, key):
        self.last_probes = 0
        if not self.keys:
            return None
        s = bisect.bisect_right(self._starts, key) - 1
        if s < 0:
            return None
        k0, p0, slope = self.segments[s]
        predicted = p0 + round(slope * (key - k0))
        lo = max(0, predicted - self.eps)
        hi = min(len(self.keys), predicted + self.eps + 1)
        return self._search(key, lo, hi)

    def contains(self, key) -> bool:
        i = bisect.bisect_left(self.keys, key)
        if i < len(self.keys) and self.keys[i] == key:
            return True
        j = bisect.bisect_left(self.buffer, key)
        return j < len(self.buffer) and self.buffer[j] == key

    def insert(self, key) -> None:
        if self.contains(key):
            return
        bisect.insort(self.buffer, key)
        if len(self.buffer) >= self.buffer_limit:
            self.keys = sorted(set(self.keys) | set(self.buffer))
            self.buffer = []
            self.retrains += 1
            self._build()

    def range(self, lo, hi) -> list:
        trained = self.keys[bisect.bisect_left(self.keys, lo):bisect.bisect_left(self.keys, hi)]
        buffered = self.buffer[bisect.bisect_left(self.buffer, lo):
                               bisect.bisect_left(self.buffer, hi)]
        return list(heapq.merge(trained, buffered))

    def __len__(self) -> int:
        return len(self.keys) + len(self.buffer)


# ======================================================== Part C: a simple recommender
def _buyers(interactions):
    buyers = {}
    for user, item in interactions:
        buyers.setdefault(item, set()).add(user)
    return buyers


def item_similarity(interactions, a, b) -> float:
    """Cosine similarity of the sets of users who bought a and b."""
    buyers = _buyers(interactions)
    ba, bb = buyers.get(a), buyers.get(b)
    if not ba or not bb:
        return 0.0
    if a == b:
        return 1.0
    return len(ba & bb) / math.sqrt(len(ba) * len(bb))


def recommend(interactions, user, n=5) -> list:
    """Items the user has not bought, by summed similarity, then filled with popular items."""
    buyers = _buyers(interactions)
    bought = {item for item, users in buyers.items() if user in users}
    scores = {}
    for item, users in buyers.items():
        if item in bought:
            continue
        score = sum(len(users & buyers[i]) / math.sqrt(len(users) * len(buyers[i])) for i in bought)
        if score > 0:
            scores[item] = score
    ranked = sorted(scores, key=lambda item: (-scores[item], item))[:n]
    if len(ranked) < n:
        for item in sorted(buyers, key=lambda item: (-len(buyers[item]), item)):
            if len(ranked) >= n:
                break
            if item not in bought and item not in ranked:
                ranked.append(item)
    return ranked

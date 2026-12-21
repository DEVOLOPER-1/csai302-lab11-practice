# Architecture

The three parts are independent in the code; only the benchmark and the report use more than
one of them. Everything is standard library.

## Repository layout

```
labs/lab11/
  caching.py            course lab module (used by monitoring.py, not by student.py)
  monitoring.py         course lab module: the dashboard helpers benchmark.py imports
  practice/
    student.py          the implementation
    test_student.py     the public contract tests (course file, unmodified)
    test_extra.py       the extra tests
    cases.py            runs the five required cases, prints the numbers in cases_output.txt
    cases_output.txt    saved output of cases.py
    benchmark.py        the provided workload
    lab_demo_output.txt saved output of the course lab's learned_index.py demo
    results.md          the report
    practice_dashboard.html   copied from out/ after running benchmark.py
    STUDENT_TASK.md     the brief
```

The layout mirrors the course repository on purpose: `test_student.py` does
`from student import ...` and `benchmark.py` adds `HERE.parent` to `sys.path` to reach
`monitoring.py`, so the practice folder has to keep that relative position. No file from the
course was edited.

At the root sit the environment files only: `pyproject.toml`, `uv.lock`, `.python-version`,
`.gitignore`, `README.md`, this file.

## Dependency direction

```
benchmark.py ──> student.py
     │
     └─────────> monitoring.py ──> caching.py
cases.py     ──> student.py
test_*.py    ──> student.py
```

`student.py` imports nothing from the repository (the brief forbids importing the lab
modules); its imports are `bisect`, `heapq`, `math`, `threading`, `time`, `collections`.

## Part A: the two-tier cache

Two classes and a loader callback:

```
TieredCache (one per app server)                SharedStore (one per cluster)
┌───────────────────────────────┐               ┌──────────────────────────────┐
│ L1: OrderedDict                │               │ data: OrderedDict            │
│   key -> (value, expires_at,   │   store.get/  │   key -> (value, expires_at) │
│           generation)          │ <───────────> │ generations: key -> int      │
│ flights: key -> _Flight        │   set/delete  │ subscribers: [callback]      │
│ stats, last_tier, _lock        │   publish     │ _lock (RLock)                │
└───────────────┬───────────────┘               └──────────────────────────────┘
                │ loader(key)
                v
          catalogue database
```

**Read path.** `get(key)` checks L1; on a miss it reads `store.get(key)`; on a miss it enters
`_load(key)`.

```
get(key)
  L1 hit?  ──yes──> stats.l1_hits += 1            last_tier = "L1"
     │no
  L2 hit?  ──yes──> install in L1                 last_tier = "L2"
     │no
  flight for key exists? ──yes──> wait on its Event, return its value (or raise its error)
     │no (this thread is the leader)
  generation = store generation of key
  stats.loads += 1 ; value = loader(key)
  install in L2 + L1 only if the generation is unchanged
  release waiters                              last_tier = "loader"
```

**Writes.** Both paths bump the key's generation, drop the L2 entry, install, and publish the
key so every other instance's `_on_publish` drops an L1 entry that is older than the new
generation:

```
invalidate(key):  generation += 1 ; store.delete(key)          ; publish(key)
put(key, value):  generation += 1 ; store.set(key, l2_ttl) ; own L1 ; publish(key)
```

**Why generations.** TTLs alone cannot stop a load that started before a write from
installing the value it read afterwards. The generation is the order between the two events:
the load captures it, `invalidate`/`put` bump it, and the install compares. The comparison and
the install run under the store lock, so an invalidation cannot slip between them. L1 entries
carry the generation they were installed at, which is what lets `put` keep its own L1 copy
while the same publish evicts every other server's copy.

**Locking.** One order everywhere: store lock, then an instance lock. `_load`'s install
holds the store lock and takes its instance lock inside it; `put`/`invalidate` do the same;
`_on_publish` reads the generation and then takes its instance lock. No path takes the store
lock while holding an instance lock, so there is no cycle. The store lock is an `RLock`
because `invalidate` calls `delete` and `_bump_generation` while holding it.

**Single flight.** `_flights` maps a key to a `_Flight` (an `Event`, a value, an error). The
thread that creates it runs the loader; the others wait on the event and return the same
value, or raise the same exception object. The flight is per instance, so different keys load
in parallel but two servers can still load the same key once each.

**Negative entries.** A `None` value from the loader is stored like any other value, with
`negative_ttl` instead of `l2_ttl`/`l1_ttl` (L1 uses `min(l1_ttl, negative_ttl)`). The store
already separates `MISSING` from a stored `None`, so no flag is needed to tell a miss from a
missing value.

**LRU.** `SharedStore._data` is an `OrderedDict`; `get` moves the key to the end, `set`
inserts at the end, and an insert into a full store drops expired entries first, then pops
from the front while it is still full.

## Part B: the learned index

State: `keys` (trained, sorted), `segments` (list of `(first key, first position, slope)`),
`_starts` (the first key of each segment, for `bisect`), `buffer` (sorted inserts).

The build is the shrinking-cone pass: a segment starts at key `k0` at position `p0`; each
later key `k` at position `j` constrains the slope to
`[(j - eps - p0) / (k - k0), (j + eps - p0) / (k - k0)]`. The intersection of those ranges is
the cone. When it becomes empty, the segment closes and the next one starts at that key. Any
slope inside the cone predicts every key of the segment within `eps`, so the midpoint is safe.

```
lookup(key)
  segment = bisect over _starts        (not counted in last_probes)
  p = p0 + round(slope * (key - k0))
  binary search keys[max(0, p-eps) : min(n, p+eps+1)]   last_probes = comparisons made
```

`lookup` only searches the trained keys, so a key that exists only in the buffer returns
`None`; `contains`, `range` and `len` merge the two lists. `insert` appends to the buffer
(ignoring duplicates) and rebuilds everything when the buffer reaches `buffer_limit`.

## Part C: the recommender

`_buyers(interactions)` builds `item -> set of users` once; the sets make a repeated
`(user, item)` pair count once. `item_similarity` intersects the two buyer sets and divides by
`sqrt(|A| * |B|)`. `recommend` scores each item the user has not bought by the sum of its
similarity to the items the user bought, keeps positive scores, sorts by score then name, and
fills the rest from the item list sorted by buyer count then name.

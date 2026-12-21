# Practice 11 results

All numbers below come from the files in this folder: `cases.py` (saved in
`cases_output.txt`), `benchmark.py` (saved in `practice_dashboard.html`), and the two test
suites. Commands are run from the repository root with `uv run python labs/lab11/practice/<file>`.

## Representation choices

- `SharedStore` keeps `key -> (value, expires_at)` in an `OrderedDict`, so the first item is
  the least recently used one. A TTL is stored as an absolute deadline from the injected
  clock (`None` for no expiry); an entry is expired when `clock() >= expires_at`.
- A negative entry is a `None` value: the store and the loader already distinguish "absent"
  (`MISSING`) from "present with value `None`", so no extra flag is needed.
- Each key has a generation counter on the store, bumped by `invalidate` and `put`. A load
  reads the generation when it starts and installs its result only if the generation is
  unchanged. An L1 entry stores the generation it was installed at, so a publish only drops
  the entries that are older than the current generation.
- `LearnedIndex` keeps the trained keys in a plain sorted list and `segments` as
  `(first key, first position, slope)` tuples, plus a parallel list of the first keys for
  `bisect`. The insert buffer is a sorted list.
- The recommender builds `item -> set of buyers` once per call; duplicate `(user, item)`
  pairs collapse in the set.

## Five required cases

| # | Case | Observed |
|---|---|---|
| 1 | Cold `get` on server a, then the same key on server b | `a.get("p1")` → `last_tier = "loader"`, loader calls 1. `b.get("p1")` → `last_tier = "L2"`, loader calls still 1. a stats `{"l1_hits": 0, "l2_hits": 0, "loads": 1, "negative_hits": 0}`, b stats `{"l1_hits": 0, "l2_hits": 1, "loads": 0, "negative_hits": 0}`. b never calls the loader because a's load wrote the value into the shared store with `l2_ttl`, and b's L1 was empty, so b's first check of L2 succeeds. |
| 2 | 32 threads, one missing key, 0.2 s loader | With single flight (one cache, 32 threads): 1 loader call, wall time one loader latency (about 0.2 s). Without single flight (32 caches sharing one store, one per thread): 32 loader calls at the same wall time, because the 32 loads run in parallel. Failing loader: 1 loader call and all 32 callers raise the same `RuntimeError`; the next `get` calls the loader again (loader calls 2). |
| 3 | Stale-fill race | Order: (1) `a.get("p7")` misses L1 and L2 and enters the loader, which reads price 17 and stalls; (2) the database changes to 777 and `b.invalidate("p7")` bumps the generation and deletes the L2 entry; (3) the load finishes and its caller gets price 17. With rule 5: L2 holds nothing for `p7`, and the next `a.get("p7")` returns 777 with `last_tier = "loader"`. Without rule 5: the unconditional install would leave price 17 in L2 for `l2_ttl = 60 s` (checked by writing 17 into the store) and in a's L1 for `l1_ttl = 5 s`. |
| 4 | Missing product looked up 1,000 times | With negative caching: 1 loader call, 999 `negative_hits`. Without (`negative_ttl = 0`): 1,000 loader calls. Product created at t=4 during `negative_ttl = 10`: `get` still returns `None` with 1 loader call; at t=11 it returns `{"id": "new"}` with 2 loader calls and `last_tier = "loader"`. |
| 5 | Learned index, 200,000 keys, two `eps` | sequential: 1 segment at both eps, 5.0 and 8.0 average probes. uniform: 1,035 (eps=8) and 17 (eps=64) segments, 5.2 and 8.0 probes. lognormal: 1,037 and 60 segments, 5.2 and 8.0 probes. Average probes stay at 5.0–8.0 against `log2(200000) = 17.6`; worst observed probes 5/6 at eps=8 and 8/9 at eps=64. |

Case 5 repeats the benchmark's dataset construction (`random.Random(8)`), so its segment
counts match the benchmark table below.

## Part C questions

1. Buyers of `laptop` are `{u1, u2, u3}` and buyers of `mouse` are `{u1, u2, u6}` (the
   repeated `(u2, mouse)` pair counts once). The intersection is `{u1, u2}`, size 2, and
   `sqrt(3 * 3) = 3`, so the similarity is `2/3 = 0.6667`. `item_similarity(SALES, "laptop",
   "mouse")` returns `0.6666666666666666`, the same value.

2. A grocery or pharmacy: milk, bread and soap are bought again and again, so dropping
   everything the user has bought removes the most likely next purchase. For such a shop I
   would not filter on `item in bought`; the user's own items would stay in the candidate
   set and be scored like any other item (optionally weighted by how often or how recently
   the user bought them), and the filter would only apply to durable goods.

3. A user with no purchases has an empty bought set, every similarity sum is 0, and the list
   is filled entirely by the popularity fallback: `recommend(SALES, "newcomer", 3)` returns
   `['laptop', 'mouse', 'case']`. An item nobody has bought is not in the buyer map at all,
   so it is never a candidate, and `item_similarity("laptop", "brand_new")` is 0.0 because
   the new item's buyer set is empty. It cannot be recommended until someone buys it.

4. Cache the list under the key `f"recs:{user}"` in the `TieredCache`, with a loader that
   calls `recommend(interactions, user, n)` and returns the list itself, so an empty list is
   a value and not a negative entry. Invalidate `recs:{user}` whenever that user's
   interactions change: `put` the new list, or `invalidate` the key and let the next visit
   recompute. Invalidate every key when the item-item model is rebuilt, which a version in
   the key (`f"recs:v7:{user}"`) does without a broadcast, and keep `l2_ttl` as a backstop.

5. This is popularity bias (the rich get richer): the fallback shows everyone the same head
   of the catalogue, those items collect more exposure, and the tail never gets shown.
   Reductions: personalize the fallback by scoring popular items against the user's history,
   randomize over a wider set of popular items instead of the strict top-n, damp popularity
   (rank by `buyers ** alpha` with `alpha < 1`), and re-rank for diversity. Catalogue
   coverage, the share of items that appear in any list, is the measurement to watch.

## Benchmark

`uv run python labs/lab11/practice/benchmark.py` writes `out/practice_dashboard.html` (5 s on
this machine); the submitted copy is `practice_dashboard.html` in this folder. The counts are
deterministic; the wall-clock column is not.

### Cache, 40,000 requests on 4 servers (1% writes, 2% missing ids)

| L1 | L1 hits | L2 hits | loader calls | negative hits | stale reads |
|---|---|---|---|---|---|
| off | 0.0% | 71.7% | 11,218 | 74 | 0 |
| 50 entries | 27.5% | 44.2% | 11,217 | 74 | 0 |
| 500 entries | 30.9% | 40.8% | 11,214 | 74 | 0 |

L1 hits come out of L2 hits almost one for one: 27.5 + 44.2 = 71.7 and 30.9 + 40.8 = 71.7,
the L1-off hit rate. An L1 therefore moves work off the shared store but barely reduces
loader calls (11,218 → 11,214): the store holds 2,000 of the 10,000 products and 2% of the
reads ask for ids that do not exist, which is where the loads come from. Ten times the L1
(50 → 500 entries) adds 3.4 points of L1 hits, because the Zipf tail past the hottest few
dozen ids is flat. The 74 negative hits are the missing ids served from the cache after
their first miss. Stale reads are 0 in all three rows: the 1% writes (about 400 invalidations
over the 40,000 reads) never produced a value that differed from the database.

The dashboard's line chart is the L1 = 50 row over time, in windows of 1,000 reads: loader
calls per 100 reads start at 52.0, then 39.0 and 35.1, and from the fifth window on they stay
between 21.5 and 32.1 (mean 27.0). The first windows pay for filling the store; after that
the rate settles, because the store holds 2,000 keys, the L2 TTL is 120 s and 2% of reads are
for ids that do not exist.

### Single flight

| case | loader calls | wall time |
|---|---|---|
| 32 threads, one cold key, 0.2 s loader | 1 | 207 ms |

One load, and the other 31 threads wait on the same flight, so the wall time is one loader
latency rather than 32.

### Learned index versus a B+tree with 64 keys per leaf

| keys | eps | segments | B+tree leaves | avg probes | log2(n) | build |
|---|---|---|---|---|---|---|
| sequential | 8 | 1 | 3,125 | 5.0 | 17.6 | 0.03 s |
| sequential | 64 | 1 | 3,125 | 8.0 | 17.6 | 0.03 s |
| uniform | 8 | 1,035 | 3,125 | 5.2 | 17.6 | 0.08 s |
| uniform | 64 | 17 | 3,125 | 8.0 | 17.6 | 0.08 s |
| lognormal | 8 | 1,037 | 3,125 | 5.2 | 17.6 | 0.07 s |
| lognormal | 64 | 60 | 3,125 | 8.0 | 17.6 | 0.07 s |
| uniform + 5,000 inserts | 32 | 20 | | | | 5 retrains |

`eps` is the knob that trades index size for search work: on lognormal keys, 60 segments at
eps=64 against 1,037 at eps=8, and 8.0 probes against 5.2. Sequential keys need one segment
at both settings, and the segment count never approaches the 3,125 B+tree leaves. The probe
count follows `eps`, not `n`: 5.0–5.2 at eps=8 and 8.0 at eps=64 against 17.6 for binary
search over the 200,000 keys. The window is `2*eps+1` keys, so the bound is
`ceil(log2(2*eps+1)) + 1` (6 at eps=8, 9 at eps=64), and the measured maxima of 5/6 and 8/9
stay under it. Build time is 0.03 s for sequential keys and 0.07–0.08 s for the two random
datasets (wall clock from the submitted dashboard run). The last row is the buffer at work: 5,000 inserts into a
100,000-key index with `buffer_limit = 1,000` cause 5 retrains and leave 20 segments.

## Cache invariants

- **L2 is never stale after an invalidation.** `invalidate` and `put` bump the key's
  generation and delete the L2 entry under the same lock a fill takes to check the
  generation and install. Once either call returns, no in-flight load can install, so every
  value in L2 was written after the last invalidation of that key.
- **L1 is never stale after an invalidation.** An L1 entry carries the generation it was
  installed at; `publish` drops entries whose generation is older than the current one, and
  it runs inside `invalidate`/`put` before they return.
- **How old a value can be.** L1: at most `l1_ttl` (5 s by default), and for a negative
  entry at most `min(l1_ttl, negative_ttl)`. L2: at most `l2_ttl` (60 s), and a negative
  entry at most `negative_ttl` (10 s). An L1 copy can outlive the L2 entry it came from by up
  to `l1_ttl`, so the worst case from a write to the last read of the old value is
  `l2_ttl + l1_ttl`.
- **Errors are never cached.** Nothing is installed for a key whose loader raised, and the
  next `get` calls the loader again.
- **One load per key per instance.** Concurrent callers of the same key wait on one flight;
  different keys load in parallel. The flight table is per instance, so N servers can still
  each load the same cold key once.
- **Eviction cannot produce a stale read.** Dropping an L1 or L2 entry only turns a hit into
  a miss.

## Learned index versus the lab's B+tree

The lab's demo (`labs/lab11/learned_index.py` in the course repository; its output is saved
here as `lab_demo_output.txt`) reports 18.8 comparisons per lookup for
a bulk-loaded B+tree (height 3, 64 keys per leaf) on all four 200,000-key datasets, and 9.1 /
13.4 / 13.8 / 15.7 comparisons for the lab's `PGMIndex` at eps=32 on sequential / uniform /
lognormal / clustered keys. Those counters include the separator search at every level; my
`last_probes` counts only the final search, as the specification asks, so the numbers are
not the same measurement. The structural point is that one slope replaces the top-down
separator search and the remaining search is over `2*eps+1` keys. Size follows the same
trade: the B+tree stores 3,125 separators (49.6 KB at the lab's 16 B per entry), while 60
segments at 24 B per `(key, position, slope)` tuple is 1.4 KB. Like the lab's PGM, the model
is static: the lab measures 5,000 inserts into 100,000 keys (5%) leaving the old model off by
up to 4,996 positions, which is what the insert buffer and retrain in this implementation
address.

## Known simplifications

- Generation counters are kept for every key that is ever invalidated or written and are
  never pruned. A production cache would bound that map.
- An L1 TTL is not clamped to the remaining L2 TTL, so an L1 copy can be served for up to
  `l1_ttl` after the L2 entry expires.
- Every message published on the store is treated as a key by `TieredCache`; there is no way
  to unsubscribe a cache from the store.
- Single flight is per instance, not per key across servers.
- Expired L2 entries are removed on access or by a scan of the store when it is full, so a
  full store costs O(`max_keys`) per `set`.
- The learned index retrains by rebuilding from scratch (a set union plus the cone pass over
  all keys); the buffer is a plain sorted list, so an insert is O(`buffer_limit`).
- `recommend` scores every candidate against every purchased item with set intersections; it
  keeps no top-k neighbour lists and ignores timestamps and purchase counts.
- The two tiers read time from two clocks (`TieredCache.clock` for L1, `SharedStore.clock`
  for L2). The TTL reasoning above assumes they agree, as they do in the tests and the
  benchmark.

## Test evidence

- `uv run python labs/lab11/practice/test_student.py` → `Ran 19 tests`, `OK`.
- `uv run python labs/lab11/practice/test_extra.py` → `Ran 11 tests`, `OK`. It covers LRU eviction order, a
  failing loader that is retried, a stale fill started on one instance and invalidated on
  another, `put` on one server read from another, `put` blocking an in-flight fill, negative
  entry expiry in both tiers, a shared exception in single flight, and learned-index edge
  cases (single key, buffer retrain, duplicate inserts).
- `uv run python labs/lab11/practice/cases.py > labs/lab11/practice/cases_output.txt` → the
  five case rows above.
- `uv run python labs/lab11/practice/benchmark.py` → `out/practice_dashboard.html`, copied to
  `practice_dashboard.html` in this folder.

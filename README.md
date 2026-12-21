# CSAI 302 Lab 11 practice: two-tier cache, learned index, recommender

Three pieces of an online-shop catalogue service, written against the practice brief in
`labs/lab11/practice/STUDENT_TASK.md`:

- a two-tier cache: per-server L1 in front of a shared store (L2) with TTLs, LRU eviction and
  publish/subscribe, plus negative caching, single-flight loads, cross-server invalidation and
  write-through `put`;
- an error-bounded learned index that predicts a key's position with piecewise linear segments
  and keeps an insert buffer that retrains when full;
- an item-to-item recommender with cosine similarity over buyer sets and a popularity fallback.

Only the Python standard library is used. `ARCHITECTURE.md` covers the design (read path,
locking, generations, segment building).

## Layout

`labs/lab11/practice/` holds the deliverables, at the paths the brief uses:

| Path | Content |
|---|---|
| `student.py` | The implementation: `SharedStore`, `TieredCache`, `LearnedIndex`, `item_similarity`, `recommend` |
| `test_student.py` | The public contract tests (19 tests, the course file unmodified) |
| `test_extra.py` | 11 extra tests: LRU order, retry after a failing loader, stale fill across servers, `put` visibility, negative expiry, shared exceptions, index edge cases |
| `results.md` | Case table, Part C answers, benchmark tables, invariants, simplifications, test evidence |
| `practice_dashboard.html` | The dashboard written by `benchmark.py` |
| `cases.py`, `cases_output.txt` | Runs the five required cases; saved output |
| `benchmark.py` | The course workload: cache hit rates, single flight, index segments and probes |
| `lab_demo_output.txt` | Saved output of the course lab's `learned_index.py` demo, quoted in `results.md` |
| `STUDENT_TASK.md` | The brief, including the required cases and report sections |

`labs/lab11/` holds two course modules, `monitoring.py` and `caching.py`, which the provided
`benchmark.py` imports to build the dashboard. `student.py` does not import them.

## Running it

The environment is managed with [uv](https://docs.astral.sh/uv/) (Python 3.13, no third-party
dependencies):

```bash
uv sync
uv run python labs/lab11/practice/test_student.py
uv run python labs/lab11/practice/test_extra.py
uv run python labs/lab11/practice/cases.py
uv run python labs/lab11/practice/benchmark.py     # writes labs/lab11/practice/out/practice_dashboard.html
```

The submitted dashboard is the copy at `labs/lab11/practice/practice_dashboard.html`.

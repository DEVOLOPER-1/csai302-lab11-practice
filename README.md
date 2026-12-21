# CSAI 302 Lab 11 practice: two-tier cache, learned index, recommender

Three pieces of an online-shop catalogue service, written against the practice brief in
`STUDENT_TASK.md`:

- a two-tier cache: per-server L1 in front of a shared store (L2) with TTLs, LRU eviction and
  publish/subscribe, plus negative caching, single-flight loads, cross-server invalidation and
  write-through `put`;
- an error-bounded learned index that predicts a key's position with piecewise linear segments
  and keeps an insert buffer that retrains when full;
- an item-to-item recommender with cosine similarity over buyer sets and a popularity fallback.

Only the Python standard library is used.

## Layout

| Path | Content |
|---|---|
| `student.py` | The implementation: `SharedStore`, `TieredCache`, `LearnedIndex`, `item_similarity`, `recommend` |
| `test_student.py` | The public contract tests (19 tests, unchanged from the course starter) |
| `test_extra.py` | 11 extra tests: LRU order, retry after a failing loader, stale fill across servers, `put` visibility, negative expiry, shared exceptions, index edge cases |
| `cases.py` | Runs the five required cases and prints the observed numbers (`cases_output.txt`) |
| `benchmark.py` | The provided workload: cache hit rates, single flight, index segments and probes |
| `monitoring.py`, `caching.py` | Dashboard helpers imported by `benchmark.py`, copied from the course lab |
| `practice_dashboard.html` | The dashboard written by `benchmark.py` |
| `results.md` | Case table, Part C answers, benchmark tables, invariants, simplifications |
| `STUDENT_TASK.md` | The brief, including the required cases and report sections |

## Running it

The environment is managed with [uv](https://docs.astral.sh/uv/) (Python 3.13, no third-party
dependencies):

```bash
uv sync
uv run python test_student.py
uv run python test_extra.py
uv run python cases.py
uv run python benchmark.py     # writes out/practice_dashboard.html
```

`benchmark.py` writes to `out/`; the submitted dashboard is the copy at the repository root.

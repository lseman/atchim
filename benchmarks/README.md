# Latency benchmarks

Build a baseline before making changes, then compare it with the current build:

```bash
make
python3 benchmarks/compare.py /path/to/baseline/atchim
python3 benchmarks/picker.py /path/to/baseline/atchim
```

Both scripts alternate baseline/candidate order and check returned commands.
`compare.py` measures complete CLI processes against 200,002 initial entries,
with three warm-ups and 30 measured iterations per operation. `picker.py` uses
a controlling pseudo-terminal and 200,001 entries, with two warm-ups and 12
measured iterations. It measures process launch to the initial result footer,
and query/filter keys sent to an already-open picker until their result footer
is rendered. Navigation sends ten Page Up keys and waits for the destination
command to appear. Terminal settling and teardown are outside the timed regions;
startup is also excluded from query, filter, and navigation timings. Database setup is outside all timed regions.

Use `--rows`, `--repetitions`, and `--candidate` to change the workload.
Use `--baseline-order top` for older binaries that put the newest result at the top;
the navigation benchmark sends Page Down to those binaries and Page Up to the
current bottom-first picker.
The picker benchmark needs at least 200 generated rows.

## Local results: 2026-11-27

Baseline: commit `8895624`. Candidate: recent-prefix probe and native substring
matcher. Both use GCC 16.2.1, C++23, and the same CMake Release configuration
(effective `-O3 -DNDEBUG`; Release flags follow the Makefile’s `-O2`).
Warm filesystem cache, one measured process at a time, no CPU affinity.
History uses ordinary command/host text, a rare old target, and large runs of
common prefixes. These are synthetic local measurements, not general guarantees.

| Operation | Before median (min–max), ms | After median (min–max), ms |
| --- | --- | --- |
| Missing suggestion | 0.674 (0.659–1.111) | 0.698 (0.690–1.120) |
| Rare old suggestion | 0.658 (0.635–0.948) | 0.688 (0.652–0.933) |
| Common recent suggestion | 8.533 (8.345–9.757) | 0.726 (0.681–1.118) |
| Common older suggestion | 8.541 (8.342–9.125) | 8.567 (8.392–9.097) |
| History: 5,000 rows | 1.176 (1.158–1.342) | 1.175 (1.166–1.444) |
| Log one command | 0.675 (0.665–0.956) | 0.677 (0.663–0.918) |
| Log with directory and exit status | 0.677 (0.666–1.108) | 0.677 (0.665–0.877) |
| Picker: rare old command | 46.580 (46.076–47.847) | 29.522 (29.053–31.112) |
| Picker: no matches | 47.255 (45.936–48.238) | 30.052 (29.309–31.383) |
| Picker: host filter | 30.181 (28.641–30.934) | 30.310 (29.384–30.841) |

The bounded recent-ID probe avoids sorting a large prefix index range when the
newest match is recent. If it misses, suggestions retain the indexed fallback;
rare/missing prefixes cost about 0.02–0.03 ms more here. Common older prefixes
still require the index-range scan and sort.

The picker folds each query once and searches stored bytes directly, avoiding
lowercase allocations per row. It preserves ASCII case folding, literal
punctuation, Unicode, embedded NULs, and long queries. Inactive scope predicates
are omitted so SQLite can use the existing host index. End-to-end host-filter
timing did not improve measurably in this workload. Logging and history timing
also remain within overlapping ranges.

Raw measurements: [CLI](results/2026-11-27-cli.json) and
[picker](results/2026-11-27-picker.json).

## Earlier indexed-suggestion measurement

The earlier comparison used GCC 16.2.1 with explicit `-O2`, a C++20 baseline and
C++23 candidate, 200,002 initial rows, three warm-ups, and 20 measurements.
Missing suggestions fell from 6.608 to 0.715 ms; rare suggestions fell from
3.740 to 0.659 ms. That gain came from the command index, not C++23 itself.
Those results used an earlier baseline and should not be compared directly
with the Release measurements above.

## Directory and import indexes

Run `python3 benchmarks/indexes.py` for an isolated SQLite comparison with
100,000 history rows, three warm-ups and 15 alternating measurements per schema.
The workload repeats one command and places one in every 1,000 rows in a sparse
directory. Both schemas include the existing host and timestamp indexes.
Results are checked for equality. This measures warm database queries, excluding
process startup, picker rendering, index creation and logging overhead.

On SQLite 3.54.1, directory lookup fell from approximately 1.86 ms to 0.021 ms
(medians). Import duplicate lookup remained approximately 0.003 ms in both
schemas; no import speedup is established by this workload. The new composite
command/host/time index covers import checks and retains command-prefix lookup.
The additional directory index and wider command index cost storage and write
work; existing databases build them once on the next write. Migration tests
verify that duplicate history is preserved and both query plans use the indexes.

Raw measurements: [index queries](results/2026-11-29-indexes.json).

## Picker connection reuse and visible rows: 2026-11-29

Baseline is a binary snapshot of the working tree before this patch, including
its earlier substring matcher, suggestion probe, and directory indexes (not the
older `8895624` baseline). Candidate reuses the worker's read-only connection and
prepared history queries, invalidates schema capabilities after schema changes,
and builds command row nodes only for the visible list window. Both binaries
use GCC 16.2.1 and the same CMake Release configuration (`-O3 -DNDEBUG`).
Measurements use warm filesystem caches, no CPU affinity, alternating binaries,
and one picker at a time.

The ordinary 200,001-row workload uses two warm-ups and 12 measured repetitions.
Startup medians were 505.795 / 505.721 ms, navigation 13.515 / 13.566 ms,
rare search 29.939 / 30.662 ms, missing search 29.855 / 30.484 ms, and host filter
29.832 / 30.626 ms (before / after). All timing ranges overlap; this workload
does not establish a latency improvement.

A second synthetic workload uses 20,001 rows with 64 extra shell arguments per
command, two warm-ups, and eight repetitions:

```bash
python3 benchmarks/picker.py /path/to/baseline/atchim \
  --rows 20000 --command-words 64 --repetitions 8
```

| Operation | Wall median before / after, ms | Whole-process CPU median before / after, ms |
| --- | --- | --- |
| Startup | 516.040 / 511.205 | 15.868 / 5.736 |
| Common search | 28.905 / 30.754 | 21.474 / 6.953 |
| Rare search | 24.366 / 29.731 | 19.679 / 13.533 |
| Missing search | 24.618 / 29.235 | 20.024 / 13.527 |
| Host filter | 25.016 / 30.509 | 11.689 / 5.382 |

CPU time sums child user and system time across the entire picker process,
including startup, rendering, query, and teardown; it is not isolated query CPU.
Argument-heavy common search uses approximately 68% less whole-process CPU.
Wall-clock query latency is worse in this run despite reduced CPU work. Fixed
terminal settling and frame scheduling may affect these short timings; no general
query-latency speedup is established. Startup timings include the synthetic PTY's
terminal handshake. Navigation is skipped for argument-heavy commands because
horizontal clipping can hide the text used to detect the destination row.

Raw measurements: [ordinary commands](results/2026-11-29-picker-reuse.json) and
[argument-heavy commands](results/2026-11-29-picker-reuse-heavy.json).
Regression checks cover scrolling across the visible window, resizing with
details, changing query text with reused statements, external writes followed by
refresh, and schema migration while the picker remains open.

## Optional fuzzy index: 2026-11-29

Fuzzy mode builds a picker-local index of distinct command text. Each command
retains its latest invocation and count per directory/host pair. ASCII-folded
text and byte-presence masks are computed once. Queries filter scope, reject
impossible character sets, score exact/prefix/substring/subsequence matches,
and use frequency/recency for ties. Only the best 200 hits are sorted.
The matcher is a small UTF-8-aware greedy subsequence matcher; it does not
implement Atuin's Frizbee engine or claim equivalent ranking quality.
Literal mode keeps the existing SQL path and remains the default.

Run the search-only benchmark on Linux:

```bash
python3 benchmarks/search.py
python3 benchmarks/search.py --unique 200000
```

Each workload contains 200,001 history rows. The repeated-command workload has
20,001 distinct commands, and the unique workload has 200,001. Both use one rare
old command and a missing query, with output equality checked between the SQL
scan and index. These two queries intentionally yield the same results under
literal and fuzzy matching; their speedups do not establish equivalence or a
speedup for arbitrary fuzzy searches. SQL uses the previous native substring
callback rather than SQLite's allocating `lower()` implementation.

The driver compiles with GCC 16.2.1, C++23, `-O3 -DNDEBUG`, uses one thread and
warm filesystem caches with no CPU affinity, and performs three independent
process runs. Each run builds one index, then alternates SQL/index order for
three warm-ups and 30 repetitions per query. Database setup, index loading,
process startup, and rendering are excluded from query timing. Peak RSS is the
whole search-benchmark process high-water mark, including transient build maps;
it is not incremental or retained index memory.

| Distinct commands | Index load median (range), ms | Peak RSS range, MiB | Rare-query median SQL / index, ms | Missing-query median SQL / index, ms |
| --- | --- | --- | --- | --- |
| 20,001 | 57.3 (57.1–63.2) | 23.0–23.1 | 8.803 / 0.153 | 8.651 / 0.152 |
| 200,001 | 231.1 (231.0–233.8) | 157.0–157.9 | 9.317 / 2.366 | 9.283 / 2.377 |

The index pays a startup and memory cost and rebuilds after external writes or
an explicit Ctrl-R refresh. A common query that lets SQL stop after 200 recent
rows can be cheaper than fuzzy ranking across all distinct commands. Fuzzy mode
is therefore opt-in, not an unconditional performance upgrade.

Raw measurements include every run's median/min/max:
[repeated commands](results/2026-11-29-search-index-repeated.json) and
[unique commands](results/2026-11-29-search-index-unique.json).

For the terminal comparison, the baseline is the working-tree binary immediately
before the index change (including connection reuse and visible-row rendering).
The candidate enables fuzzy mode on 200,001 distinct commands:

```bash
python3 benchmarks/picker.py /path/to/baseline/atchim \
  --candidate-search-mode fuzzy --repetitions 8
```

Both binaries use the same GCC/CMake Release configuration. Two warm-ups and
eight alternating measurements per operation validate the returned command.
This measures literal SQL against optional fuzzy mode on fixtures with the same
expected results, not two implementations of identical search semantics.

| Operation | Before / after median wall time, ms |
| --- | --- |
| Startup to first results | 510.863 / 508.083 |
| Navigation | 13.473 / 13.558 |
| Common search | 30.651 / 30.757 |
| Rare search | 30.469 / 30.577 |
| Missing search | 30.466 / 30.136 |
| Host filter | 30.428 / 30.394 |

Interactive query/navigation ranges overlap: no end-to-end latency improvement
is established. Startup wall time includes the PTY terminal handshake, which can
hide index-loading work. For the startup operation, whole-process CPU rises from
4.099 to 290.388 ms and median peak RSS from 7,194 to 166,594 KiB. This is why the
search-only gains should not be advertised as faster picker startup or lower
resource usage. Memory is sampled from Linux `/proc/<pid>/status` before exit,
including the index loader's high-water mark.

Raw [terminal measurements](results/2026-11-29-search-index-picker.json) include
all ranges, CPU medians, and peak RSS medians. `make test` also runs direct index
checks for top-k order, frequency/recency ranking, canceled searches and loads,
large context sets, host matching, UTF-8 boundaries, and deletion, plus PTY
checks for fuzzy mode selection, exact recall, deduplication, filters, external
writes, and refresh.

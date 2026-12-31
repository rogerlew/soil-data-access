# Large tabular requests on PostgreSQL and pgrust

**PostgreSQL/PostGIS remains the sole supported database stack.** pgrust handled heavy component
requests well. The size of its advantage varied with the query plan. At the
4,096-key limit, it cleared the 20% median improvement target in one of five
families with one client, and two of five with four or eight clients. The
criterion was four of five at every concurrency.

Both stacks completed **1,440 timed requests each** with no errors or body
hash differences. Each also rejected 4,097 keys with HTTP 422 and served the
next valid request. pgrust had the lower median in 42 of 45 comparisons.
Small differences may reflect run-to-run variation. The trial checks the
two engines against each other. It does not establish source correctness,
generated-soil parity, cold-start latency, sustained capacity or durability.

## Results at 4,096 keys and eight clients

PG denotes PostgreSQL 17.12 with PostGIS 3.7.0. The beta is pgrust 0.4-beta
build 20911cc. Latencies are milliseconds. Rows are means across eight lists.

| Workload | Rows | PG p50 | Beta p50 | PG p95 | Beta p95 | PG req/s | Beta req/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Components | 15,675 | 1,032 | 677 | 1,366 | 1,078 | 6.26 | 9.69 |
| Horizons | 13,033 | 292 | 270 | 404 | 375 | 22.72 | 24.74 |
| Fragments | 6,957 | 178 | 167 | 215 | 200 | 40.32 | 43.84 |
| Textures | 8,472 | 192 | 194 | 249 | 201 | 36.67 | 40.23 |
| Restrictions | 1,238 | 185 | 53 | 243 | 64 | 34.95 | 135.27 |
| STATSGO2 components | 44,240 | 1,549 | 1,012 | 2,067 | 1,507 | 4.27 | 6.27 |

**Batch size.** The combined-source component median grew from 33 to
268 ms on PostgreSQL and from 20 to 226 ms on pgrust as one client went
from 100 to 4,096 keys. At 4,096 keys the mean response was 3.87 MiB.
STATSGO2 components averaged 9.77 MiB at the same key count. Their single-client
median went from 130 to 396 ms on PostgreSQL and 144 to 304 ms on pgrust
between 1,024 and 4,096 keys.

![Median latency by key count for six workloads. The engines track closely for horizons, fragments and textures. The largest absolute gap is on STATSGO2 components at 4,096 keys.](large-request-latency.svg)

**Concurrency.** Four clients reached nearly all the observed component
throughput. Going to eight raised combined-source component throughput by
less than 2% on each engine and nearly doubled median latency. With four
clients, STATSGO2 component p95 was 1.19 s on PostgreSQL and 0.81 s on
pgrust. At eight, PostgreSQL narrowly missed the two-second p95 target on
this workload alone. All individual requests finished within five seconds.
Four concurrent large component fetches are a useful starting point for
client tests. Other families continued to gain throughput at eight clients.

![Throughput by concurrency. Component curves flatten after four clients. The largest gap occurs on restrictions at eight clients.](large-request-throughput.svg)

## Resources and plans

The [full results by workload](../artifacts/assessment/large-requests.csv)
and [raw receipt](../artifacts/assessment/large-requests.json) cover one
warm run on December 21, 2026 UTC. Both stacks used the same API image
from revision `7626a9a11e67bd94ecb81c6fdee92150e231c618` on a shared
dual Xeon E5-2697 v2 host with 48 logical CPUs and about 126 GiB RAM.
The October 2026 SSURGO and October 2016 STATSGO2 snapshot contained
22,073,263 serving rows. The [transactional loads](../artifacts/assessment/large-request-imports.log)
ran concurrently and took 6m 10s on PostgreSQL and 11m 37s on pgrust.
Treat these single load times as observations under contention.

Across timed blocks the database containers consumed 246.9 CPU seconds
on PostgreSQL and 164.3 on pgrust. Their API containers used 77.8 and
77.2 CPU seconds respectively. Maximum sampled end-of-block database
memory was 6,160 and 6,863 MiB including tmpfs. No measured block showed
a change in container block I/O counters.

The [sample plans](../artifacts/assessment/large-request-plans.json)
come from a separate probe after timing. The probe prepared the catalog SQL
under the serving role in a read-only repeatable-read transaction. It ran
`EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON)` for the pinned release
and the first key list of each size and family. The receipt retains plan nodes, counts, buffer counters
and timings. This samples possible plans outside the HTTP requests.

At 4,096 keys both engines used lookup indexes for horizons, fragments and
textures. For restrictions, PostgreSQL switched from the index at 2,048
keys to a parallel sequential scan. pgrust kept the index. For the component
join, PostgreSQL scanned both tables at 4,096 keys while pgrust still used
`component_lookup`. These two families also showed the largest throughput gaps.

## PostgreSQL follow-up

**PostgreSQL plan selection affected throughput.** In the
[follow-up](../artifacts/assessment/large-request-pg-serial.json), disabling
parallel query moved the sampled PostgreSQL plans back to the component and
restriction indexes. At eight clients this reversed the result for
combined-source component throughput.

| 4,096 keys, eight clients | Default PG req/s | PG without parallel query req/s | Beta req/s |
| --- | ---: | ---: | ---: |
| Components | 6.26 | 11.15 | 9.69 |
| STATSGO2 components | 4.27 | 5.92 | 6.27 |
| Restrictions | 34.95 | 107.07 | 135.27 |

The follow-up target was a 20% throughput gain at eight clients with no
more than a 10% single-client median regression. Only restrictions met
both conditions. Single-client component medians rose from 268 to 315 ms
on the combined sample and from 396 to 534 ms on STATSGO2. A blanket change
would penalize those callers. For the current API, the next useful test is
a mixed workload with the actual distribution of batch sizes and concurrency.

This was a separate PostgreSQL-only run after the paired test. The test
used `max_parallel_workers_per_gather=0` on the serving role and repeated
the three 4,096-key workloads at one, four and eight clients. It used the
same eight lists, one warmup each and four timed blocks, with the original
body hashes as references. All 288 timed requests
matched. The role setting was reset and both test stacks removed. Host load
and cache state may have changed between the baseline and follow-up.

## Study design

The two isolated Compose projects used the same API image, indexes, heap
tables, eight request slots and timeout settings. Each database received
a four-CPU quota, 24 GiB of memory and a 16 GiB tmpfs data directory.
The API listened on loopback. The study verified the staged SQL digest
against the [national import receipt](../artifacts/national/import-prepared.json)
before loading.

Each query family used eight lists of distinct parent keys sampled without
replacement within each list. The sampler used Python's `random.Random`
with seed 20261221 and the import's source order. Components used map unit
keys, horizons and restrictions used component keys, and fragments and
textures used horizon keys. Lists included parents with no matching children.
Each list supplied nested prefixes of 1, 100, 512, 1,024, 2,048 and 4,096
keys. A separate STATSGO2 component sample tested 1,024, 2,048 and 4,096
keys. Every 4,096-key case ran with one, four and eight clients.

Each engine received one warmup per list followed by four blocks of eight
requests per condition, alternating which engine went first. Both engines
received identical form bodies from the [query catalog](../contracts/runtime-query-catalog.json).
Checks covered status, release, profile, columns and SHA-256 of the complete
JSON body. Latency ran from request initiation through receipt of the last
byte, excluding hashing and JSON parsing. Throughput included scheduling
and digest checks. The receipt includes end-of-block memory, CPU time
deltas and changes in block I/O counters. The p95 and p99 values use
nearest rank. With 32 observations, p99 is the maximum.

## Decision criteria set before timing

The study required matching bodies and zero errors on admitted requests.
The latency targets were p95 under two seconds and every request under
five seconds. Further consideration of pgrust required at least a 20%
median improvement for four of five combined-source families at 4,096 keys
and no p95 regression over 10% there, at each concurrency.

## Archive scope

The project retained the report, charts, measurements and sampled plans.
The experimental Compose overlays and benchmark runner were removed after
the study. The raw receipt preserves their original checksums and the
database image identifiers as historical provenance.

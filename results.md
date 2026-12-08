# Results

Run 2026-12-08T16:07:06+00:00 → 2026-12-08T16:18:38+00:00, 7 repetitions, subjects interleaved and rotated per repetition. Single WSL2 host, no CPU pinning, no isolation from other load; medians of N interleaved repetitions. Indicative, not a controlled study.

Subject commits: `ts` 1050d65, `go` 73aed9f, `roc` 85e7409, `rust` d02b79b.

## Headline (median)

| scenario | unit | ts | go | roc | rust |
|---|---|---:|---:|---:|---:|
| Startup: spawn → initialize response | ms | 221 | 6.94 | 6.10 | 4.97 |
| Settled RSS, process tree, 2 s after websocket auth | MiB | 132.9 | 24.5 | 13.2 | 11.5 |
| Idle CPU (utime+stime) over 10 s | ms/s | 4.998 | 0.000 | 2.998 | 0.000 |
| Idle CPU (schedstat, ns-precision) over 10 s | ms/s | 1.906 | 0.000 | 2.976 | 0.000 |
| Connect + backfill of K=50: initialize response → 50th notification | ms | 111 | 166 | 65.5 | 110 |
| Post → notification latency (median of 100 per run) | ms | 0.21 | 1.45 | 26.4 | 0.36 |
| Half-dead recovery: outage → first post delivered (ping 500 ms) | ms | 1647 | 2003 | 1718 | 2006 |
| tools/call post → REST received by fake (median of 50 per run) | ms | 0.55 | 0.36 | 26.2 | 0.40 |
| Delivery size | MB | 175.7 (runtime+deps+src) | 36.3 (24.9 stripped) | 6.7 (5.8 stripped) | 12.4 (12.4 stripped) |

## Startup: spawn → initialize response

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 221 | 211 | 374 | 7 |  |
| go | 6.94 | 6.56 | 7.40 | 7 |  |
| roc | 6.10 | 5.03 | 6.53 | 7 |  |
| rust | 4.97 | 4.59 | 5.52 | 7 |  |

## Settled RSS, process tree, 2 s after websocket auth

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 132.9 | 130.1 | 142.8 | 7 |  |
| go | 24.5 | 24.3 | 24.7 | 7 |  |
| roc | 13.2 | 13.2 | 13.2 | 7 |  |
| rust | 11.5 | 11.3 | 11.6 | 7 |  |

## Idle CPU (utime+stime) over 10 s

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 4.998 | 3.998 | 5.998 | 7 |  |
| go | 0.000 | 0.000 | 0.000 | 7 |  |
| roc | 2.998 | 1.999 | 3.998 | 7 |  |
| rust | 0.000 | 0.000 | 0.000 | 7 |  |

## Idle CPU (schedstat, ns-precision) over 10 s

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 1.906 | 1.269 | 4.535 | 7 |  |
| go | 0.000 | 0.000 | 0.000 | 7 |  |
| roc | 2.976 | 2.868 | 3.302 | 7 |  |
| rust | 0.000 | 0.000 | 0.000 | 7 |  |

## Delivery size

| subject | what | bytes | MB |
|---|---|---:|---:|
| ts | bun runtime binary | 100520304 | 100.5 |
| ts | node_modules (fresh `bun install --frozen-lockfile`) | 75096074 | 75.1 |
| ts | source (.ts, non-test) | 82396 | 0.082 |
| ts | **total runtime+deps+src** | 175698774 | 175.7 |
| go | binary as built | 36329019 | 36.3 |
| go | binary, `strip`ped | 24941504 | 24.9 |
| roc | binary as built | 6691160 | 6.7 |
| roc | binary, `strip`ped | 5829368 | 5.8 |
| rust | binary as built | 12361296 | 12.4 |
| rust | binary, `strip`ped | 12361288 | 12.4 |

TS is not a single binary: its figure is the bun runtime plus installed dependencies plus source — an apples-to-oranges runtime+code figure, not comparable to a static binary.

## Connect + backfill of K=50: initialize response → 50th notification

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 111 | 98.5 | 134 | 7 |  |
| go | 166 | 157 | 175 | 7 |  |
| roc | 65.5 | 57.3 | 80.4 | 7 |  |
| rust | 110 | 107 | 123 | 7 |  |

## Post → notification latency (median of 100 per run)

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 0.21 | 0.20 | 0.23 | 7 |  |
| go | 1.45 | 1.40 | 1.59 | 7 |  |
| roc | 26.4 | 26.3 | 26.6 | 7 |  |
| rust | 0.36 | 0.33 | 0.39 | 7 |  |

## Half-dead recovery: outage → first post delivered (ping 500 ms)

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 1647 | 1632 | 2123 | 7 |  |
| go | 2003 | 1994 | 2007 | 7 |  |
| roc | 1718 | 1714 | 1720 | 7 |  |
| rust | 2006 | 1999 | 2017 | 7 |  |

## tools/call post → REST received by fake (median of 50 per run)

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 0.55 | 0.53 | 0.58 | 7 |  |
| go | 0.36 | 0.33 | 0.40 | 7 |  |
| roc | 26.2 | 26.1 | 26.2 | 7 |  |
| rust | 0.40 | 0.39 | 0.42 | 7 |  |


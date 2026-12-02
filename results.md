# Results

Run 2026-12-02T20:20:12+00:00 → 2026-12-02T20:28:46+00:00, 7 repetitions, subjects interleaved and rotated per repetition. Single WSL2 host, no CPU pinning, no isolation from other load; medians of N interleaved repetitions. Indicative, not a controlled study.

Subject commits: `ts` d3f9f0b, `go` 73aed9f, `roc` 85e7409.

## Headline (median)

| scenario | unit | ts | go | roc |
|---|---|---:|---:|---:|
| Startup: spawn → initialize response | ms | 207 | 6.48 | 4.17 |
| Settled RSS, process tree, 2 s after websocket auth | MiB | 132.4 | 24.6 | 13.2 |
| Idle CPU (utime+stime) over 10 s | ms/s | 3.999 | 0.000 | 1.999 |
| Idle CPU (schedstat, ns-precision) over 10 s | ms/s | 1.598 | 0.000 | 2.166 |
| Connect + backfill of K=50: initialize response → 50th notification | ms | 103 | 158 | 58.5 |
| Post → notification latency (median of 100 per run) | ms | 0.19 | 1.40 | 26.3 |
| Half-dead recovery: outage → first post delivered (ping 500 ms) | ms | 1714 | 2003 | 1706 |
| tools/call post → REST received by fake (median of 50 per run) | ms | 0.51 | 0.35 | 26.2 |
| Delivery size | MB | 175.7 (runtime+deps+src) | 36.3 (24.9 stripped) | 6.7 (5.8 stripped) |

### Observations and caveats

- **No subject failed any scenario.** 7/7 repetitions passed everywhere. Backfill order was oldest→newest in every run, and all 3 outage posts were delivered in order after every recovery.
- **Roc's ~26 ms latency and tool round-trip** come from its design, not from the harness. basic-cli has no threads or select, so `src/main.roc` runs a single poll loop that waits up to `poll_ms = 25` on stdin and then on the socket. That puts a floor of about one poll period on any event→action path. The spread across 7 runs was 26.2–26.3 ms.
- **Recovery** is dominated by protocol timers: half-dead detection on the next unanswered 500 ms ping, then each implementation's reconnect delay. Go re-authenticated about 300 ms later than TS and Roc (≈1.95 s vs ≈1.65 s after the blackhole). The numbers are consistent across runs, but a different ping interval would shift all three.
- **Idle CPU** uses 100 Hz tick accounting (utime+stime, the brief's metric), so it only resolves 1 ms/s over 10 s. The schedstat row is ns-precise but sums only the threads alive at both ends of the window. The two disagree for TS (≈4 vs ≈1.6 ms/s). Treat both as "a few ms/s at most". Go read exactly 0 on both counters: at the default 30 s ping interval, no ping fell inside most windows and its runtime parks fully.
- **Startup for TS** includes bun loading the MCP SDK + Sentry modules (Sentry is not initialised without a DSN).
- **The TS repo moved** (a new commit on `tsnet-auth-2026-12-02`) between the seed and this run. The commit actually built is recorded per subject in `results/env.json`. Only the default stdio path was exercised.
- Single WSL2 host (Ryzen 9 7950X, 32 threads), no CPU pinning, other desktop load present (loadavg is recorded per run). The fake and the client are Python on the same host, which adds the same overhead to every subject's latency figures.

## Startup: spawn → initialize response

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 207 | 205 | 210 | 7 |  |
| go | 6.48 | 6.12 | 6.71 | 7 |  |
| roc | 4.17 | 3.36 | 6.13 | 7 |  |

## Settled RSS, process tree, 2 s after websocket auth

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 132.4 | 129.5 | 133.4 | 7 |  |
| go | 24.6 | 24.3 | 24.7 | 7 |  |
| roc | 13.2 | 13.2 | 13.2 | 7 |  |

## Idle CPU (utime+stime) over 10 s

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 3.999 | 3.996 | 4.999 | 7 |  |
| go | 0.000 | 0.000 | 0.000 | 7 |  |
| roc | 1.999 | 0.999 | 2.997 | 7 |  |

## Idle CPU (schedstat, ns-precision) over 10 s

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 1.598 | 1.444 | 3.038 | 7 |  |
| go | 0.000 | 0.000 | 0.000 | 7 |  |
| roc | 2.166 | 2.084 | 2.490 | 7 |  |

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

TS is not a single binary: its figure is the bun runtime plus installed dependencies plus source — an apples-to-oranges runtime+code figure, not comparable to a static binary.

## Connect + backfill of K=50: initialize response → 50th notification

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 103 | 99.9 | 136 | 7 |  |
| go | 158 | 153 | 172 | 7 |  |
| roc | 58.5 | 57.0 | 67.7 | 7 |  |

## Post → notification latency (median of 100 per run)

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 0.19 | 0.18 | 0.19 | 7 |  |
| go | 1.40 | 1.39 | 1.42 | 7 |  |
| roc | 26.3 | 26.3 | 26.3 | 7 |  |

## Half-dead recovery: outage → first post delivered (ping 500 ms)

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 1714 | 1655 | 1731 | 7 |  |
| go | 2003 | 1989 | 2015 | 7 |  |
| roc | 1706 | 1695 | 1710 | 7 |  |

## tools/call post → REST received by fake (median of 50 per run)

| subject | median | min | max | n ok | failures |
|---|---:|---:|---:|---:|---|
| ts | 0.51 | 0.48 | 0.56 | 7 |  |
| go | 0.35 | 0.31 | 0.39 | 7 |  |
| roc | 26.2 | 26.1 | 26.3 | 7 |  |


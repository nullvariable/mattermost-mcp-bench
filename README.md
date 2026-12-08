# mattermost-mcp-bench

A reproducible benchmark harness for the four implementations of janus's `mattermost-channel` MCP server — the [TypeScript reference](https://github.com/nullvariable/janus), [Go port](https://github.com/nullvariable/mattermost-mcp-go), [Roc port](https://github.com/nullvariable/mattermost-mcp-roc), and [Rust port](https://github.com/nullvariable/mattermost-mcp-rust) — driven through identical scripted workloads against a local fake Mattermost.

The spec is [docs/BRIEF.md](docs/BRIEF.md). Full tables: [results.md](results.md). Raw samples: `results/results-<date>.json`; environment: `results/env.json`.

> **These are indicative numbers.** They come from one WSL2 host with no CPU pinning and no isolation from other load: medians of 7 interleaved repetitions. This is not a controlled study.

## Results

Medians of 7 interleaved repetitions, run 2026-12-02. Subjects: `ts` d3f9f0b, `go` 73aed9f, `roc` 85e7409. Min/max for every scenario are in [results.md](results.md).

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

#### Observations and caveats

- **No subject failed any scenario.** 7/7 repetitions passed everywhere. Backfill order was oldest→newest in every run, and all 3 outage posts were delivered in order after every recovery.
- **Roc's ~26 ms latency and tool round-trip** come from its design, not from the harness. basic-cli has no threads or select, so `src/main.roc` runs a single poll loop that waits up to `poll_ms = 25` on stdin and then on the socket. That puts a floor of about one poll period on any event→action path. The spread across 7 runs was 26.2–26.3 ms.
- **Recovery** is dominated by protocol timers: half-dead detection on the next unanswered 500 ms ping, then each implementation's reconnect delay. Go re-authenticated about 300 ms later than TS and Roc (≈1.95 s vs ≈1.65 s after the blackhole). The numbers are consistent across runs, but a different ping interval would shift all three.
- **Idle CPU** uses 100 Hz tick accounting (utime+stime, the brief's metric), so it only resolves 1 ms/s over 10 s. The schedstat row is ns-precise but sums only the threads alive at both ends of the window. The two disagree for TS (≈4 vs ≈1.6 ms/s). Treat both as "a few ms/s at most". Go read exactly 0 on both counters: at the default 30 s ping interval, no ping fell inside most windows and its runtime parks fully.
- **Startup for TS** includes bun loading the MCP SDK + Sentry modules (Sentry is not initialised without a DSN).
- **The TS repo moved** (a new commit on `tsnet-auth-2026-12-02`) between the seed and this run. The commit actually built is recorded per subject in `results/env.json`. Only the default stdio path was exercised.
- Single WSL2 host (Ryzen 9 7950X, 32 threads), no CPU pinning, other desktop load present (loadavg is recorded per run). The fake and the client are Python on the same host, which adds the same overhead to every subject's latency figures.


## Methodology

**Subjects.** Each is built fresh at the start of every run. The subject repos are only read, never written:

| id | build | run |
|----|-------|-----|
| `ts` | copy the non-test `*.ts` + `package.json` + `bun.lock` to a temp dir, `bun install --frozen-lockfile` | `bun <tmp>/server.ts` |
| `go` | `go build -o <tmp>/mattermost-mcp ./cmd/mattermost-mcp` | the binary |
| `roc` | `roc build src/main.roc --output=<tmp>/mattermost-mcp-roc` (default `--opt=speed`) | the binary |
| `rust` | `cargo build --release --target-dir <tmp>/rust-target` (registry cache reused from the repo's `.cargo-home`) | the binary |

**Default path only.** All four get the same environment and nothing else: `PATH`, `HOME=<state dir>`, `MATTERMOST_URL=http://127.0.0.1:<port>`, `MATTERMOST_BOT_TOKEN=benchmark-token`, `MATTERMOST_CHANNEL_ID=benchchannel000000000000aa`, and `MATTERMOST_STATE_DIR=<fresh temp dir per run>`. The harness asserts that no `MATTERMOST_TSNET_*` variable is set. The ping interval stays at its default (30000 ms) except in the recovery scenario, which sets `MATTERMOST_PING_INTERVAL_MS=500`.

**Isolation.** Each scenario run starts its own fake Mattermost on an ephemeral port, its own state dir and one subject process. Nothing runs concurrently. The cross-process dedupe dir `/tmp/mm-channel-dedup-<channel>` is deleted before and after every run, and post ids carry a per-run random tag.

**Interleaving.** Each repetition runs every scenario across all subjects before moving on. The subject order rotates per repetition (`ts,go,roc,rust` → `go,roc,rust,ts` → …) so that drift on the host spreads across subjects.

**Fake Mattermost** (`bench/fake_mattermost.py`) is adapted from `mattermost-mcp-roc/tests/e2e.py`. It serves the REST endpoints the servers call and an RFC 6455 websocket that speaks the Mattermost event protocol, answers `ping` actions and rejects unmasked client frames. The benchmark additions are perf_counter timestamps on every REST arrival and websocket send, `per_page` support on channel history, and a `blackhole()` switch that makes the current socket half-dead.

**Clock.** `time.perf_counter()` in a single Python process. A stdout reader thread timestamps each JSON-RPC line from the subject as it arrives.

| # | scenario | measurement |
|---|----------|-------------|
| 1 | startup | spawn (`Popen`) → `initialize` response line on stdout. `initialize` is written right after spawn. |
| 2 | settled RSS | sum of `VmRSS` over the process tree (Roc: binary + its `cat` stdin child; TS: `bun`) 2 s after the websocket authenticated. |
| 3 | idle CPU | Δ(utime+stime) over the whole tree across a 10 s idle window, in ms of CPU per s. At `CLK_TCK`=100 that only resolves 1 ms/s, so the same window is also reported from `/proc/<pid>/task/*/schedstat` (ns precision). Scenarios 1–3 share one spawn per repetition. |
| 4 | delivery size | Go/Roc: binary bytes as built, plus a `strip`ped copy. TS: bun runtime binary + `node_modules` + non-test `.ts` sources. That is a runtime+code figure, not comparable to a single static binary. Deterministic, so it is measured once per run. |
| 5 | connect + backfill | 50 posts pre-seeded in channel history and a `last-seen` state file older than all of them, both before spawn. Measured from the `initialize` response to the 50th `notifications/claude/channel`. Order must match oldest→newest exactly, or the run fails. |
| 6 | post → notification | after one unmeasured warm-up post: 100 sequential live `posted` frames. Each sample runs from the fake's `sendall` to the matching notification line on stdout. Per-run value = median of 100. |
| 7 | half-dead recovery | ping 500 ms, a warm-up post, then 2 s healthy. Then the socket is black-holed: no close frame, no pongs, no events. 3 posts go into REST history during the outage. Measured from blackhole → first outage post delivered (via reconnect + backfill). Reconnects are served normally. |
| 8 | tool round-trip | 50 sequential `tools/call` `post`. Each sample runs from the stdin write to the fake's arrival timestamp for `POST /api/v4/posts`. Per-run value = median of 50. |

Each table reports median / min / max of the per-repetition values. Every raw sample is in the JSON: all 100 latencies and 50 tool RTTs per run, plus side figures such as websocket-auth time, p90 and process names. A failed run is recorded with its error and the subject's stderr tail, never dropped.

## Re-running

```sh
python3 bench/run.py --subjects ts,go,roc,rust --repeats 7 --out results/
# subsets:
python3 bench/run.py --subjects go,roc --repeats 3 --scenarios startup,rss,idle_cpu,latency
```

Requires bun, go, roc, cargo and rustc on `PATH`, plus the four subject repos checked out next to this one (`../janus-public`, `../mattermost-mcp-go`, `../mattermost-mcp-roc`, `../mattermost-mcp-rust`). Python 3 stdlib only. A full 7-repetition run takes about 13 minutes.

MIT license. See [LICENSE](LICENSE).

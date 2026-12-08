# Benchmark harness brief

Build and RUN a benchmark harness that drives the three mattermost-channel MCP
implementations through identical scripted workloads against a local fake
Mattermost, and records honest results.

## Subjects (their repos are READ-ONLY — build from them, never modify them)

| id | implementation | how to build / run |
|----|----------------|--------------------|
| `ts` | TypeScript reference, bun 1.3.12 | `bun /home/nullvariable/projects/janus-public/mattermost-channel/server.ts` (repo currently on branch tsnet-auth-2026-12-02 — fine; benchmarks exercise the default stdio path only) |
| `go` | Go port, go 1.26.1 | `go build -o <tmp>/mattermost-mcp ./cmd/mattermost-mcp` in /home/nullvariable/projects/mattermost-mcp-go |
| `roc` | Roc port, roc 0.1.0 | `roc build src/main.roc --output <tmp>/mattermost-mcp-roc` in /home/nullvariable/projects/mattermost-mcp-roc |
| `rust` | Rust port, rustc 1.95 | `cargo build --release --target-dir <tmp>/rust-target` in /home/nullvariable/projects/mattermost-mcp-rust |

All four speak the same MCP stdio protocol (JSON-RPC per line on stdin/stdout)
and the same Mattermost wire protocol. One harness adapter serves all four —
only the spawn command differs.

## Prior art to adapt (READ-ONLY, attribution comments required)

- `/home/nullvariable/projects/mattermost-mcp-roc/tests/e2e.py` — a stdlib-only
  Python fake Mattermost (REST endpoints + RFC 6455 websocket server that
  speaks the Mattermost event protocol and rejects unmasked client frames) AND
  an MCP stdio client driving the real binary. This is the single best starting
  point: extend it into the harness rather than rewriting.
- `/home/nullvariable/projects/janus-public/mattermost-channel/mattermost.test.ts`
  — the fake-Mattermost shape the reference itself tests against.
- `/home/nullvariable/projects/mattermost-mcp-roc/tests/measure.py` — prior
  single-run measurement script (spawn→initialize, RSS, idle CPU) to supersede.

## Scope: DEFAULT PATH ONLY

No `MATTERMOST_TSNET_*` variables anywhere — the Tailscale-auth feature is
explicitly out of scope. The same env config for all three subjects per run:
`MATTERMOST_URL=http://127.0.0.1:<port>`, `MATTERMOST_BOT_TOKEN=benchmark-token`,
`MATTERMOST_CHANNEL_ID=<fixed id>`, `MATTERMOST_STATE_DIR=<fresh temp dir per
repetition>`. Ping interval: default (30000) for steady-state scenarios, an
explicit low value (500) only for the recovery scenario. Each subject runs
ALONE against its own fake Mattermost instance — never concurrently.

## Scenarios (each: default 7 repetitions, subjects interleaved per repetition to spread bias; report median / min / max and keep every raw sample)

1. **Startup** — spawn → MCP `initialize` response (stdio), milliseconds.
2. **Settled RSS** — sum of VmRSS across the process tree (Roc spawns a `cat`
   child for stdin; TS is bun+server) after 2 s idle, MiB.
3. **Idle CPU** — utime+stime delta across a 10 s idle window, ms/s.
4. **Delivery size** — Go and Roc: built binary bytes (report Roc both as-built
   and stripped if trivially available; Go as-built). TS: bun runtime +
   `node_modules` + source bytes, labeled clearly as an honest apples-to-oranges
   runtime+code figure, not a single binary.
5. **Connect + backfill** — pre-seed the channel with K=50 posts BEFORE the
   subject starts; measure initialize→last backfilled notification delivered,
   verifying oldest→newest order, milliseconds.
6. **Post→notification latency** — 100 sequential live `posted` websocket
   events; per-post latency = fake-server send → `notifications/claude/channel`
   frame observed on stdio. Median of the 100.
7. **Half-dead recovery** — ping interval 500: after a healthy period, silently
   kill the websocket server-side (no close frame) and stop answering pings;
   drop posts into the channel during the outage; recovery = first post
   delivered after the outage. Measure outage→first-delivery, ms.
8. **Tool round-trip** — `tools/call` `post` → REST received by the fake, median
   of 50.

## Environment honesty (required, recorded in results/env.json)

Host, kernel, CPU model, load at run time, bun/go/roc versions, subject commit
hashes (`git -C <repo> rev-parse --short HEAD`), scenario config, timestamps.
State plainly: single WSL2 host, no CPU pinning, medians of N interleaved runs —
indicative, not a controlled study.

## Deliverables

- `bench/run.py` — CLI: `--subjects ts,go,roc --repeats N --scenarios ... --out results/`, builds subjects, runs scenarios, writes JSON + markdown.
- `bench/fake_mattermost.py` — the adapted fake (attributed).
- `results/results-<date>.json` — every raw sample + medians.
- `results.md` — a markdown results table per scenario with the headline comparison.
- `README.md` — updated with methodology, how to re-run, and the results tables once real.
- A printed summary of the headline numbers with REAL output from your run.

## Rules

- Work ONLY in this repo (/home/nullvariable/projects/mattermost-mcp-bench). The three subject repos and /home/nullvariable/projects/janus are read-only.
- No secrets, no personal hosts — placeholder values only.
- Run the full harness yourself and report the actual numbers it produced, not intentions. If a subject fails a scenario, record the failure honestly in the results rather than skipping it silently.
- Commit as you go on main with meaningful messages. Do NOT push.

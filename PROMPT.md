You are building and running a benchmark harness for the three mattermost-channel MCP implementations (TypeScript reference, Go port, Roc port), in this repo (/home/nullvariable/projects/mattermost-mcp-bench). Your full spec is docs/BRIEF.md — read it completely first, then read the prior art it points at, especially /home/nullvariable/projects/mattermost-mcp-roc/tests/e2e.py (a stdlib Python fake Mattermost + MCP stdio client driving the real Roc binary — extend it rather than rewriting; attribution comments required).

Key points:
- Default path only: NO MATTERMOST_TSNET_* env anywhere; identical env config for all three subjects; one subject at a time against its own fake Mattermost.
- Eight scenarios (startup, settled RSS process-tree, idle CPU, delivery size, connect+backfill with K=50 pre-seeded posts, post→notification latency over 100 live events, half-dead recovery with ping interval 500, tools/call round-trip), default 7 repetitions each, subjects interleaved per repetition, median/min/max plus every raw sample kept.
- Build each subject fresh from its repo (read-only!) — bun for TS (the repo is on its tsnet branch; benchmarks hit only the default stdio path), go build for Go, roc build for Roc.
- Deliverables: bench/run.py + bench/fake_mattermost.py + results JSON + results.md tables + README methodology, and a printed summary of the REAL headline numbers from your run.
- Environment honesty: results/env.json records host, kernel, CPU, load, all toolchain versions, subject commit hashes, config, timestamps. State plainly that this is a single WSL2 host, no pinning, indicative medians.
- Work only in this repo. No secrets or personal hosts. Run everything yourself; report real output — if a subject fails a scenario, record the failure honestly instead of skipping it.
- Commit as you go on main; do NOT push.

Finish with a printed summary: the headline table (real numbers), any subject that failed a scenario and why, and honest caveats.

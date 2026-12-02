# mattermost-mcp-bench

A fair, reproducible benchmark harness for the three implementations of janus's `mattermost-channel` MCP server — the [TypeScript reference](https://github.com/nullvariable/janus), [Go port](https://github.com/nullvariable/mattermost-mcp-go), and [Roc port](https://github.com/nullvariable/mattermost-mcp-roc) — driven through identical scripted workloads against a local fake Mattermost.

**Status: in progress.** The spec lives in [docs/BRIEF.md](docs/BRIEF.md); results land in `results/`.

The three servers earned the same behaviors independently (websocket keepalive, reconnect backoff, ordered backfill, cross-process dedupe), so they benchmark the same contract. Measures: startup latency, settled RSS, idle CPU, delivery size, connect+backfill throughput, post→notification latency, half-dead recovery time, and tool-call round-trip. Single-host medians with full environment disclosure — not a vendor benchmark, an honest one-machine comparison.

MIT license. See [LICENSE](LICENSE).

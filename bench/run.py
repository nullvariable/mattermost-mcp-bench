#!/usr/bin/env python3
"""Benchmark harness for the four mattermost-channel MCP servers (ts, go, roc, rust).

Builds each subject fresh from its (read-only) repo into a temp dir, then runs
each scenario against a private fake Mattermost, one subject at a time, with
subjects interleaved (and rotated) per repetition. Writes every raw sample plus
median/min/max to results/results-<date>.json, results/env.json and
results.md.

The MCP stdio client (`Subject`) and the process-tree RSS/CPU helpers are
adapted from mattermost-mcp-roc/tests/e2e.py (`Server`) and
mattermost-mcp-roc/tests/measure.py (`tree`, `rss_kb`, `cpu_ticks`)
(https://github.com/nullvariable/mattermost-mcp-roc, MIT).

Stdlib only. Usage:
  python3 bench/run.py --subjects ts,go,roc,rust --repeats 7 --out results/
"""

import argparse
import datetime as dt
import json
import os
import platform
import queue
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_mattermost import BOT_ID, FakeMM, mk_post  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PROJECTS = os.path.dirname(REPO)

SUBJECT_REPOS = {
    "ts": os.path.join(PROJECTS, "janus-public"),
    "go": os.path.join(PROJECTS, "mattermost-mcp-go"),
    "roc": os.path.join(PROJECTS, "mattermost-mcp-roc"),
    "rust": os.path.join(PROJECTS, "mattermost-mcp-rust"),
}
TS_DIR = os.path.join(SUBJECT_REPOS["ts"], "mattermost-channel")

TOKEN = "benchmark-token"
CHANNEL = "benchchannel000000000000aa"  # fixed, 26 chars like a real Mattermost id
NOTIFY = "notifications/claude/channel"

CONFIG = {
    "channel_id": CHANNEL,
    "bot_token": TOKEN,
    "settle_s": 2.0,
    "idle_cpu_window_s": 10.0,
    "backfill_k": 50,
    "latency_posts": 100,
    "recovery_ping_interval_ms": 500,
    "recovery_healthy_s": 2.0,
    "recovery_outage_posts": 3,
    "tool_calls": 50,
    "default_ping_interval_ms": 30000,
}

ALL_SCENARIOS = ["startup", "rss", "idle_cpu", "size", "backfill", "latency", "recovery", "tool_rtt"]
# startup/rss/idle_cpu are taken from the same spawn (one process per repetition).
SCENARIO_META = {
    "startup": ("Startup: spawn → initialize response", "ms"),
    "rss": ("Settled RSS, process tree, 2 s after websocket auth", "MiB"),
    "idle_cpu": ("Idle CPU (utime+stime) over 10 s", "ms/s"),
    "idle_cpu_sched": ("Idle CPU (schedstat, ns-precision) over 10 s", "ms/s"),
    "size": ("Delivery size", "MB"),
    "backfill": ("Connect + backfill of K=50: initialize response → 50th notification", "ms"),
    "latency": ("Post → notification latency (median of 100 per run)", "ms"),
    "recovery": ("Half-dead recovery: outage → first post delivered (ping 500 ms)", "ms"),
    "tool_rtt": ("tools/call post → REST received by fake (median of 50 per run)", "ms"),
}


# ---------------------------------------------------------------------------
# process helpers (from measure.py)

def tree(pid):
    pids = [pid]
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open(f"/proc/{p}/stat") as f:
                    if int(f.read().rsplit(")", 1)[1].split()[1]) == pid:
                        pids += tree(int(p))
            except (OSError, ValueError, IndexError):
                pass
    return pids


def rss_kb(pid):
    with open(f"/proc/{pid}/status") as f:
        return next(int(l.split()[1]) for l in f if l.startswith("VmRSS:"))


def cpu_ticks(pid):
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def sched_ns(pid):
    """On-CPU time in ns summed over all threads (/proc/<pid>/task/*/schedstat, field 1)."""
    total = 0
    for t in os.listdir(f"/proc/{pid}/task"):
        try:
            with open(f"/proc/{pid}/task/{t}/schedstat") as f:
                total += int(f.read().split()[0])
        except (OSError, ValueError, IndexError):
            pass
    return total


def comm(pid):
    with open(f"/proc/{pid}/comm") as f:
        return f.read().strip()


# ---------------------------------------------------------------------------
# MCP stdio client (adapted from e2e.py `Server`)

class Subject:
    """One subject process, driven over stdio; every stdout frame is timestamped on arrival."""

    def __init__(self, cmd, mm, state_dir, extra_env=None, cwd=None):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": state_dir,
            "MATTERMOST_URL": mm.url,
            "MATTERMOST_BOT_TOKEN": TOKEN,
            "MATTERMOST_CHANNEL_ID": mm.channel,
            "MATTERMOST_STATE_DIR": state_dir,
        }
        env.update(extra_env or {})
        assert not any(k.startswith("MATTERMOST_TSNET_") for k in env)  # default path only
        self.env = env
        self.t_spawn = time.perf_counter()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=env, cwd=cwd, start_new_session=True)
        self.out = queue.Queue()
        self.err_lines = []
        self.bad_stdout = []
        self.next_id = 1
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            t = time.perf_counter()
            try:
                self.out.put((t, json.loads(line)))
            except ValueError:
                self.bad_stdout.append(line[:200].decode(errors="replace"))

    def _pump_err(self):
        for line in self.proc.stderr:
            self.err_lines.append(line.decode(errors="replace").rstrip())

    def send(self, obj):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()

    def next_message(self, timeout):
        try:
            return self.out.get(timeout=max(timeout, 0.001))
        except queue.Empty:
            return None

    def request(self, method, params=None, timeout=15, on_other=None):
        """Send a request; return (t_response, response). Other frames go to on_other(t, msg)."""
        rid = self.next_id
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            m = self.next_message(deadline - time.perf_counter())
            if m is None:
                continue
            t, obj = m
            if obj.get("id") == rid and "method" not in obj:
                return t, obj
            if on_other:
                on_other(t, obj)
        raise RuntimeError(f"no response to {method} within {timeout}s")

    def init(self, on_other=None):
        t, res = self.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                             "clientInfo": {"name": "mm-bench", "version": "0"}}, on_other=on_other)
        if "result" not in res:
            raise RuntimeError(f"initialize failed: {res}")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return t, res

    def wait_notification(self, timeout, pred=lambda p: True):
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            m = self.next_message(deadline - time.perf_counter())
            if m and m[1].get("method") == NOTIFY and pred(m[1]["params"]):
                return m[0], m[1]["params"]
        return None

    def pids(self):
        return tree(self.proc.pid)

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)  # also reaps children (Roc's `cat`)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def wait_until(pred, timeout=10.0, step=0.002):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if pred():
            return True
        time.sleep(step)
    return pred()


def write_last_seen(state, create_at, post_id):
    with open(os.path.join(state, f"last-seen-{CHANNEL}.json"), "w") as f:
        json.dump({"create_at": create_at, "post_id": post_id}, f)


# ---------------------------------------------------------------------------
# builds

def run_cmd(cmd, cwd=None):
    t = time.perf_counter()
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({r.returncode}):\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return time.perf_counter() - t


def dir_bytes(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            p = os.path.join(root, f)
            if not os.path.islink(p):
                total += os.path.getsize(p)
    return total


def stripped_size(binary, workdir):
    out = os.path.join(workdir, os.path.basename(binary) + ".stripped")
    shutil.copy(binary, out)
    subprocess.run(["strip", out], check=True)
    return os.path.getsize(out)


def build(subject, workdir):
    """Build one subject into workdir, recording the commit it was built from."""
    commit = sh(["git", "-C", SUBJECT_REPOS[subject], "rev-parse", "--short", "HEAD"])
    b = _build(subject, workdir)
    b["commit"] = commit
    return b


def _build(subject, workdir):
    """Returns {cmd, cwd, build_s, size}."""
    if subject == "go":
        out = os.path.join(workdir, "mattermost-mcp")
        secs = run_cmd(["go", "build", "-o", out, "./cmd/mattermost-mcp"], cwd=SUBJECT_REPOS["go"])
        size = {"binary_bytes": os.path.getsize(out), "stripped_bytes": stripped_size(out, workdir)}
        return {"cmd": [out], "cwd": None, "build_s": secs, "size": size}
    if subject == "roc":
        out = os.path.join(workdir, "mattermost-mcp-roc")
        secs = run_cmd(["roc", "build", "src/main.roc", f"--output={out}"], cwd=SUBJECT_REPOS["roc"])
        size = {"binary_bytes": os.path.getsize(out), "stripped_bytes": stripped_size(out, workdir)}
        return {"cmd": [out], "cwd": None, "build_s": secs, "size": size}
    if subject == "rust":
        # Fresh target dir so the build is self-contained; reuse the repo's
        # CARGO_HOME (registry cache) when present to avoid re-downloads.
        target = os.path.join(workdir, "rust-target")
        out = os.path.join(target, "release", "mattermost-mcp")
        env = dict(os.environ)
        env["CARGO_HOME"] = os.path.join(SUBJECT_REPOS["rust"], ".cargo-home")
        t = time.perf_counter()
        r = subprocess.run(["cargo", "build", "--release", "--target-dir", target],
                           cwd=SUBJECT_REPOS["rust"], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"cargo build failed ({r.returncode}):\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
        secs = time.perf_counter() - t
        size = {"binary_bytes": os.path.getsize(out), "stripped_bytes": stripped_size(out, workdir)}
        return {"cmd": [out], "cwd": None, "build_s": secs, "size": size}
    if subject == "ts":
        # Copy the sources + lockfile out of the read-only repo and install fresh.
        d = os.path.join(workdir, "ts")
        os.makedirs(d)
        sources = [f for f in os.listdir(TS_DIR) if f.endswith(".ts") and not f.endswith(".test.ts")]
        for f in sources + ["package.json", "bun.lock"]:
            shutil.copy(os.path.join(TS_DIR, f), d)
        secs = run_cmd(["bun", "install", "--frozen-lockfile"], cwd=d)
        bun = os.path.realpath(shutil.which("bun"))
        size = {
            "bun_runtime_bytes": os.path.getsize(bun),
            "node_modules_bytes": dir_bytes(os.path.join(d, "node_modules")),
            "source_bytes": sum(os.path.getsize(os.path.join(d, f)) for f in sources),
            "source_files": sorted(sources),
        }
        size["total_bytes"] = size["bun_runtime_bytes"] + size["node_modules_bytes"] + size["source_bytes"]
        return {"cmd": [bun, os.path.join(d, "server.ts")], "cwd": d, "build_s": secs, "size": size}
    raise ValueError(subject)


# ---------------------------------------------------------------------------
# scenarios — each gets (subject_build, rep) and a fresh fake + state dir

class Ctx:
    def __init__(self, sb):
        self.sb = sb
        self.mm = FakeMM(CHANNEL)
        self.state = tempfile.mkdtemp(prefix="mm-bench-state-")
        self.subjects = []
        self.tag = uuid.uuid4().hex[:8]  # unique post ids per run (dedup markers are per post id)
        shutil.rmtree(f"/tmp/mm-channel-dedup-{CHANNEL}", ignore_errors=True)

    def start(self, extra_env=None):
        s = Subject(self.sb["cmd"], self.mm, self.state, extra_env, cwd=self.sb["cwd"])
        self.subjects.append(s)
        return s

    def stderr_tail(self, n=12):
        return [l for s in self.subjects for l in s.err_lines[-n:]]

    def close(self):
        for s in self.subjects:
            s.close()
        self.mm.stop()
        shutil.rmtree(self.state, ignore_errors=True)
        shutil.rmtree(f"/tmp/mm-channel-dedup-{CHANNEL}", ignore_errors=True)


def wait_connected(ctx, timeout=10):
    if not wait_until(lambda: ctx.mm.healthy_authed_sockets() >= 1, timeout=timeout):
        raise RuntimeError("websocket never authenticated")


def warmup(ctx, s, now_ms):
    """One unmeasured live post so the subject is past its connect-time backfill."""
    pid = f"warm-{ctx.tag}"
    ctx.mm.send_posted(mk_post(pid, now_ms, CHANNEL))
    if s.wait_notification(10, lambda p: p["meta"]["post_id"] == pid) is None:
        raise RuntimeError("warm-up post was never delivered")


def sc_startup_rss_cpu(ctx):
    """startup, rss, idle_cpu from one spawn (adapted from measure.py)."""
    s = ctx.start()
    t_init, _ = s.init()
    startup_ms = (t_init - s.t_spawn) * 1000
    wait_connected(ctx)
    t_auth = ctx.mm.sockets[0]["authed_at"]
    time.sleep(CONFIG["settle_s"])
    pids = s.pids()
    names = [comm(p) for p in pids]
    rss = sum(rss_kb(p) for p in pids) / 1024
    c0 = sum(cpu_ticks(p) for p in pids)
    n0 = sum(sched_ns(p) for p in pids)
    w0 = time.perf_counter()
    time.sleep(CONFIG["idle_cpu_window_s"])
    pids1 = s.pids()
    c1 = sum(cpu_ticks(p) for p in pids1)
    n1 = sum(sched_ns(p) for p in pids1)
    window = time.perf_counter() - w0
    hz = os.sysconf("SC_CLK_TCK")
    cpu = (c1 - c0) / hz * 1000 / window
    if s.proc.poll() is not None:
        raise RuntimeError(f"process exited during idle window ({s.proc.returncode})")
    return {
        "startup": {"value": startup_ms, "ws_auth_after_spawn_ms": (t_auth - s.t_spawn) * 1000},
        "rss": {"value": rss, "processes": names},
        "idle_cpu": {"value": cpu, "schedstat_ms_per_s": (n1 - n0) / 1e6 / window, "ticks": c1 - c0, "clk_tck": hz, "window_s": window, "processes": [comm(p) for p in pids1]},
    }


def sc_backfill(ctx):
    k = CONFIG["backfill_k"]
    base = int(time.time() * 1000) - 600_000
    ids = [f"bf{i:03d}-{ctx.tag}" for i in range(k)]
    for i, pid in enumerate(ids):
        ctx.mm.add_history(mk_post(pid, base + 1000 * (i + 1), CHANNEL, user_id=f"user{i % 5}"))
    write_last_seen(ctx.state, base, f"seen-{ctx.tag}")  # older than all K, not in history
    got = []
    s = ctx.start()
    t_init, _ = s.init(on_other=lambda t, m: got.append((t, m["params"]["meta"]["post_id"])) if m.get("method") == NOTIFY else None)
    deadline = time.perf_counter() + 20
    while len(got) < k and time.perf_counter() < deadline:
        r = s.wait_notification(deadline - time.perf_counter())
        if r:
            got.append((r[0], r[1]["meta"]["post_id"]))
    order = [p for _, p in got]
    if len(got) < k:
        raise RuntimeError(f"only {len(got)}/{k} backfilled notifications in 20 s")
    if order[:k] != ids:
        raise RuntimeError(f"backfill out of order or wrong posts: first mismatch at "
                           f"{next(i for i, (a, b) in enumerate(zip(order, ids)) if a != b)}")
    t_last = got[k - 1][0]
    return {"backfill": {"value": (t_last - t_init) * 1000, "spawn_to_last_ms": (t_last - s.t_spawn) * 1000,
                         "first_after_init_ms": (got[0][0] - t_init) * 1000, "order_ok": True, "count": len(got)}}


def sc_latency(ctx):
    s = ctx.start()
    s.init()
    wait_connected(ctx)
    now = int(time.time() * 1000)
    warmup(ctx, s, now)
    samples = []
    for i in range(CONFIG["latency_posts"]):
        pid = f"lat{i:03d}-{ctx.tag}"
        t_send = ctx.mm.send_posted(mk_post(pid, now + 1 + i, CHANNEL, message=f"live {i}"))
        if t_send is None:
            raise RuntimeError(f"no live socket at post {i}")
        r = s.wait_notification(5, lambda p: p["meta"]["post_id"] == pid)
        if r is None:
            raise RuntimeError(f"post {i} not delivered within 5 s")
        samples.append((r[0] - t_send) * 1000)
    return {"latency": {"value": statistics.median(samples), "p90": quantile(samples, 0.9),
                        "min": min(samples), "max": max(samples), "samples": samples}}


def sc_recovery(ctx):
    now = int(time.time() * 1000)
    write_last_seen(ctx.state, now - 1000, f"seen-{ctx.tag}")
    s = ctx.start({"MATTERMOST_PING_INTERVAL_MS": str(CONFIG["recovery_ping_interval_ms"])})
    s.init()
    wait_connected(ctx)
    warmup(ctx, s, now)
    time.sleep(CONFIG["recovery_healthy_s"])  # healthy period: pings answered
    conns_before = ctx.mm.ws_connections
    t_out = ctx.mm.blackhole()
    ids = [f"out{i}-{ctx.tag}" for i in range(CONFIG["recovery_outage_posts"])]
    for i, pid in enumerate(ids):
        ctx.mm.add_history(mk_post(pid, now + 10 + i, CHANNEL, message=f"during outage {i}"))
    r = s.wait_notification(20, lambda p: p["meta"]["post_id"] in ids)
    if r is None:
        raise RuntimeError(f"no outage post delivered within 20 s (ws connections: {ctx.mm.ws_connections})")
    rest = []
    while len(rest) < len(ids) - 1:
        m = s.wait_notification(3, lambda p: p["meta"]["post_id"] in ids)
        if m is None:
            break
        rest.append(m[1]["meta"]["post_id"])
    reconnect = next((x["authed_at"] for x in ctx.mm.sockets[conns_before:] if x["authed_at"]), None)
    return {"recovery": {"value": (r[0] - t_out) * 1000, "first_post": r[1]["meta"]["post_id"],
                         "reauth_after_outage_ms": (reconnect - t_out) * 1000 if reconnect else None,
                         "outage_posts_delivered": 1 + len(rest), "outage_posts": len(ids),
                         "order_ok": [r[1]["meta"]["post_id"]] + rest == ids[:1 + len(rest)]}}


def sc_tool_rtt(ctx):
    s = ctx.start()
    s.init()
    wait_connected(ctx)
    samples = []
    for i in range(CONFIG["tool_calls"]):
        before = len(ctx.mm.wait_post_requests(0, 0))
        t_send = time.perf_counter()
        _, res = s.request("tools/call", {"name": "post", "arguments": {"text": f"bench {i}"}})
        if res.get("result", {}).get("isError") or "error" in res:
            raise RuntimeError(f"tools/call post failed: {res}")
        reqs = ctx.mm.wait_post_requests(before + 1, 5)
        if len(reqs) <= before:
            raise RuntimeError(f"call {i}: no REST post seen")
        samples.append((reqs[before][0] - t_send) * 1000)
    return {"tool_rtt": {"value": statistics.median(samples), "p90": quantile(samples, 0.9),
                         "min": min(samples), "max": max(samples), "samples": samples}}


RUNNERS = [
    (("startup", "rss", "idle_cpu"), sc_startup_rss_cpu),
    (("backfill",), sc_backfill),
    (("latency",), sc_latency),
    (("recovery",), sc_recovery),
    (("tool_rtt",), sc_tool_rtt),
]


# ---------------------------------------------------------------------------
# stats, env, output

def quantile(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def summarize(values):
    if not values:
        return None
    return {"median": statistics.median(values), "min": min(values), "max": max(values), "n": len(values)}


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None


def loadavg():
    with open("/proc/loadavg") as f:
        return f.read().split()[:3]


def collect_env(subjects):
    cpu = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), None)
    mem = next((l.split(":", 1)[1].strip() for l in open("/proc/meminfo") if l.startswith("MemTotal")), None)
    return {
        "host": {"hostname_placeholder": "bench-host", "platform": platform.platform(), "kernel": platform.release(),
                 "wsl2": "microsoft" in platform.release().lower(), "cpu_model": cpu, "cpu_count": os.cpu_count(),
                 "mem_total": mem},
        "toolchains": {"python": platform.python_version(), "bun": sh(["bun", "--version"]),
                       "go": sh(["go", "version"]), "roc": sh(["roc", "version"]),
                       "rustc": sh(["rustc", "--version"]), "cargo": sh(["cargo", "--version"])},
        "subjects": {s: {"repo": os.path.basename(SUBJECT_REPOS[s]),
                         "commit": sh(["git", "-C", SUBJECT_REPOS[s], "rev-parse", "--short", "HEAD"]),
                         "branch": sh(["git", "-C", SUBJECT_REPOS[s], "rev-parse", "--abbrev-ref", "HEAD"])}
                     for s in subjects},
        "bench_commit": sh(["git", "-C", REPO, "rev-parse", "--short", "HEAD"]),
        "config": CONFIG,
        "caveat": ("Single WSL2 host, no CPU pinning, no isolation from other load; medians of N interleaved "
                   "repetitions. Indicative, not a controlled study."),
    }


def fmt(v, unit):
    if v is None:
        return "—"
    if unit == "MiB":
        return f"{v:.1f}"
    if unit == "ms/s":
        return f"{v:.3f}"
    return f"{v:.2f}" if v < 10 else f"{v:.1f}" if v < 100 else f"{v:.0f}"


def render_md(res):
    subs = res["subjects"]
    out = ["# Results", "",
           f"Run {res['started']} → {res['finished']}, {res['repeats']} repetitions, subjects interleaved and rotated "
           "per repetition. " + res["env"]["caveat"], "",
           "Subject commits: " + ", ".join(f"`{s}` {res['env']['subjects'][s]['commit']}" for s in subs) + ".", ""]
    # headline
    out += ["## Headline (median)", "", "| scenario | unit | " + " | ".join(subs) + " |",
            "|---|---|" + "---:|" * len(subs)]
    for sc in res["scenarios"]:
        if sc == "size":
            continue
        title, unit = SCENARIO_META[sc]
        cells = []
        for s in subs:
            st = res["summary"][sc][s]
            fails = res["failures"][sc][s]
            cell = fmt(st["median"], unit) if st else "FAILED"
            if fails:
                cell += f" ({fails}/{res['repeats']} failed)"
            cells.append(cell)
        out.append(f"| {title} | {unit} | " + " | ".join(cells) + " |")
    if "size" in res["scenarios"]:
        cells = []
        for s in subs:
            z = res["builds"][s]["size"]
            cells.append(f"{z['total_bytes'] / 1e6:.1f} (runtime+deps+src)" if s == "ts"
                         else f"{z['binary_bytes'] / 1e6:.1f} ({z['stripped_bytes'] / 1e6:.1f} stripped)")
        out.append("| Delivery size | MB | " + " | ".join(cells) + " |")
    out.append("")
    # per scenario
    for sc in res["scenarios"]:
        title, unit = SCENARIO_META[sc]
        out += [f"## {title}", ""]
        if sc == "size":
            out += ["| subject | what | bytes | MB |", "|---|---|---:|---:|"]
            for s in subs:
                z = res["builds"][s]["size"]
                if s == "ts":
                    out += [f"| ts | bun runtime binary | {z['bun_runtime_bytes']} | {z['bun_runtime_bytes'] / 1e6:.1f} |",
                            f"| ts | node_modules (fresh `bun install --frozen-lockfile`) | {z['node_modules_bytes']} | {z['node_modules_bytes'] / 1e6:.1f} |",
                            f"| ts | source (.ts, non-test) | {z['source_bytes']} | {z['source_bytes'] / 1e6:.3f} |",
                            f"| ts | **total runtime+deps+src** | {z['total_bytes']} | {z['total_bytes'] / 1e6:.1f} |"]
                else:
                    out += [f"| {s} | binary as built | {z['binary_bytes']} | {z['binary_bytes'] / 1e6:.1f} |",
                            f"| {s} | binary, `strip`ped | {z['stripped_bytes']} | {z['stripped_bytes'] / 1e6:.1f} |"]
            out += ["", "TS is not a single binary: its figure is the bun runtime plus installed dependencies plus "
                    "source — an apples-to-oranges runtime+code figure, not comparable to a static binary.", ""]
            continue
        out += ["| subject | median | min | max | n ok | failures |", "|---|---:|---:|---:|---:|---|"]
        for s in subs:
            st = res["summary"][sc][s]
            errs = sorted({r["error"] for r in res["runs"] if r["subject"] == s and sc in r["scenarios"] and r.get("error")})
            e = "; ".join(errs) if errs else ""
            if st:
                out.append(f"| {s} | {fmt(st['median'], unit)} | {fmt(st['min'], unit)} | {fmt(st['max'], unit)} | {st['n']} | {e} |")
            else:
                out.append(f"| {s} | FAILED | | | 0 | {e} |")
        out.append("")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--subjects", default="ts,go,roc,rust")
    ap.add_argument("--repeats", type=int, default=7)
    ap.add_argument("--scenarios", default=",".join(ALL_SCENARIOS))
    ap.add_argument("--out", default=os.path.join(REPO, "results"))
    ap.add_argument("--md", default=os.path.join(REPO, "results.md"))
    args = ap.parse_args()
    subjects = args.subjects.split(",")
    scenarios = [s for s in ALL_SCENARIOS if s in args.scenarios.split(",")]
    os.makedirs(args.out, exist_ok=True)
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    env = collect_env(subjects)
    env["timestamps"] = {"started": started}
    env["load_at_start"] = loadavg()

    workdir = tempfile.mkdtemp(prefix="mm-bench-build-")
    builds = {}
    for s in subjects:
        print(f"building {s} ...", flush=True)
        builds[s] = build(s, workdir)
        print(f"  {s}: {builds[s]['build_s']:.1f}s → {' '.join(builds[s]['cmd'])}", flush=True)
    env["builds"] = {s: {"build_s": b["build_s"], "size": b["size"], "commit": b["commit"]} for s, b in builds.items()}
    for s, b in builds.items():
        env["subjects"][s]["commit"] = b["commit"]  # the commit actually built

    runs = []
    for rep in range(args.repeats):
        order = subjects[rep % len(subjects):] + subjects[:rep % len(subjects)]
        print(f"repetition {rep + 1}/{args.repeats} (order {','.join(order)}), load {' '.join(loadavg())}", flush=True)
        for names, fn in RUNNERS:
            wanted = [n for n in names if n in scenarios]
            if not wanted:
                continue
            for s in order:
                ctx = Ctx(builds[s])
                rec = {"subject": s, "rep": rep, "scenarios": wanted, "load": loadavg(),
                       "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
                try:
                    rec["data"] = fn(ctx)
                    msg = ", ".join(f"{n}={fmt(rec['data'][n]['value'], SCENARIO_META[n][1])}{SCENARIO_META[n][1]}" for n in wanted)
                except Exception as e:  # noqa: BLE001 — failures are recorded, not hidden
                    rec["error"] = f"{type(e).__name__}: {e}"
                    msg = "FAILED " + rec["error"]
                rec["stderr_tail"] = ctx.stderr_tail()
                ctx.close()
                runs.append(rec)
                print(f"  {s:>3} {'+'.join(wanted)}: {msg}", flush=True)

    finished = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    env["timestamps"]["finished"] = finished
    env["load_at_end"] = loadavg()
    for r in runs:
        if "idle_cpu" in r["scenarios"]:
            r["scenarios"].append("idle_cpu_sched")
            if "data" in r:
                r["data"]["idle_cpu_sched"] = {"value": r["data"]["idle_cpu"]["schedstat_ms_per_s"]}
    if "idle_cpu" in scenarios:
        scenarios.insert(scenarios.index("idle_cpu") + 1, "idle_cpu_sched")
    summary, failures = {}, {}
    for sc in scenarios:
        if sc == "size":
            continue
        summary[sc], failures[sc] = {}, {}
        for s in subjects:
            rs = [r for r in runs if r["subject"] == s and sc in r["scenarios"]]
            summary[sc][s] = summarize([r["data"][sc]["value"] for r in rs if "data" in r])
            failures[sc][s] = sum(1 for r in rs if "error" in r)
    res = {"started": started, "finished": finished, "repeats": args.repeats, "subjects": subjects,
           "scenarios": scenarios, "units": {k: v[1] for k, v in SCENARIO_META.items()},
           "builds": env["builds"], "summary": summary, "failures": failures, "runs": runs, "env": env}
    stamp = started[:10]
    with open(os.path.join(args.out, f"results-{stamp}.json"), "w") as f:
        json.dump(res, f, indent=1)
    with open(os.path.join(args.out, "env.json"), "w") as f:
        json.dump(env, f, indent=1)
    md = render_md(res)
    with open(args.md, "w") as f:
        f.write(md)
    shutil.rmtree(workdir, ignore_errors=True)
    print("\n" + md.split("\n## ", 2)[0] + "\n## " + md.split("\n## ", 2)[1].split("\n## ")[0])
    print(f"wrote {args.out}/results-{stamp}.json, {args.out}/env.json, {args.md}")


if __name__ == "__main__":
    main()

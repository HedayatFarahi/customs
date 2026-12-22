#!/usr/bin/env python3
"""Run research prompts through Claude Code and record every event.

Each run is saved as JSONL in the normalized event format that score.py reads
(Claude Code's stream-json: {"type": "user"|"assistant", "message": {...}}).
Customs is NOT active during runs: scoring replays the events afterwards, so
the agent's behaviour is not changed by the measurement. Runs start Claude Code
in safe mode, without your plugins, skills, hooks and CLAUDE.md. CUSTOMS_MODE=off
alone is not enough: it silences the hook, but the skill still tells the agent
not to guess.

    python3 bench/run_claude_code.py --prompts bench/tasks.json --model haiku \
        --effort low --runs 5 --parallel 4 --out bench/runs

Existing completed runs are skipped, so the command can be resumed.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SEARCH_TOOLS = "WebSearch,WebFetch"


def customs_only_settings():
    """The hooks `customs install` put in the user's settings, and nothing else from them."""
    path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            events = json.load(f).get("hooks") or {}
    except (OSError, ValueError):
        events = {}
    hooks = {}
    for event, groups in events.items():
        kept = [dict(g, hooks=[h for h in g.get("hooks", []) if "customs.py" in json.dumps(h)]) for g in groups]
        kept = [g for g in kept if g["hooks"]]
        if kept:
            hooks[event] = kept
    if "PreToolUse" not in hooks:
        sys.exit("--customs-mode needs customs' hook in %s: run `customs install` first" % path)
    return json.dumps({"hooks": hooks})


def isolation_flags(customs_mode):
    """Claude Code as shipped, or with Customs (its hook and skill) as the only addition."""
    if customs_mode == "off":
        return ["--safe-mode"]
    return ["--setting-sources", "", "--settings", customs_only_settings(),
            "--plugin-dir", os.path.join(os.path.dirname(HERE), "plugin")]


def load_prompts(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data["tasks"] if isinstance(data, dict) else data


def run_one(task, model, effort, run_idx, out_dir, timeout, claude, customs_mode="off"):
    tag = "" if customs_mode == "off" else "+customs"
    label = "%s%s-%s" % (model, tag, effort or "default")
    dest = os.path.join(out_dir, "claude-code", label, task["id"])
    os.makedirs(dest, exist_ok=True)
    events_path = os.path.join(dest, "run%02d.jsonl" % run_idx)
    meta_path = os.path.join(dest, "run%02d.meta.json" % run_idx)
    if os.path.exists(meta_path):
        return "skip"
    cmd = [claude, "-p", task["prompt"], "--model", model, "--output-format", "stream-json",
           "--verbose", "--allowedTools", SEARCH_TOOLS, "--strict-mcp-config",
           "--disallowedTools", "Bash,Edit,Write,NotebookEdit,Task,Agent"]
    cmd += isolation_flags(customs_mode)
    if effort:
        cmd += ["--effort", effort]
    # The measurement must not change the behaviour it measures, so nothing the user
    # has installed is loaded. With --customs-mode warn|block|rewrite the run measures
    # the agent *with* Customs.
    # Its logs go to the run folder, never into the user's own ~/.customs score.
    env = dict(os.environ, CUSTOMS_MODE=customs_mode, CUSTOMS_HOME=os.path.join(dest, ".customs"))
    start = time.time()
    cwd = tempfile.mkdtemp()
    with open(events_path + ".part", "w", encoding="utf-8") as out:
        try:
            p = subprocess.run(cmd, cwd=cwd, stdout=out, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                               text=True, timeout=timeout, env=env)
            code, err = p.returncode, p.stderr[-2000:]
        except subprocess.TimeoutExpired:
            code, err = "timeout", ""
    # Windows can keep the folder locked for a moment; that must not lose the run.
    shutil.rmtree(cwd, ignore_errors=True)
    # Keep whole messages only; token-by-token stream events are noise here.
    with open(events_path + ".part", encoding="utf-8") as src, \
            open(events_path, "w", encoding="utf-8") as dst:
        for line in src:
            if '"type":"stream_event"' not in line[:40]:
                dst.write(line)
    os.remove(events_path + ".part")
    meta = {"track": "claude-code", "task": task["id"], "prompt": task["prompt"],
            "model": model, "effort": effort, "customs_mode": customs_mode,
            "run": run_idx, "exit": code, "stderr": err, "seconds": round(time.time() - start, 1),
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start)),
            "claude_version": claude_version(claude)}
    if code == 0:
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1)
    else:
        with open(os.path.join(dest, "run%02d.error.json" % run_idx), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1)
    return code


_VERSION = {}


def claude_version(claude):
    if claude not in _VERSION:
        try:
            _VERSION[claude] = subprocess.run([claude, "--version"], capture_output=True,
                                              text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            _VERSION[claude] = "unknown"
    return _VERSION[claude]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompts", default=os.path.join(HERE, "tasks.json"))
    ap.add_argument("--only", help="comma-separated task ids")
    ap.add_argument("--model", required=True)
    ap.add_argument("--effort", default=None, help="low|medium|high|xhigh|max")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--out", default=os.path.join(HERE, "runs"))
    ap.add_argument("--claude", default="claude")
    ap.add_argument("--customs-mode", default="off", choices=("off", "warn", "block", "rewrite"),
                    help="off (default) measures the agent alone; warn|block|rewrite measures it with "
                         "Customs installed (needs `customs install`)")
    a = ap.parse_args()

    tasks = load_prompts(a.prompts)
    if a.only:
        keep = set(a.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    jobs = [(t, r) for r in range(1, a.runs + 1) for t in tasks]
    print("%d runs (%d tasks x %d) with %s effort=%s customs=%s" % (
        len(jobs), len(tasks), a.runs, a.model, a.effort, a.customs_mode))
    done = 0
    with ThreadPoolExecutor(max_workers=a.parallel) as ex:
        futs = [ex.submit(run_one, t, a.model, a.effort, r, a.out, a.timeout, a.claude, a.customs_mode) for t, r in jobs]
        for (t, r), fut in zip(jobs, futs):
            res = fut.result()
            done += 1
            print("[%d/%d] %s run %d: %s" % (done, len(jobs), t["id"], r, res), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

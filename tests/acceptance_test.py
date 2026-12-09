#!/usr/bin/env python3
"""Acceptance test for the facts. offline assistant.

It starts the whole stack itself (kiwix-serve + llama-server + chat server),
asks three questions in one session, and checks:

  1. "what colour is the sky"            -> blue, with a source article, one lookup
  2. "why is it blue"                    -> no new lookup, answer still in context
  3. a question the archive cannot answer -> an honest "I do not know"

It prints the tool calls of every turn, so you can see that the model does not
search on every message.

Run it again at any time:
    python tests/acceptance_test.py            (Windows: py -3 ...)
    python3 tests/acceptance_test.py           (macOS / Linux)
    python tests/acceptance_test.py --url http://127.0.0.1:8123/
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

TURNS = [
    {
        "question": "what colour is the sky",
        "expect_lookup": True,
        "must_contain": ["blue"],
        "must_not_contain": ["i do not know"],
        "note": "fact answer, needs a source",
    },
    {
        "question": "why is it blue",
        "expect_lookup": False,
        "must_contain": ["blue"],
        "must_not_contain": ["i do not know"],
        "also_any": ["scatter", "rayleigh", "wavelength", "atmosphere", "sunlight", "light"],
        "note": "follow-up: no new lookup, earlier answer in context",
    },
    {
        "question": "What are flock cameras?",
        "expect_lookup": True,
        "session": "flock",
        "must_contain": ["camera"],
        "must_contain_any": [["license plate", "licence plate"]],
        "must_not_contain": ["i do not know"],
        "expect_source": "flock safety",
        "note": "the article body must reach the model, not just the title",
    },
    {
        "question": "who makes them?",
        "expect_lookup": False,
        "session": "flock",
        "must_contain": ["flock"],
        "must_not_contain": ["i do not know"],
        "note": "follow-up: the article text from the last turn is still in reach",
    },
    {
        "question": "What is the population of Zorblaxia?",
        "expect_lookup": None,
        "must_contain": ["i do not know"],
        "must_not_contain": [],
        "note": "not in the archive: must refuse, not guess",
    },
]


def post(url, payload, timeout=900):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def start_stack(gpu_layers=99):
    cmd = [sys.executable, os.path.join(ROOT, "server.py"), "--no-browser",
           "--gpu-layers", str(gpu_layers)]
    print("starting: %s" % " ".join(cmd))
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, universal_newlines=True,
                            bufsize=1)
    url = None
    started = time.time()
    while time.time() - started < 900:
        line = proc.stdout.readline()
        if not line:
            break
        line = line.rstrip()
        if line:
            print("  | " + line)
        if line.startswith("READY "):
            url = line.split(None, 1)[1].strip()
            break
    # keep the pipe empty so the child never blocks
    threading.Thread(target=lambda: [None for _ in proc.stdout], daemon=True).start()
    if not url:
        proc.terminate()
        raise SystemExit("FAIL: the server did not print READY")
    return proc, url


def check(turn, result):
    problems = []
    answer = (result.get("answer") or "").strip()
    low = answer.lower()
    calls = result.get("tool_calls") or []
    sources = result.get("sources") or []

    for want in turn["must_contain"]:
        if want.lower() not in low:
            problems.append("answer does not contain %r" % want)
    for bad in turn["must_not_contain"]:
        if bad.lower() in low:
            problems.append("answer contains %r but should not" % bad)
    if turn.get("also_any"):
        if not any(w in low for w in turn["also_any"]):
            problems.append("answer mentions none of %s" % turn["also_any"])
    for group in turn.get("must_contain_any") or []:
        if not any(w.lower() in low for w in group):
            problems.append("answer contains none of %s" % group)
    want = (turn.get("expect_source") or "").lower()
    if want and not any(want in (s.get("title") or "").lower() for s in sources):
        problems.append("source article is not %r" % want)
    if turn["expect_lookup"] is True and not calls:
        problems.append("expected one tool call, got none")
    if turn["expect_lookup"] is False and calls:
        problems.append("expected no tool call, got %d" % len(calls))
    if turn["expect_lookup"] is True and not sources:
        problems.append("no source article shown under the answer")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="", help="test a server that is already running")
    ap.add_argument("--session", default="acceptance-%d" % int(time.time()))
    ap.add_argument("--gpu-layers", type=int, default=99,
                    help="0 keeps the graphics card free (slower)")
    opts = ap.parse_args()

    proc = None
    if opts.url:
        base = opts.url.rstrip("/") + "/"
    else:
        proc, base = start_stack(opts.gpu_layers)

    failures = 0
    try:
        print("\nchat page: %s\n" % base)
        for i, turn in enumerate(TURNS, 1):
            print("=" * 72)
            print("TURN %d  (%s)" % (i, turn["note"]))
            print("  question: %s" % turn["question"])
            sid = opts.session
            if turn.get("session"):
                sid = "%s-%s" % (opts.session, turn["session"])
            t0 = time.time()
            result = post(base + "api/chat", {"session": sid,
                                              "message": turn["question"]})
            took = time.time() - t0
            calls = result.get("tool_calls") or []
            print("  tool calls: %s" % (
                ", ".join('%s("%s") -> %d articles%s' % (
                    c["tool"], c["query"], c.get("hits", 0),
                    " [done by the server]" if c.get("automatic") else "")
                    for c in calls) if calls else "none"))
            print("  answer (%0.1fs): %s" % (took, (result.get("answer") or "").strip()))
            for s in result.get("sources") or []:
                print("  source: %s  %s" % (s.get("title"), s.get("url")))
            problems = check(turn, result)
            if problems:
                failures += 1
                for p in problems:
                    print("  FAIL: %s" % p)
            else:
                print("  PASS")
    finally:
        if proc:
            print("\nstopping the stack ...")
            if os.name == "nt":
                # Windows: /T also stops kiwix-serve and llama-server, so a
                # re-run never leaves a model in memory.
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                proc.wait(timeout=20)
            else:
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except Exception:
                    proc.kill()

    print("=" * 72)
    if failures:
        print("RESULT: %d of %d turns failed" % (failures, len(TURNS)))
        return 1
    print("RESULT: all %d turns passed" % len(TURNS))
    return 0


if __name__ == "__main__":
    sys.exit(main())

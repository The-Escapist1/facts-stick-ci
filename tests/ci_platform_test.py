#!/usr/bin/env python3
"""Checks used by .github/workflows/platforms.yml.

The workflow runs the real launcher on the runner. This file only looks at what
the runner saw and says pass or fail:

    probe   the JSON from "<launcher> --probe" names every file the app needs
    wait    the chat server answers /api/health
    ask     one real question comes back with an answer and a source
    stop    a polite stop leaves nothing running

Exit status 0 means pass. Exit status 1 means fail. The reason is printed.
"""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request


def fail(problems):
    for p in problems:
        print("FAIL: %s" % p)
    return 1


def http(url, payload=None, timeout=30):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def port_open(port):
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def processes():
    """[(pid, command)] for every process on this machine."""
    out = subprocess.run(["ps", "-ax", "-o", "pid=", "-o", "command="],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         universal_newlines=True).stdout
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        head, _, cmd = line.partition(" ")
        if head.isdigit():
            rows.append((int(head), cmd.strip()))
    return rows


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def tail(path, lines=60):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return "(no log at %s)" % path
    rows = text.splitlines()[-lines:]
    return "\n".join("  | " + r for r in rows)


# --------------------------------------------------------------------------- #

def cmd_probe(args):
    try:
        with open(args.file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        return fail(["cannot read the probe JSON: %s" % exc])

    print(json.dumps(data, indent=2))
    problems = []
    if data.get("platform") != args.platform:
        problems.append("probe says platform %r, expected %r"
                        % (data.get("platform"), args.platform))
    for key in ("kiwix_serve_exists", "llama_server_exists", "model_exists"):
        if not data.get(key):
            problems.append("%s is false (path: %s)"
                            % (key, data.get(key.replace("_exists", ""))))
    if not data.get("zim_count"):
        problems.append("probe found no .zim file in wiki/zim")
    if args.expect_zim and args.expect_zim not in (data.get("zims") or []):
        problems.append("probe does not list %r, it lists %s"
                        % (args.expect_zim, data.get("zims")))
    if problems:
        return fail(problems)
    print("PASS probe: %s, python %s, %d ZIM"
          % (data["platform"], data.get("python_version"), data.get("zim_count")))
    return 0


def cmd_wait(args):
    base = args.url.rstrip("/")
    end = time.time() + args.seconds
    while time.time() < end:
        try:
            body = http(base + "/api/health", timeout=5)
            if json.loads(body).get("ok"):
                print("PASS health: %s/api/health answered %s" % (base, body.strip()))
                return 0
        except Exception:
            pass
        if args.pid_file and not alive(int(open(args.pid_file).read().strip())):
            print("the launcher exited before the chat page came up")
            print(tail(args.log))
            return 1
        time.sleep(3)
    print("the chat page did not answer within %ds" % args.seconds)
    print(tail(args.log))
    return 1


def cmd_ask(args):
    base = args.url.rstrip("/")
    started = time.time()
    try:
        raw = http(base + "/api/chat",
                   {"session": "ci-%d" % int(time.time()),
                    "message": args.question}, timeout=args.timeout)
    except Exception as exc:
        print("the question failed: %s" % exc)
        print(tail(args.log))
        return 1
    took = time.time() - started
    data = json.loads(raw)
    answer = (data.get("answer") or "").strip()
    sources = data.get("sources") or []
    calls = data.get("tool_calls") or []

    print("question: %s" % args.question)
    print("answer (%0.1fs): %s" % (took, answer))
    for c in calls:
        print("tool call: %s(%r) -> %d article(s)%s"
              % (c.get("tool"), c.get("query"), c.get("hits", 0),
                 " [done by the server]" if c.get("automatic") else ""))
    for s in sources:
        print("source: %s  %s" % (s.get("title"), s.get("url")))

    problems = []
    if not answer:
        problems.append("the answer is empty")
    if "i do not know" in answer.lower():
        problems.append("the model refused to answer")
    if not sources:
        problems.append("no source article came back with the answer")
    low = answer.lower()
    for word in args.must_contain or []:
        if word.lower() not in low:
            problems.append("the answer does not mention %r" % word)
    if args.any_contain and not any(w.lower() in low for w in args.any_contain):
        problems.append("the answer mentions none of %s" % args.any_contain)
    if problems:
        return fail(problems)
    print("PASS answer: %d character(s) and %d source(s)" % (len(answer), len(sources)))
    return 0


def cmd_stop(args):
    """Send SIGTERM the way Ctrl+C or a closed terminal would, then look."""
    problems = []
    rows = processes()
    server_pids = [pid for pid, cmd in rows
                   if "server.py" in cmd and ("--port %s" % args.port) in cmd]
    if not server_pids:
        # An earlier step may have failed before the app came up. That is not a
        # stop failure, but nothing may be left behind either.
        print("no server.py process on port %s was found" % args.port)
    for pid in server_pids:
        print("SIGTERM to pid %d (the launcher's server.py)" % pid)
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as exc:
            problems.append("cannot signal pid %d: %s" % (pid, exc))

    end = time.time() + 25
    while time.time() < end and any(alive(p) for p in server_pids):
        time.sleep(0.5)
    for pid in server_pids:
        if alive(pid):
            problems.append("pid %d is still running after SIGTERM" % pid)

    time.sleep(2)
    left = [(pid, cmd) for pid, cmd in processes()
            if "kiwix-serve" in cmd or "llama-server" in cmd]
    if left:
        problems.append("these were left behind: %s"
                        % ", ".join("%d: %s" % (p, c) for p, c in left))
        for pid, _cmd in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    if port_open(args.port):
        problems.append("port %s is still open" % args.port)
    if args.pid_file and os.path.exists(args.pid_file):
        try:
            launcher = int(open(args.pid_file).read().strip())
            if alive(launcher):
                os.kill(launcher, signal.SIGTERM)
        except Exception:
            pass
    if problems:
        return fail(problems)
    print("PASS stop: server.py, kiwix-serve and llama-server are all gone, "
          "port %s is closed" % args.port)
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe")
    p.add_argument("file")
    p.add_argument("--platform", required=True)
    p.add_argument("--expect-zim", default="")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("wait")
    p.add_argument("--url", required=True)
    p.add_argument("--log", default="")
    p.add_argument("--pid-file", default="")
    p.add_argument("--seconds", type=int, default=420)
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser("ask")
    p.add_argument("--url", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--must-contain", action="append", default=[])
    p.add_argument("--any-contain", action="append", default=[])
    p.add_argument("--log", default="")
    p.add_argument("--timeout", type=int, default=900)
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("stop")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--pid-file", default="")
    p.set_defaults(func=cmd_stop)

    opts = ap.parse_args()
    sys.exit(opts.func(opts))


if __name__ == "__main__":
    main()

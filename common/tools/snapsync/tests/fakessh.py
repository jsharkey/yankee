#!/usr/bin/env python3
"""A fake `ssh` for testing snapsync's remote targets without a remote host.

It records its arguments in the fakezfs state file and otherwise runs the remote command locally
with `sh -c`. Two kinds of failure can be injected through the state's "inject" lists:

- "ssh_down": the connection is refused before anything runs (exit 255).
- "ssh_drop_after": [bytes, ...] cuts a `zfs receive` connection mid-stream, the way a real
  dropped connection does: the remote receive sees its input end early (and, with -s, keeps the
  partial state), the local sender gets a broken pipe, and ssh exits 255.
"""

import fcntl
import json
import os
import subprocess
import sys

STATE = os.environ["FAKEZFS_STATE"]
OPTS_WITH_VALUE = set("bcDEeFIiJLlmOoPpQRSWw")


def main():
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if a.startswith("-") and len(a) == 2 and a[1] in OPTS_WITH_VALUE:
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            break
    host, command = args[i], " ".join(args[i + 1:])

    with open(STATE, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        st = json.load(f)
        st.setdefault("ssh_calls", []).append(sys.argv[1:])
        down = st.get("inject", {}).get("ssh_down") or []
        is_down = bool(down)
        if is_down:
            down.pop(0)
        drop_after = None
        drops = st.get("inject", {}).get("ssh_drop_after") or []
        if not is_down and drops and " receive " in command and " -A " not in command:
            drop_after = drops.pop(0)
        f.seek(0)
        f.truncate()
        json.dump(st, f, indent=1)
    if is_down:
        sys.stderr.write("ssh: connect to host %s port 22: Connection refused\n" % host)
        sys.exit(255)
    if drop_after is None:
        os.execvp("sh", ["sh", "-c", command])

    # Pass `drop_after` bytes through, then drop the connection.
    child = subprocess.Popen(["sh", "-c", command], stdin=subprocess.PIPE)
    stdin = sys.stdin.buffer
    passed = 0
    try:
        while passed < drop_after:
            data = stdin.read1(min(65536, drop_after - passed))
            if not data:
                break
            child.stdin.write(data)
            passed += len(data)
        child.stdin.close()
    except BrokenPipeError:
        pass
    child.wait()
    stdin.close()
    sys.stderr.write("Connection to %s closed by remote host.\n" % host)
    sys.exit(255)


if __name__ == "__main__":
    main()

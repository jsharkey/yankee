#!/usr/bin/env python3
"""A fake `zfs` command for testing snapsync without real pools.

It keeps its pools in a JSON state file (FAKEZFS_STATE) and implements only the subcommands and
flags snapsync uses, following real ZFS rules where they matter for safety:
- an incremental receive needs the target's newest snapshot to be the stream's base;
- a full receive into an existing dataset is refused (no -F here, ever);
- `receive -s` keeps an interrupted receive as resumable state with a token;
- a dataset with partial state refuses any receive except the resume;
- a held snapshot can't be destroyed.

Streams are a JSON header line followed by filler bytes, so piping, partial reads and progress
can be tested for real. Failures are injected through the state's "inject" lists.
"""

import base64
import fcntl
import json
import os
import sys
import time

STATE = os.environ.get("FAKEZFS_STATE")
CHUNK = 1000


class Fail(Exception):
    def __init__(self, msg, rc=1):
        super().__init__(msg)
        self.rc = rc


class State:
    """Load, change and save the state file under an exclusive lock."""

    def __enter__(self):
        self.f = open(STATE, "r+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        self.data = json.load(self.f)
        return self.data

    def __exit__(self, *exc):
        self.f.seek(0)
        self.f.truncate()
        json.dump(self.data, self.f, indent=1)
        self.f.close()


def read_state():
    with open(STATE) as f:
        fcntl.flock(f, fcntl.LOCK_SH)
        return json.load(f)


def log_call(argv):
    with State() as st:
        st.setdefault("calls", []).append(argv)


def take_inject(key):
    with State() as st:
        lst = st.get("inject", {}).get(key) or []
        if not lst:
            return None
        item = lst.pop(0)
        return item


def ds_or_fail(st, name):
    ds = st["datasets"].get(name)
    if ds is None:
        raise Fail("cannot open '%s': dataset does not exist" % name)
    return ds


def split_snap(full):
    if "@" not in full:
        raise Fail("'%s' is not a snapshot" % full)
    return full.split("@", 1)


def find_snap(st, full):
    ds_name, snap = split_snap(full)
    ds = ds_or_fail(st, ds_name)
    for s in ds.get("snaps", []):
        if s["name"] == snap:
            return ds, s
    raise Fail("cannot open '%s': dataset does not exist" % full)


# -- list / get / set / snapshot --------------------------------------------------------------


def cmd_list(args):
    st = read_state()
    if "-t" in args and args[args.index("-t") + 1] == "snapshot":
        ds_name = args[-1]
        ds = ds_or_fail(st, ds_name)
        for s in sorted(ds.get("snaps", []), key=lambda s: s["createtxg"]):
            print("%s@%s\t%s\t%d\t%d\t%d" % (ds_name, s["name"], s["guid"], s["createtxg"],
                                             s["creation"], len(s.get("holds", []))))
        return
    name = args[-1]
    ds_or_fail(st, name)
    print(name)


def written_since(ds, snap_name):
    seen, total = False, 0
    for s in sorted(ds.get("snaps", []), key=lambda s: s["createtxg"]):
        if seen:
            total += s["bytes"]
        if s["name"] == snap_name:
            seen = True
    if not seen:
        raise Fail("cannot get written@%s: snapshot does not exist" % snap_name)
    return total + ds.get("written", 0)


def cmd_get(args):
    st = read_state()
    props, name = args[-2].split(","), args[-1]
    ds = ds_or_fail(st, name)
    for p in props:
        if p == "written":
            v = ds.get("written", 0)
        elif p.startswith("written@"):
            v = written_since(ds, p.split("@", 1)[1])
        elif p == "available":
            v = ds.get("available", 10 ** 12)
        elif p == "referenced":
            v = sum(s["bytes"] for s in ds.get("snaps", [])) + ds.get("written", 0)
        elif p == "receive_resume_token":
            v = ds.get("token") or "-"
        else:
            v = ds.get("props", {}).get(p, "-")
        print("%s\t%s" % (p, v))


def cmd_set(args):
    prop, name = args[0], args[1]
    k, v = prop.split("=", 1)
    with State() as st:
        ds_or_fail(st, name).setdefault("props", {})[k] = v


def new_guid(st):
    st["guid"] = st.get("guid", 1000) + 1
    return "g%d" % st["guid"]


def new_txg(st):
    st["txg"] = st.get("txg", 100) + 1
    return st["txg"]


def cmd_snapshot(args):
    props = {}
    while args[0] == "-o":
        k, v = args[1].split("=", 1)
        props[k] = v
        args = args[2:]
    ds_name, snap = split_snap(args[0])
    with State() as st:
        ds = ds_or_fail(st, ds_name)
        if any(s["name"] == snap for s in ds.get("snaps", [])):
            raise Fail("cannot create snapshot '%s': dataset already exists" % args[0])
        ds.setdefault("snaps", []).append({
            "name": snap, "guid": new_guid(st), "createtxg": new_txg(st),
            "creation": int(time.time()), "bytes": ds.get("written", 0), "props": props,
            "holds": []})
        ds["written"] = 0


# -- holds -----------------------------------------------------------------------------------


def cmd_hold(args):
    tag, full = args
    with State() as st:
        _, s = find_snap(st, full)
        if tag in s.setdefault("holds", []):
            raise Fail("cannot hold snapshot '%s': tag already exists on this dataset" % full)
        s["holds"].append(tag)


def cmd_release(args):
    tag, full = args
    if take_inject("release_fail"):
        raise Fail("cannot release '%s': injected failure" % tag)
    with State() as st:
        _, s = find_snap(st, full)
        if tag not in s.get("holds", []):
            raise Fail("cannot release hold from snapshot '%s': no such tag on this dataset"
                       % full)
        s["holds"].remove(tag)


def cmd_holds(args):
    st = read_state()
    for full in [a for a in args if not a.startswith("-")]:
        _, s = find_snap(st, full)
        for tag in s.get("holds", []):
            print("%s\t%s\tWed Dec  9 12:00 2026" % (full, tag))


def cmd_destroy(args):
    with State() as st:
        ds, s = find_snap(st, args[-1])
        if s.get("holds"):
            raise Fail("cannot destroy snapshot %s: dataset is busy" % args[-1])
        ds["snaps"].remove(s)


# -- send ------------------------------------------------------------------------------------


def snaps_sorted(ds):
    return sorted(ds.get("snaps", []), key=lambda s: s["createtxg"])


def build_header(st, args):
    """Work out what a send would contain. Returns (header, progress name)."""
    if "-t" in args:
        token = args[args.index("-t") + 1]
        try:
            info = json.loads(base64.b64decode(token))
        except ValueError:
            raise Fail("cannot resume send: invalid token")
        header = info["header"]
        ds = st["datasets"].get(header["src"])
        guids = {s["guid"] for s in snaps_sorted(ds)} if ds else set()
        if header["snaps"][-1]["guid"] not in guids:
            raise Fail("cannot resume send: the snapshot to send no longer exists")
        header = dict(header, kind="resume", offset=info["offset"],
                      orig_kind=header["kind"])
        return header, "%s@%s" % (header["src"], header["snaps"][-1]["name"])
    flags = [a for a in args if a in ("-c", "-L", "-e", "-w")]
    target = args[-1]
    ds_name, snap = split_snap(target)
    ds = ds_or_fail(st, ds_name)
    snaps = snaps_sorted(ds)
    names = [s["name"] for s in snaps]
    if snap not in names:
        raise Fail("cannot open '%s': dataset does not exist" % target)
    end = names.index(snap)
    if "-i" in args or "-I" in args:
        flag = "-i" if "-i" in args else "-I"
        base_full = args[args.index(flag) + 1]
        b_ds, b_snap = split_snap(base_full)
        if b_ds != ds_name or b_snap not in names:
            raise Fail("cannot open '%s': dataset does not exist" % base_full)
        start = names.index(b_snap)
        if start >= end:
            raise Fail("incremental source must be earlier than the target")
        chosen = snaps[start + 1:end + 1] if flag == "-I" else [snaps[end]]
        size = sum(s["bytes"] for s in snaps[start + 1:end + 1]) + 500
        header = {"kind": "incr", "src": ds_name, "from_guid": snaps[start]["guid"],
                  "from_name": b_snap, "snaps": chosen, "total": size, "offset": 0,
                  "flags": flags}
    else:
        size = sum(s["bytes"] for s in snaps[:end + 1]) + 1000
        header = {"kind": "full", "src": ds_name, "snaps": [snaps[end]], "total": size,
                  "offset": 0, "flags": flags}
    return header, target


def cmd_send(args):
    st = read_state()
    header, name = build_header(st, args)
    remaining = header["total"] - header["offset"]
    if "-n" in args:
        out = sys.stdout
        if header["kind"] == "incr":
            out.write("incremental\t%s\t%s\t%d\n" % (header["from_name"], name, remaining))
        elif header["kind"] == "full":
            out.write("full\t%s\t%d\n" % (name, remaining))
        else:
            out.write("resume token contents:\nnvlist version: 0\n")
            out.write("incremental\t-\t%s\t%d\n" % (name, remaining))
        out.write("size\t%d\n" % remaining)
        return
    fail = take_inject("send_fail")
    if fail:
        raise Fail(fail)
    verbose = "-v" in args
    if verbose and header["kind"] == "resume":
        sys.stderr.write("resume token contents:\nnvlist version: 0\n")
    if verbose:
        sys.stderr.write("size\t%d\n" % remaining)
        sys.stderr.flush()
    out = sys.stdout.buffer
    delay = float(os.environ.get("FAKEZFS_DELAY", "0"))
    try:
        out.write((json.dumps(header) + "\n").encode())
        sent = 0
        while sent < remaining:
            n = min(CHUNK, remaining - sent)
            out.write(b"x" * n)
            out.flush()
            sent += n
            if verbose:
                sys.stderr.write("%s\t%d\t%s\n" % (time.strftime("%H:%M:%S"), sent, name))
                sys.stderr.flush()
            if delay:
                time.sleep(delay)
    except BrokenPipeError:
        sys.stderr.write("warning: cannot send '%s': Broken pipe\n" % name)
        os._exit(1)


# -- receive ---------------------------------------------------------------------------------


def save_partial(target, header, got, parent_needed):
    token_info = {"header": dict(header, kind=header.get("orig_kind", header["kind"]),
                                 offset=0),
                  "offset": header["offset"] + got}
    token_info["header"].pop("orig_kind", None)
    token = base64.b64encode(json.dumps(token_info).encode()).decode()
    with State() as st:
        ds = st["datasets"].get(target)
        if ds is None:
            ds = st["datasets"][target] = {"snaps": [], "written": 0, "props": {}}
        ds["token"] = token


def cmd_receive(args):
    if args[0] == "-A":
        target = args[1]
        with State() as st:
            ds = ds_or_fail(st, target)
            if not ds.get("token"):
                raise Fail("'%s' does not have any resumable receive state to abort" % target)
            ds["token"] = None
            if not ds.get("snaps"):
                del st["datasets"][target]  # a full receive that never finished
        return
    resumable = "-s" in args
    set_props = {}
    i = 0
    while i < len(args):
        if args[i] == "-o":
            k, v = args[i + 1].split("=", 1)
            set_props[k] = v
            i += 2
        elif args[i] == "-F":
            raise Fail("fakezfs: -F is never allowed in these tests", rc=99)
        else:
            i += 1
    target = args[-1]
    stdin = sys.stdin.buffer
    line = stdin.readline()
    if not line or not line.endswith(b"\n"):
        raise Fail("cannot receive: failed to read from stream")
    header = json.loads(line)
    st = read_state()
    ds = st["datasets"].get(target)

    # Checks a real receive makes before taking data.
    if ds is not None and ds.get("token") and header["kind"] != "resume":
        raise Fail("cannot receive new filesystem stream: destination %s contains "
                   "partially-complete state from \"zfs receive -s\"." % target)
    if header["kind"] == "resume":
        if ds is None or not ds.get("token"):
            raise Fail("cannot resume: %s has no resumable state" % target)
        if set_props:
            raise Fail("cannot resume with -o (fake restriction)")
    elif header["kind"] == "full":
        if ds is not None:
            raise Fail("cannot receive new filesystem stream: destination '%s' exists\n"
                       "must specify -F to overwrite it" % target)
        parent = target.rsplit("/", 1)[0]
        if parent not in st["datasets"]:
            raise Fail("cannot open '%s': dataset does not exist" % parent)
    else:
        if ds is None:
            raise Fail("cannot receive incremental stream: destination '%s' does not exist"
                       % target)
        if ds.get("dirty"):
            raise Fail("cannot receive incremental stream: destination %s has been modified "
                       "since most recent snapshot" % target)
        snaps = snaps_sorted(ds)
        if not snaps or snaps[-1]["guid"] != header["from_guid"]:
            raise Fail("cannot receive incremental stream: most recent snapshot of %s does "
                       "not match incremental source" % target)
        names = {s["name"] for s in snaps}
        for s in header["snaps"]:
            if s["name"] in names:
                raise Fail("cannot receive incremental stream: destination %s@%s already exists"
                           % (target, s["name"]))

    # Take the data, possibly cut off by an injected failure.
    want = header["total"] - header["offset"]
    interrupt = take_inject("recv_interrupt")
    limit = interrupt["after"] if interrupt else None
    got = 0
    while got < want:
        n = min(CHUNK, want - got)
        if limit is not None:
            n = min(n, limit - got)
            if n <= 0:
                break
        data = stdin.read(n)
        if not data:
            break
        got += len(data)
    if got < want:
        if resumable and got > 0:
            save_partial(target, header, got, ds is None)
        rc = interrupt["rc"] if interrupt else 1
        raise Fail("cannot receive: incomplete stream", rc=rc)

    reject = take_inject("recv_fail")
    if reject:
        raise Fail(reject)

    with State() as st:
        ds = st["datasets"].get(target)
        if header["kind"] == "full" or (header["kind"] == "resume"
                                        and header.get("orig_kind") == "full"):
            if ds is None or ds.get("token"):
                ds = st["datasets"][target] = {"snaps": [], "written": 0, "props": {}}
        ds["token"] = None
        for s in header["snaps"]:
            ds.setdefault("snaps", []).append({
                "name": s["name"], "guid": s["guid"], "createtxg": new_txg(st),
                "creation": s["creation"], "bytes": s["bytes"],
                "props": dict(s.get("props", {})), "holds": []})
        ds.setdefault("props", {}).update(set_props)
        ds["written"] = 0


COMMANDS = {
    "list": cmd_list, "get": cmd_get, "set": cmd_set, "snapshot": cmd_snapshot,
    "hold": cmd_hold, "release": cmd_release, "holds": cmd_holds, "destroy": cmd_destroy,
    "send": cmd_send, "receive": cmd_receive, "recv": cmd_receive,
}


def main():
    argv = sys.argv[1:]
    log_call(argv)
    try:
        COMMANDS[argv[0]](argv[1:])
    except Fail as e:
        sys.stderr.write(str(e) + "\n")
        sys.exit(e.rc)
    except (KeyError, IndexError) as e:
        sys.stderr.write("fakezfs: unsupported command %r (%r)\n" % (argv, e))
        sys.exit(98)


if __name__ == "__main__":
    main()

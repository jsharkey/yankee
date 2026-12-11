#!/usr/bin/env python3
"""snapsync: snapshot chosen ZFS datasets and send the changes to a backup target.

The target is another local pool or a pool on a remote host over ssh. The design, and the reasons
behind each choice, are in DESIGN.md next to this file.

snapsync never destroys a snapshot or dataset, never rolls anything back, and never uses
`zfs receive -F`. When anything looks off it fails that job, carries on with the others, and
reports it.

Usage:
    snapsync.py [-c CONFIG] [--dry-run] [--initial] [--job NAME] [-v]
                [--partial-resume | --partial-abort] [--progress | --no-progress]
                [--notify-always]

Exit codes: 0 every job is fine (warnings allowed), 1 at least one job failed, 2 config, usage or
lock error.
"""

import argparse
import collections
import datetime
import fcntl
import json
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError:  # reported when the config is loaded
    yaml = None

DEFAULT_CONFIG = "/etc/snapsync/snapsync.yaml"
PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
SNAPSHOT_PROPERTY = "snapsync:created"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2

# Names that can reach a command line must look like this. Requiring an alphanumeric first
# character also means no name can be mistaken for an option.
DATASET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*(/[A-Za-z0-9_.:-]+)*$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]*$")

# Send flags a job may use. Anything else, notably -R and -p (which carry properties such as
# mountpoint to the target), is refused.
ALLOWED_SEND_FLAGS = {"-c", "-L", "-e", "-w"}

JOB_SETTINGS = {
    "send_flags": ["-c", "-L", "-e"],
    "allow_full": False,
    "intermediates": False,
    "retries": 3,
    "retry_waits": [30, 120],
    "ssh_compression": False,  # per job; only matters for jobs with a host
    "ssh_options": [],
    "port": None,  # ssh port on the remote host; None means ssh's default (22, or ~/.ssh/config)
    "remote_zfs": None,  # zfs path on the remote host; defaults to the top-level `zfs`
    "warn_size": None,  # warn when a send's estimate is bigger than this, e.g. "50G"
}
JOB_KEYS = {"source", "target", "host"} | set(JOB_SETTINGS)
TOP_KEYS = {"zfs", "ssh", "lock", "pushover", "defaults", "jobs"}
PUSHOVER_KEYS = {"credentials", "notify_on"}


class ConfigError(Exception):
    pass


class JobError(Exception):
    """Something is wrong with one job. It fails that job only."""


class ZfsError(Exception):
    def __init__(self, argv, returncode, stderr):
        self.argv = argv
        self.returncode = returncode
        self.stderr = stderr.strip()
        super().__init__("%s failed (exit %d): %s" % (shlex.join(argv), returncode, self.stderr))


# --------------------------------------------------------------------------------------------
# Output


class Console:
    """Log lines go to stdout. The progress bar is one line on stderr, redrawn in place.

    Before any log line is written, an active progress line is cleared, so the two never get
    tangled.
    """

    def __init__(self, verbose=False):
        self.verbose = verbose
        self.lock = threading.Lock()
        self.bar_shown = False

    def log(self, msg=""):
        with self.lock:
            self._clear_bar()
            print(msg, flush=True)

    def debug(self, msg):
        if self.verbose:
            self.log(msg)

    def bar(self, line):
        with self.lock:
            sys.stderr.write("\r\x1b[K" + line)
            sys.stderr.flush()
            self.bar_shown = True

    def clear_bar(self):
        with self.lock:
            self._clear_bar()

    def _clear_bar(self):
        if self.bar_shown:
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()
            self.bar_shown = False


# --------------------------------------------------------------------------------------------
# Formatting helpers


def human_bytes(n):
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            if unit == "B":
                return "%d B" % n
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f PiB" % n  # not reached


def human_duration(seconds):
    seconds = max(0, int(round(seconds)))
    return "%d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)


def parse_size(value):
    """Parse a size such as 500M, 50G or 2T (binary units) into bytes."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError("bad size: %r" % (value,))
    if isinstance(value, int):
        return value
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([KMGTP]?)(?:i?B)?\s*$", str(value), re.IGNORECASE)
    if not m:
        raise ConfigError("bad size: %r (use e.g. 500M, 50G, 2T)" % (value,))
    power = " KMGTP".index(m.group(2).upper() or " ")
    return int(float(m.group(1)) * 1024 ** power)


# --------------------------------------------------------------------------------------------
# Configuration


class Job:
    def __init__(self, source, target, host, settings):
        self.source = source
        self.target = target
        self.host = host
        for key, value in settings.items():
            setattr(self, key, value)

    @property
    def label(self):
        dest = "%s:%s" % (self.host, self.target) if self.host else self.target
        return "%s -> %s" % (self.source, dest)

    @property
    def hold_tag(self):
        # One tag per target, so a source backed up to two targets keeps both bases held. Only
        # characters ZFS certainly accepts in a tag.
        dest = "%s_%s" % (self.host, self.target) if self.host else self.target
        return "snapsync_" + re.sub(r"[^A-Za-z0-9_.-]", "_", dest)


class Config:
    def __init__(self):
        self.zfs = "/sbin/zfs"
        self.ssh = "/usr/bin/ssh"
        self.lock = "/var/run/snapsync.lock"  # /run doesn't exist on FreeBSD
        self.pushover_credentials = None
        self.notify_on = ["failure", "warning"]
        self.jobs = []


def _check_keys(where, mapping, allowed):
    if not isinstance(mapping, dict):
        raise ConfigError("%s must be a mapping" % where)
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ConfigError("%s: unknown key(s): %s" % (where, ", ".join(unknown)))


def _check_setting(where, key, value):
    def need(cond, what):
        if not cond:
            raise ConfigError("%s: %s must be %s" % (where, key, what))

    if key == "send_flags":
        need(isinstance(value, list) and all(isinstance(f, str) for f in value), "a list of flags")
        bad = [f for f in value if f not in ALLOWED_SEND_FLAGS]
        if bad:
            raise ConfigError("%s: send flag(s) not allowed: %s (allowed: %s)"
                              % (where, " ".join(bad), " ".join(sorted(ALLOWED_SEND_FLAGS))))
    elif key in ("allow_full", "intermediates", "ssh_compression"):
        need(isinstance(value, bool), "true or false")
    elif key == "retries":
        need(isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 20,
             "a number from 1 to 20")
    elif key == "retry_waits":
        need(isinstance(value, list) and value
             and all(isinstance(w, (int, float)) and not isinstance(w, bool) and w >= 0
                     for w in value), "a list of seconds")
    elif key == "ssh_options":
        need(isinstance(value, list) and all(isinstance(o, str) for o in value),
             "a list of strings")
    elif key == "port":
        need(value is None or (isinstance(value, int) and not isinstance(value, bool)
                               and 1 <= value <= 65535), "a port number from 1 to 65535")
    elif key == "remote_zfs":
        need(value is None or (isinstance(value, str) and value), "a path")
    elif key == "warn_size":
        return parse_size(value)
    return value


def read_config_file(path):
    """Parse the config as YAML, or as JSON when PyYAML isn't installed.

    JSON is a subset of YAML, so a JSON config works either way. That keeps snapsync usable on
    appliances where installing packages isn't an option.
    """
    try:
        with open(path) as f:
            text = f.read()
    except OSError as e:
        raise ConfigError("cannot read %s: %s" % (path, e))
    if yaml is not None:
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ConfigError("cannot parse %s: %s" % (path, e))
    try:
        return json.loads(text)
    except ValueError as e:
        raise ConfigError(
            "PyYAML is not installed, so the config must be JSON, and %s isn't valid JSON (%s). "
            "Install PyYAML (apt install python3-yaml) or write the config as JSON."
            % (path, e))


def load_config(path):
    raw = read_config_file(path)
    if raw is None:
        raw = {}
    _check_keys("config", raw, TOP_KEYS)
    cfg = Config()

    for key in ("zfs", "ssh", "lock"):
        if key in raw:
            if not isinstance(raw[key], str) or not raw[key]:
                raise ConfigError("%s must be a path" % key)
            setattr(cfg, key, raw[key])

    pushover = raw.get("pushover") or {}
    _check_keys("pushover", pushover, PUSHOVER_KEYS)
    if pushover:
        if not isinstance(pushover.get("credentials"), str):
            raise ConfigError("pushover: credentials must be the path of the credentials file")
        cfg.pushover_credentials = pushover["credentials"]
        notify_on = pushover.get("notify_on", cfg.notify_on)
        if (not isinstance(notify_on, list)
                or not set(notify_on) <= {"failure", "warning"}):
            raise ConfigError("pushover: notify_on must be a list of: failure, warning")
        cfg.notify_on = notify_on

    defaults = dict(JOB_SETTINGS)
    raw_defaults = raw.get("defaults") or {}
    _check_keys("defaults", raw_defaults, set(JOB_SETTINGS))
    for key, value in raw_defaults.items():
        defaults[key] = _check_setting("defaults", key, value)
    defaults["warn_size"] = parse_size(defaults["warn_size"])

    jobs = raw.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise ConfigError("jobs must be a non-empty list")
    seen_targets = set()
    for i, raw_job in enumerate(jobs, 1):
        where = "job %d" % i
        _check_keys(where, raw_job, JOB_KEYS)
        source, target, host = raw_job.get("source"), raw_job.get("target"), raw_job.get("host")
        for key, value in (("source", source), ("target", target)):
            if not isinstance(value, str) or not DATASET_RE.match(value):
                raise ConfigError("%s: %s must be a dataset name, got %r" % (where, key, value))
        if host is not None and (not isinstance(host, str) or not HOST_RE.match(host)):
            raise ConfigError("%s: bad host %r" % (where, host))
        if host is None:
            # A local target inside its own source (or the other way round) would be a loop.
            if (source == target or target.startswith(source + "/")
                    or source.startswith(target + "/")):
                raise ConfigError("%s: source and target overlap (%s, %s)" % (where, source, target))
        key = (host, target)
        if key in seen_targets:
            raise ConfigError("%s: target %s is used by more than one job" % (where, target))
        seen_targets.add(key)
        settings = dict(defaults)
        for k in JOB_SETTINGS:
            if k in raw_job:
                settings[k] = _check_setting(where, k, raw_job[k])
        if settings["port"] is not None and "-p" in settings["ssh_options"]:
            raise ConfigError("%s: set the port with either port: or -p in ssh_options, not both"
                              % where)
        cfg.jobs.append(Job(source, target, host, settings))
    return cfg


def load_pushover_credentials(path):
    creds = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            creds[k.strip()] = v.strip().strip('"').strip("'")
    token, user = creds.get("PUSHOVER_TOKEN"), creds.get("PUSHOVER_USER")
    if not token or not user:
        raise ConfigError("%s must set PUSHOVER_TOKEN and PUSHOVER_USER" % path)
    return token, user


# --------------------------------------------------------------------------------------------
# Running zfs, locally or over ssh


class Snapshot:
    def __init__(self, dataset, name, guid, createtxg, creation, userrefs):
        self.dataset = dataset
        self.name = name  # the part after @
        self.guid = guid
        self.createtxg = createtxg
        self.creation = creation
        self.userrefs = userrefs

    @property
    def full(self):
        return "%s@%s" % (self.dataset, self.name)

    def __repr__(self):
        return "Snapshot(%s, guid=%s, txg=%d)" % (self.full, self.guid, self.createtxg)


class Side:
    """One end of a job: the local machine, or a remote host reached over ssh."""

    def __init__(self, cfg, console, job=None, remote=False):
        self.console = console
        self.host = job.host if (remote and job and job.host) else None
        self.zfs_path = (job.remote_zfs if self.host and job.remote_zfs else cfg.zfs)
        self.ssh_argv = None
        if self.host:
            self.ssh_argv = [cfg.ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                             "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4",
                             "-o", "Compression=%s" % ("yes" if job.ssh_compression else "no")]
            if job.port is not None:
                self.ssh_argv += ["-p", str(job.port)]
            self.ssh_argv += list(job.ssh_options) + ["--", self.host]

    @property
    def remote(self):
        return self.host is not None

    def where(self):
        return self.host or "local"

    def argv(self, zfs_args):
        cmd = [self.zfs_path] + list(zfs_args)
        if self.host:
            return self.ssh_argv + [shlex.join(cmd)]
        return cmd

    def show(self, zfs_args):
        cmd = shlex.join(["zfs"] + list(zfs_args))
        return "[%s] %s" % (self.host, cmd) if self.host else cmd

    def run(self, zfs_args, check=True):
        argv = self.argv(zfs_args)
        self.console.debug("  $ " + self.show(zfs_args))
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True)
        if check and p.returncode != 0:
            raise ZfsError(argv, p.returncode, p.stderr)
        return p

    def exists(self, dataset):
        p = self.run(["list", "-H", "-o", "name", dataset], check=False)
        if p.returncode == 0:
            return True
        if "does not exist" in p.stderr:
            return False
        raise ZfsError(self.argv(["list", "-H", "-o", "name", dataset]), p.returncode, p.stderr)

    def snapshots(self, dataset):
        p = self.run(["list", "-H", "-p", "-t", "snapshot",
                      "-o", "name,guid,createtxg,creation,userrefs",
                      "-s", "createtxg", "-d", "1", dataset])
        snaps = []
        for line in p.stdout.splitlines():
            if not line.strip():
                continue
            fields = line.split("\t")
            if len(fields) != 5 or "@" not in fields[0]:
                raise JobError("unexpected zfs list output: %r" % line)
            ds, name = fields[0].split("@", 1)
            if ds != dataset:
                continue
            snaps.append(Snapshot(ds, name, fields[1], int(fields[2]), int(fields[3]),
                                  int(fields[4]) if fields[4].isdigit() else 0))
        snaps.sort(key=lambda s: s.createtxg)
        return snaps

    def props(self, dataset, names):
        p = self.run(["get", "-H", "-p", "-o", "property,value", ",".join(names), dataset])
        out = {}
        for line in p.stdout.splitlines():
            if "\t" in line:
                k, v = line.split("\t", 1)
                out[k] = v
        return out

    def resume_token(self, dataset):
        token = self.props(dataset, ["receive_resume_token"]).get("receive_resume_token", "-")
        return None if token in ("", "-") else token

    def holds(self, snapshots):
        """Return {snapshot name: set of tags} for the given Snapshot objects."""
        held = [s for s in snapshots if s.userrefs > 0]
        out = {s.name: set() for s in snapshots}
        if not held:
            return out
        p = self.run(["holds", "-H"] + [s.full for s in held])
        for line in p.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) >= 2 and "@" in fields[0]:
                out.setdefault(fields[0].split("@", 1)[1], set()).add(fields[1].strip())
        return out


# --------------------------------------------------------------------------------------------
# Progress


PROGRESS_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\t(\d+)(\t|$)")


def parse_send_line(line):
    """Classify one stderr line from `zfs send -v -P`.

    Returns ("progress", bytes), ("size", bytes), ("estimate", bytes) for one snapshot's
    full/incremental line, or ("other", line).
    """
    line = line.rstrip("\n")
    m = PROGRESS_RE.match(line)
    if m:
        return ("progress", int(m.group(1)))
    fields = line.split("\t")
    if fields[0] == "size" and len(fields) == 2 and fields[1].isdigit():
        return ("size", int(fields[1]))
    if fields[0] in ("full", "incremental") and fields[-1].isdigit():
        return ("estimate", int(fields[-1]))
    return ("other", line)


def parse_estimate(text):
    """Total stream size from `zfs send -n -v -P` output, or None."""
    total, parts = None, []
    for line in text.splitlines():
        kind, value = parse_send_line(line)
        if kind == "size":
            total = value
        elif kind == "estimate":
            parts.append(value)
    if total is None and parts:
        total = sum(parts)
    return total


def format_progress(label, sent, total, rate, eta, width, utf8=True, done=False):
    """One progress line: label, bar, percent, size, speed, ETA.

    Without a total there's no bar, percent or ETA. The percent holds at 99 until `done`.
    Below about 60 columns the bar is dropped.
    """
    rate_s = ("%s/s" % human_bytes(rate)) if rate is not None else "-- /s"
    if not total:
        return "%s  %s  %s" % (label, human_bytes(sent), rate_s)
    frac = 1.0 if done else min(sent / total, 0.99)
    pct = "%3d%%" % int(frac * 100)
    shown_total = max(total, sent)
    size = "%s / %s" % (human_bytes(sent), human_bytes(shown_total))
    eta_s = "ETA " + (human_duration(eta) if eta is not None else "--:--:--")
    tail = "%s  %s  %s  %s" % (pct, size, rate_s, eta_s)
    room = width - len(label) - len(tail) - 8
    if width < 60 or room < 10:
        return "%s  %s" % (label, tail)
    bar_width = min(room, 40)
    full_ch, empty_ch = ("█", "░") if utf8 else ("#", "-")
    filled = int(round(frac * bar_width))
    bar = full_ch * filled + empty_ch * (bar_width - filled)
    return "%s  [%s]  %s" % (label, bar, tail)


class Progress:
    """Turns progress lines into a progress bar (on a terminal) and a final summary."""

    WINDOW = 10.0  # seconds of history for the speed average

    def __init__(self, console, label, total, show, clock=time.monotonic):
        self.console = console
        self.label = label
        self.total = total
        self.show = show
        self.clock = clock
        self.start = clock()
        self.sent = 0
        self.seen_progress = False
        self.samples = collections.deque()
        enc = (getattr(sys.stderr, "encoding", None) or "").lower()
        self.utf8 = enc.replace("-", "") == "utf8"

    def update(self, sent):
        now = self.clock()
        self.sent = sent
        self.seen_progress = True
        self.samples.append((now, sent))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.WINDOW:
            self.samples.popleft()
        if self.show:
            width = shutil.get_terminal_size((80, 24)).columns
            self.console.bar(format_progress(self.label, sent, self.total, self.rate(),
                                             self.eta(), width, self.utf8))

    def rate(self):
        if len(self.samples) < 2:
            return None
        (t0, b0), (t1, b1) = self.samples[0], self.samples[-1]
        if t1 - t0 <= 0:
            return None
        return (b1 - b0) / (t1 - t0)

    def eta(self):
        rate = self.rate()
        if not self.total or not rate or len(self.samples) < 3:
            return None
        return max(0, self.total - self.sent) / rate

    def summary(self):
        elapsed = self.clock() - self.start
        if self.seen_progress:
            sent = self.sent
            approx = ""
        else:  # finished before zfs printed any progress
            sent = self.total or 0
            approx = "~"
        avg = sent / elapsed if elapsed > 0 else 0
        return "%s  sent %s%s in %s (%s/s)" % (self.label, approx, human_bytes(sent),
                                               human_duration(elapsed), human_bytes(avg))


# --------------------------------------------------------------------------------------------
# Transfers


class TransferResult:
    def __init__(self, send_rc, recv_rc, send_err, recv_err):
        self.send_rc = send_rc
        self.recv_rc = recv_rc
        self.send_err = send_err.strip()
        self.recv_err = recv_err.strip()

    @property
    def ok(self):
        return self.send_rc == 0 and self.recv_rc == 0

    def describe(self):
        parts = []
        if self.send_rc != 0:
            parts.append("send exit %d%s" % (self.send_rc,
                                             (": " + self.send_err) if self.send_err else ""))
        if self.recv_rc != 0:
            parts.append("receive exit %d%s" % (self.recv_rc,
                                                (": " + self.recv_err) if self.recv_err else ""))
        return "; ".join(parts) or "ok"


def run_transfer(src, dst, send_args, recv_args, progress):
    """Pipe `zfs send` on src into `zfs receive` on dst. Both exit codes are checked.

    The data goes straight from one process to the other. snapsync only reads send's stderr
    (progress lines and errors) and receive's output.
    """
    send_argv = src.argv(send_args)
    recv_argv = dst.argv(recv_args)
    src.console.debug("  $ %s | %s" % (src.show(send_args), dst.show(recv_args)))
    send = subprocess.Popen(send_argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    try:
        recv = subprocess.Popen(recv_argv, stdin=send.stdout, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
    except OSError:
        send.kill()
        send.wait()
        raise
    send.stdout.close()  # receive owns the pipe now; send gets SIGPIPE if receive dies

    send_other = []
    recv_out = []

    def read_send():
        for raw in send.stderr:
            kind, value = parse_send_line(raw.decode("utf-8", "replace"))
            if kind == "progress":
                progress.update(value)
            elif kind in ("size", "estimate"):
                if not progress.total:
                    progress.total = value
            elif value.strip():
                send_other.append(value)

    def read_recv():
        for raw in recv.stdout:
            recv_out.append(raw.decode("utf-8", "replace").rstrip("\n"))

    threads = [threading.Thread(target=read_send, daemon=True),
               threading.Thread(target=read_recv, daemon=True)]
    for t in threads:
        t.start()
    recv_rc = recv.wait()
    send_rc = send.wait()
    for t in threads:
        t.join()
    send.stderr.close()
    recv.stdout.close()
    progress.console.clear_bar()
    return TransferResult(send_rc, recv_rc, "\n".join(send_other), "\n".join(recv_out))


# --------------------------------------------------------------------------------------------
# One job


class JobResult:
    def __init__(self, job):
        self.job = job
        self.status = "ok"  # ok, uptodate, warning, failed
        self.messages = []
        self.warnings = []

    def warn(self, msg):
        self.warnings.append(msg)
        if self.status in ("ok", "uptodate"):
            self.status = "warning"


def next_snapshot_name(taken, now):
    """@YYYYMMDD for the day's first snapshot, @YYYYMMDD-HHMMSS after that, then -2, -3, ..."""
    day = now.strftime("%Y%m%d")
    if day not in taken:
        return day
    base = now.strftime("%Y%m%d-%H%M%S")
    name, n = base, 2
    while name in taken:
        name = "%s-%d" % (base, n)
        n += 1
    return name


def common_base(src_snaps, dst_snaps):
    """The newest source snapshot (by createtxg) whose guid is also on the target."""
    dst_guids = {s.guid for s in dst_snaps}
    common = [s for s in src_snaps if s.guid in dst_guids]
    return common[-1] if common else None


class JobRunner:
    def __init__(self, cfg, job, opts, console, now=None):
        self.cfg = cfg
        self.job = job
        self.opts = opts
        self.console = console
        self.now = now or datetime.datetime.now
        self.src = Side(cfg, console, job, remote=False)
        self.dst = Side(cfg, console, job, remote=True)
        self.result = JobResult(job)
        self.sleep = time.sleep

    # -- helpers --

    def log(self, msg):
        self.console.log("  " + msg)

    def mutate(self, side, zfs_args):
        """Run a command that changes something. In --dry-run, only show it."""
        if self.opts.dry_run:
            self.log("would run: " + side.show(zfs_args))
            return None
        self.log("running: " + side.show(zfs_args))
        return side.run(zfs_args)

    def estimate(self, send_args):
        p = self.src.run(["send", "-n", "-v", "-P"] + send_args, check=False)
        if p.returncode != 0:
            self.console.debug("  size estimate failed: %s" % p.stderr.strip())
            return None
        return parse_estimate(p.stdout + "\n" + p.stderr)

    # -- main flow --

    def run(self):
        job = self.job
        self.console.log("")
        self.console.log("== %s" % job.label)
        try:
            self._run()
        except (JobError, ZfsError) as e:
            self.result.status = "failed"
            self.result.messages.append(str(e))
            self.log("FAILED: %s" % e)
        except OSError as e:
            self.result.status = "failed"
            self.result.messages.append("could not run a command: %s" % e)
            self.log("FAILED: could not run a command: %s" % e)
        for w in self.result.warnings:
            self.log("warning: %s" % w)
        return self.result

    def _run(self):
        job, src, dst = self.job, self.src, self.dst

        # 1. Preflight.
        if not src.exists(job.source):
            raise JobError("source dataset %s does not exist" % job.source)
        target_exists = self._target_exists()

        if target_exists:
            token = dst.resume_token(job.target)
            if token:
                self._handle_partial(token)
        elif self.opts.partial_resume or self.opts.partial_abort:
            self.log("no partial receive to deal with (target doesn't exist yet)")

        # 2-4. Snapshots on both sides, common base, divergence.
        src_snaps = src.snapshots(job.source)
        if not target_exists:
            return self._full_send(src_snaps)

        dst_snaps = dst.snapshots(job.target)
        base = common_base(src_snaps, dst_snaps)
        if base is None:
            raise JobError(
                "target %s exists but shares no snapshot with %s. snapsync never destroys or "
                "overwrites a target; sort this out by hand." % (job.target, job.source))
        if not dst_snaps or dst_snaps[-1].guid != base.guid:
            newer = [s.name for s in dst_snaps if s.createtxg > self._dst_txg(dst_snaps, base)]
            raise JobError(
                "target %s has diverged: its newest snapshot is @%s, but the newest snapshot it "
                "shares with the source is @%s (newer on target: %s). Receiving would need a "
                "rollback, which snapsync never does." % (
                    job.target, dst_snaps[-1].name if dst_snaps else "-", base.name,
                    ", ".join(newer) or "-"))
        self.log("common base: @%s" % base.name)

        # 5. Snapshot only when needed.
        new = self._pick_or_create_snapshot(src_snaps, dst_snaps)
        if new is None or new.guid == base.guid:
            self.log("up to date")
            self.result.status = "uptodate"
            self._ensure_holds(base.name)
            return

        # 6-8. Estimate, send, verify.
        flag = "-I" if job.intermediates else "-i"
        send_args = list(job.send_flags) + [flag, base.full, new.full]
        self._send(send_args, new, base_for_estimate=base)
        # 9. Holds.
        self._ensure_holds(new.name, previous=base.name)
        if self.result.status == "ok":
            self.result.messages.append("%s @%s" % ("would send" if self.opts.dry_run
                                                     else "sent", new.name))

    def _target_exists(self):
        try:
            if self.dst.exists(self.job.target):
                return True
        except ZfsError as e:
            if self.dst.remote and e.returncode == 255:
                raise JobError("cannot reach %s over ssh: %s" % (self.dst.host, e.stderr))
            raise
        return False

    @staticmethod
    def _dst_txg(dst_snaps, base):
        for s in dst_snaps:
            if s.guid == base.guid:
                return s.createtxg
        return -1

    def _handle_partial(self, token):
        job = self.job
        if self.opts.partial_resume:
            self.log("resuming the partial receive (--partial-resume)")
            self._resume(token)
            self.log("partial receive finished; continuing with a normal sync")
        elif self.opts.partial_abort:
            self.mutate(self.dst, ["receive", "-A", job.target])
            self.log("partial receive aborted (--partial-abort); continuing with a normal sync")
        else:
            raise JobError(
                "target %s has a partial receive left by an earlier run. Decide by hand: rerun "
                "with --job %s and --partial-resume to finish it, or --partial-abort to discard "
                "the half-received snapshot (complete snapshots are never touched)."
                % (job.target, job.target))

    def _pick_or_create_snapshot(self, src_snaps, dst_snaps):
        """The source snapshot to send: the latest one if nothing has changed since, else new."""
        job = self.job
        written = int(self.src.props(job.source, ["written"]).get("written", "1"))
        if src_snaps and written == 0:
            return src_snaps[-1]
        taken = {s.name for s in src_snaps} | {s.name for s in dst_snaps}
        name = next_snapshot_name(taken, self.now())
        args = ["snapshot", "-o", "%s=1" % SNAPSHOT_PROPERTY, "%s@%s" % (job.source, name)]
        if self.opts.dry_run:
            self.mutate(self.src, args)
            return Snapshot(job.source, name, "(new)", 1 << 62, 0, 0)
        self.mutate(self.src, args)
        for s in self.src.snapshots(job.source):
            if s.name == name:
                return s
        raise JobError("snapshot %s@%s was not found after creating it" % (job.source, name))

    def _full_send(self, src_snaps):
        job = self.job
        if not (job.allow_full or self.opts.initial):
            raise JobError(
                "target %s does not exist. A full send only happens with --initial or "
                "allow_full: true." % job.target)
        parent = job.target.rsplit("/", 1)[0] if "/" in job.target else None
        if parent is None or not self.dst.exists(parent):
            raise JobError("target's parent %s does not exist (is the pool imported?)"
                           % (parent or job.target))
        self.log("target doesn't exist: full send")
        new = self._pick_or_create_snapshot(src_snaps, [])
        send_args = list(job.send_flags) + [new.full]
        self._send(send_args, new, base_for_estimate=None, space_dataset=parent)
        self._ensure_holds(new.name)
        if self.result.status == "ok":
            self.result.messages.append("%sfull send of @%s" % (
                "would do a " if self.opts.dry_run else "", new.name))

    def _send(self, send_args, new, base_for_estimate, space_dataset=None):
        job = self.job
        # 6. Estimate and check space.
        if self.opts.dry_run and new.guid == "(new)":
            if base_for_estimate is not None:
                prop = "written@%s" % base_for_estimate.name
                est = int(self.src.props(job.source, [prop]).get(prop, "0") or 0)
            else:
                est = int(self.src.props(job.source, ["referenced"]).get("referenced", "0"))
            approx = "about "
        else:
            est = self.estimate(send_args)
            approx = ""
        self.log("estimated size: %s" % (approx + human_bytes(est) if est is not None
                                         else "unknown"))
        if est is not None:
            avail = int(self.dst.props(space_dataset or job.target, ["available"])
                        .get("available", "0"))
            if est > avail:
                raise JobError("not enough space on target: need about %s, %s available"
                               % (human_bytes(est), human_bytes(avail)))
            if job.warn_size and est > job.warn_size:
                self.result.warn("large send: %s (warn_size is %s)" % (
                    human_bytes(est), human_bytes(job.warn_size)))

        recv_args = ["receive", "-u", "-s", "-o", "readonly=on", job.target]
        if self.opts.dry_run:
            self.log("would run: %s | %s" % (self.src.show(["send", "-v", "-P"] + send_args),
                                             self.dst.show(recv_args)))
            return

        # 7. Send, with retries.
        self._transfer(["send", "-v", "-P"] + send_args, recv_args, est)
        # 8. Verify.
        self._verify(new)

    def _transfer(self, send_args, recv_args, estimate):
        """Run a transfer, retrying (or resuming) when it was cut off rather than rejected."""
        job = self.job
        attempt = 1
        while True:
            progress = Progress(self.console, job.source, estimate, self.opts.progress)
            self.log("running: %s | %s" % (self.src.show(send_args), self.dst.show(recv_args)))
            res = run_transfer(self.src, self.dst, send_args, recv_args, progress)
            if res.ok:
                self.log(progress.summary())
                if attempt > 1:
                    self.result.warn("transfer needed %d tries" % attempt)
                return
            self.log("transfer failed (try %d of %d): %s" % (attempt, job.retries,
                                                              res.describe()))
            # Was it cut off (retry) or rejected (fail now)?
            token, reachable = self._token_after_failure()
            ssh_dropped = self.dst.remote and (res.recv_rc == 255 or not reachable)
            if not token and not ssh_dropped:
                raise JobError("transfer rejected, not retrying: %s" % res.describe())
            if attempt >= job.retries:
                msg = "transfer failed after %d tries: %s" % (attempt, res.describe())
                if token:
                    msg += (". A partial receive is waiting on %s; rerun with --job %s and "
                            "--partial-resume or --partial-abort." % (job.target, job.target))
                raise JobError(msg)
            wait = job.retry_waits[min(attempt - 1, len(job.retry_waits) - 1)]
            self.log("retrying in %ds%s" % (wait, " (resuming)" if token else ""))
            self.sleep(wait)
            attempt += 1
            if token:
                send_args = ["send", "-v", "-P", "-t", token]
                recv_args = ["receive", "-u", "-s", job.target]
                estimate = self._resume_estimate(token)

    def _token_after_failure(self):
        """(resume token or None, whether the target could be asked at all)."""
        try:
            if not self.dst.exists(self.job.target):
                return None, True
            return self.dst.resume_token(self.job.target), True
        except ZfsError as e:
            if self.dst.remote and e.returncode == 255:
                return None, False
            raise

    def _resume_estimate(self, token):
        p = self.src.run(["send", "-n", "-v", "-P", "-t", token], check=False)
        if p.returncode != 0:
            return None
        return parse_estimate(p.stdout + "\n" + p.stderr)

    def _resume(self, token):
        """Finish a partial receive (for --partial-resume), with the usual retries."""
        est = self._resume_estimate(token)
        self.log("estimated size: %s" % (human_bytes(est) if est is not None else "unknown"))
        send_args = ["send", "-v", "-P", "-t", token]
        recv_args = ["receive", "-u", "-s", self.job.target]
        if self.opts.dry_run:
            self.log("would run: %s | %s" % (self.src.show(send_args), self.dst.show(recv_args)))
            raise JobError("dry run stops here: the rest depends on the resumed receive")
        self._transfer(send_args, recv_args, est)
        self._ensure_readonly()

    def _ensure_readonly(self):
        # A resumed receive can't take -o, so set readonly afterwards if it isn't already.
        value = self.dst.props(self.job.target, ["readonly"]).get("readonly")
        if value != "on":
            self.mutate(self.dst, ["set", "readonly=on", self.job.target])

    def _verify(self, new):
        job = self.job
        if self.dst.resume_token(job.target):
            raise JobError("target still has a partial receive after the transfer")
        dst_snaps = self.dst.snapshots(job.target)
        if not dst_snaps or dst_snaps[-1].guid != new.guid:
            raise JobError("verify failed: target's newest snapshot is %s, expected @%s (guid %s)"
                           % (dst_snaps[-1].full if dst_snaps else "none", new.name, new.guid))
        self._ensure_readonly()
        self.log("verified: target is at @%s" % new.name)

    def _ensure_holds(self, keep, previous=None):
        """Hold `keep` on both sides, then release our tag from every other snapshot.

        The new hold is taken before any release, so the base is never left unheld. A failed
        release only leaves an extra hold, which the next run tidies up, so it's a warning.
        """
        job, tag = self.job, self.job.hold_tag
        if self.opts.dry_run and previous is not None:
            # The new snapshot doesn't exist in a dry run; just show what would happen.
            for side, ds in ((self.src, job.source), (self.dst, job.target)):
                self.log("would run: " + side.show(["hold", tag, "%s@%s" % (ds, keep)]))
                self.log("would run: " + side.show(["release", tag, "%s@%s" % (ds, previous)]))
            return
        for side, ds in ((self.src, job.source), (self.dst, job.target)):
            if self.opts.dry_run and not side.exists(ds):
                self.log("would run: " + side.show(["hold", tag, "%s@%s" % (ds, keep)]))
                continue
            snaps = side.snapshots(ds)
            holds = side.holds(snaps)
            if keep not in holds:
                if self.opts.dry_run:
                    self.log("would run: " + side.show(["hold", tag, "%s@%s" % (ds, keep)]))
                    continue
                raise JobError("snapshot %s@%s is missing" % (ds, keep))
            if tag not in holds[keep]:
                self.mutate(side, ["hold", tag, "%s@%s" % (ds, keep)])
        for side, ds in ((self.src, job.source), (self.dst, job.target)):
            if self.opts.dry_run and not side.exists(ds):
                continue
            snaps = side.snapshots(ds)
            for name, tags in side.holds(snaps).items():
                if name != keep and tag in tags:
                    try:
                        self.mutate(side, ["release", tag, "%s@%s" % (ds, name)])
                    except ZfsError as e:
                        self.result.warn("could not release hold on %s@%s: %s"
                                         % (ds, name, e.stderr))


# --------------------------------------------------------------------------------------------
# Notifications


def notify(cfg, console, title, message, priority, opener=None):
    """Send one Pushover message. A failure is logged and never changes the exit code."""
    if not cfg.pushover_credentials:
        return False
    opener = opener or urllib.request.urlopen
    try:
        token, user = load_pushover_credentials(cfg.pushover_credentials)
    except (OSError, ConfigError) as e:
        console.log("pushover: cannot load credentials: %s" % e)
        return False
    if len(message) > 1024:
        message = message[:1000].rstrip() + "\n... (see cron mail)"
    data = urllib.parse.urlencode({
        "token": token, "user": user, "title": title[:250], "message": message,
        "priority": str(priority), "monospace": "1",
    }).encode()
    try:
        with opener(urllib.request.Request(PUSHOVER_URL, data=data), timeout=30) as resp:
            body = json.loads(resp.read().decode() or "{}")
        if body.get("status") != 1:
            console.log("pushover: unexpected reply: %s" % body)
            return False
        return True
    except urllib.error.HTTPError as e:
        console.log("pushover: HTTP %d: %s" % (e.code, e.read().decode("utf-8", "replace")[:300]))
    except (urllib.error.URLError, OSError, ValueError) as e:
        console.log("pushover: could not send: %s" % e)
    return False


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def report(cfg, console, results, always=False, dry_run=False):
    """Send one Pushover message for the run.

    Normally only failures and warnings are sent (as `notify_on` says). With `always`
    (--notify-always) the final status is sent whatever it is: priority 1 if a job failed, 0 for
    warnings, and -1 (quiet) when everything is fine.
    """
    failed = [r for r in results if r.status == "failed"]
    warned = [r for r in results if r.warnings]
    want_fail = failed and "failure" in cfg.notify_on
    want_warn = warned and "warning" in cfg.notify_on
    if not (always or want_fail or want_warn):
        return
    if always and not cfg.pushover_credentials:
        console.log("--notify-always: no pushover section in the config; nothing sent")
        return
    host = socket.gethostname()
    parts = []
    if failed:
        parts.append("%d failed" % len(failed))
    if warned:
        parts.append(plural(len(warned), "warning"))
    if not parts:
        parts.append("all %d ok" % len(results) if len(results) > 1 else "ok")
    title = "snapsync on %s: %s%s" % (host, ", ".join(parts), " (dry run)" if dry_run else "")
    lines = []
    for r in failed:
        lines.append("FAILED %s: %s" % (r.job.label, "; ".join(r.messages)))
    for r in warned:
        lines.append("warning %s: %s" % (r.job.label, "; ".join(r.warnings)))
    if always:
        for r in results:
            if r.status in ("ok", "uptodate"):
                lines.append("%s %s%s" % (r.status, r.job.label,
                                          (": " + "; ".join(r.messages)) if r.messages else ""))
    priority = 1 if failed else 0 if warned else -1
    notify(cfg, console, title, "\n".join(lines), priority)


# --------------------------------------------------------------------------------------------
# Main


def parse_args(argv):
    p = argparse.ArgumentParser(
        description="Snapshot ZFS datasets and send the changes to a backup target.")
    p.add_argument("-c", "--config", default=DEFAULT_CONFIG,
                   help="config file (default: %(default)s)")
    p.add_argument("--dry-run", action="store_true",
                   help="show what would be done; change nothing")
    p.add_argument("--initial", action="store_true",
                   help="allow full sends for targets that don't exist yet")
    p.add_argument("--job", metavar="NAME",
                   help="only run jobs whose source or target dataset is NAME")
    p.add_argument("-v", "--verbose", action="store_true", help="show every zfs command")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--partial-resume", action="store_true",
                   help="finish a partial receive left by an earlier run (needs --job)")
    g.add_argument("--partial-abort", action="store_true",
                   help="discard a partial receive left by an earlier run (needs --job)")
    p.add_argument("--notify-always", action="store_true",
                   help="send the final status to Pushover even when everything succeeded "
                        "(also works with --dry-run, to test notifications)")
    g2 = p.add_mutually_exclusive_group()
    g2.add_argument("--progress", dest="progress", action="store_true", default=None,
                    help="always show the progress bar")
    g2.add_argument("--no-progress", dest="progress", action="store_false",
                    help="never show the progress bar")
    opts = p.parse_args(argv)
    if (opts.partial_resume or opts.partial_abort) and not opts.job:
        p.error("--partial-resume and --partial-abort need --job")
    if opts.progress is None:
        opts.progress = sys.stderr.isatty()
    return opts


def select_jobs(cfg, name):
    if not name:
        return cfg.jobs
    return [j for j in cfg.jobs if name in (j.source, j.target)]


def main(argv=None, now=None, sleep=None):
    try:
        opts = parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as e:
        return EXIT_CONFIG if e.code else EXIT_OK
    console = Console(verbose=opts.verbose)

    try:
        cfg = load_config(opts.config)
    except ConfigError as e:
        console.log("snapsync: config error: %s" % e)
        return EXIT_CONFIG

    jobs = select_jobs(cfg, opts.job)
    if not jobs:
        console.log("snapsync: no job matches %r" % opts.job)
        return EXIT_CONFIG
    if (opts.partial_resume or opts.partial_abort) and len(jobs) > 1:
        console.log("snapsync: --job %s matches %d jobs; name the target dataset instead"
                    % (opts.job, len(jobs)))
        return EXIT_CONFIG

    try:
        lock_file = open(cfg.lock, "a")
    except OSError as e:
        console.log("snapsync: cannot open lock file %s: %s" % (cfg.lock, e))
        return EXIT_CONFIG
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        console.log("snapsync: another run holds %s; exiting" % cfg.lock)
        return EXIT_CONFIG

    try:
        if opts.dry_run:
            console.log("snapsync: dry run, nothing will be changed")
        results = []
        for job in jobs:
            runner = JobRunner(cfg, job, opts, console, now=now)
            if sleep is not None:
                runner.sleep = sleep
            results.append(runner.run())

        console.log("")
        console.log("== summary")
        for r in results:
            detail = "; ".join(r.messages + r.warnings)
            console.log("  %-8s %s%s" % (r.status, r.job.label, (": " + detail) if detail else ""))
        if opts.notify_always or not opts.dry_run:
            report(cfg, console, results, always=opts.notify_always, dry_run=opts.dry_run)
        return EXIT_FAILED if any(r.status == "failed" for r in results) else EXIT_OK
    finally:
        lock_file.close()


if __name__ == "__main__":
    sys.exit(main())

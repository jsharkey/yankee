# snapsync: design notes

`snapsync.py` snapshots chosen ZFS datasets and sends the changes to a backup target: another local
pool, or a pool on a remote host over ssh. This document is its design and plan.

**Status (2026-12-10):** the first version of `snapsync.py` is written. It passes its tests against a
simulated `zfs` (`tests/fakezfs.py`), but **it hasn't run against real ZFS yet**. Steps 4 and 5 of the
[implementation plan](#implementation-plan) come next.

The design choices are listed under [Decisions](#decisions). Where the first version differs from or
adds to this design, it's listed under [Implementation notes](#implementation-notes-first-version).
Things only a real pool can confirm are under
[To verify on real ZFS](#to-verify-on-real-zfs).

**Using it:**

```bash
apt install python3-yaml
install -m 755 snapsync.py /usr/local/sbin/snapsync
mkdir -p /etc/snapsync && cp snapsync.example.yaml /etc/snapsync/snapsync.yaml
snapsync --dry-run
```

Run the tests from this folder with `python3 -m unittest discover -s tests`.

**Requirements:** Python 3.9 or newer (the tests pass on 3.9 through 3.13), OpenZFS, and optionally
PyYAML. It runs on Linux and FreeBSD.

**On TrueNAS** (CORE is FreeBSD, SCALE is Debian):
- **Where to put it:** keep the script and config on a pool dataset, for example
  `/mnt/tank/scripts/`. TrueNAS replaces its system files on every update, so anything copied into
  `/usr/local` or `/etc` disappears.
- **Scheduling:** schedule it in the web UI's Cron Jobs page, not with `crontab -e`, which also doesn't
  survive updates. Run it as root, with the interpreter's full path so cron's `PATH` doesn't matter:
  `/usr/local/bin/python3 /mnt/tank/scripts/snapsync.py -c /mnt/tank/scripts/snapsync.yaml` on CORE,
  `/usr/bin/python3` on SCALE.
- **PyYAML:** check whether it's there with `python3 -c "import yaml"`. If it isn't, don't try to
  install packages on the appliance; write the config as JSON instead.
- **Paths:** `zfs: /sbin/zfs` and `ssh: /usr/bin/ssh` (the defaults) are right on both. The default
  lock, `/var/run/snapsync.lock`, exists on both too.

## Goal

Back up a handful of chosen ZFS datasets to a second ZFS target, which is either another local pool or a
pool on a remote host over ssh, while sending as little data as possible.

**Being paranoid about data loss comes first.** The tool never destroys snapshots, never rolls a dataset back,
and never overwrites a target it doesn't fully understand. When anything looks off it stops that job, keeps
going with the other jobs, and notifies us.

The first example job is `foo/test` → `bar/foo/test`, both local.

## Pitfalls this design avoids

Snapshot-and-send scripts tend to go wrong in the same ways. Each of these shapes a decision below:

| Pitfall | How snapsync avoids it |
|---|---|
| Picking the common base by sorting snapshot names alphabetically, so a manual `@pre-upgrade` beats `@20261208` | Match snapshots by **`guid`** and order them by **`createtxg`**. Names are only labels. |
| Treating two snapshots with the same name as the same snapshot | Matching by guid: a same-named snapshot with different contents is never a base. |
| `recv -F`, which silently rolls the target back | Never use `-F`. Set the target to `readonly=on` so it can't drift. |
| Crashing when nothing is shared or the target is missing | Make the first full send explicit. If nothing is shared, refuse and notify. |
| One error ending the whole run | Each job gets its own `try`. At the end, print a summary and exit non-zero if any job failed. |
| `shell=True` with string formatting, and a `zfs` path that differs between commands (cron's `PATH` often lacks `/sbin`) | Build argv lists, use one configured `zfs` path, and quote remote commands with `shlex.quote`. |
| A shell `send \| recv` pipeline that hides a failed send | Two `Popen` processes, both exit codes checked. |
| Swallowing errors with a bare `except: pass` | Errors are reported, never swallowed. |
| Overlapping cron runs | `fcntl.flock` on a lock file, so overlapping runs exit cleanly. |
| Failing silently | Pushover on failure, plus a summary that cron can mail. |

## Core algorithm (per job)

A job is exactly one dataset; child datasets aren't included (see [Decisions](#decisions)).

1. **Preflight checks.**
   - The source dataset exists.
   - The target host can be reached, and the target pool is imported.
   - If the target has a `receive_resume_token`, an earlier run left a partial receive behind. **Fail this
     job and notify**, unless you've passed `--partial-resume` or `--partial-abort`. See
     [Interrupted transfers](#interrupted-transfers).
2. **List snapshots on both sides.**
   `zfs list -H -p -t snapshot -o name,guid,createtxg,creation -s createtxg -d 1 <dataset>`
   Use `-H -p` so the output is machine-readable. `-d 1` keeps it to this dataset only.
3. **Find the common base.** This is the source snapshot with the highest `createtxg` whose `guid` also
   exists on the target.
4. **Check the target hasn't diverged.** The target's newest snapshot must *be* the common base, matched by
   guid. If the target has snapshots newer than the base that the source doesn't have, an incremental
   receive would need `-F` or a rollback, and both destroy data. So **refuse and notify.** No automatic fix.
5. **Snapshot only when needed.**
   - If the source's `written` property is 0 (nothing changed since its latest snapshot), and that latest
     snapshot is already the common base, there's nothing to do. Report "up to date".
     This keeps snapshots from piling up when nothing changed, which matters because we never delete any.
   - Otherwise take a new snapshot (naming below).
6. **Estimate the size.** Run `zfs send -nP -i @base @new` and parse the `size` line.
   - Log the estimate and include it in notifications.
   - Check it against the target pool's free space.
   - Optionally alert when it's much larger than usual. A sudden huge delta can be an early sign of
     ransomware or a runaway process. This only warns; it doesn't block. Old snapshots on the target stay
     safe whatever happens. (First version: a fixed `warn_size` threshold per job.)
7. **Send.** `zfs send [flags] -i @base @new` piped into `zfs receive -u -s -o readonly=on <target>`, where
   the receive runs locally or through ssh.
   - `-u`: don't mount the received dataset.
   - `-s`: make an interrupted receive resumable.
   - If the transfer dies partway, retry it within the same run (up to 3 tries). See
     [Interrupted transfers](#interrupted-transfers).
   - On an interactive terminal, show live progress. See [Progress](#progress).
8. **Verify.** List the target's snapshots again and confirm its newest `guid` equals the new source
   snapshot's `guid`. Only then count the job as a success.
9. **Move the hold to the new base (proposed).** Hold the new common snapshot on both sides, then release
   the hold on the old one. See [Holds](#holds-protecting-the-common-base).

### First full send

If the target dataset **doesn't exist**, send the newest source snapshot in full:
`zfs send [flags] src@snap | zfs receive -u -s -o readonly=on target`.
Only do this when the job's config allows it (`allow_full: true`), or when the tool is run with
`--initial`. A full send of a big dataset should never happen by accident.

If the target **exists but shares no snapshot** with the source, **always refuse.** The tool never
offers to destroy and re-send.

## Interrupted transfers

Every receive uses `-s`. If the stream dies partway (ssh drops, the sender is killed, the box reboots),
the target keeps what it already got and records a `receive_resume_token` on the target dataset.
`zfs send -t <token>` then sends only the rest.

### Retries within one run

When a send fails, the tool looks at the target to decide what to do:

1. **The target now has a resume token.** The transfer broke partway. Wait, then resume with
   `zfs send -t <token> | zfs receive -s ...`.
2. **No resume token, and ssh exited with 255** (couldn't connect, or the connection dropped before any
   data was stored). Wait, then retry the original send.
3. **Anything else** means the receive was rejected rather than cut off: for example, the target diverged,
   ran out of space, or refused permission. Retrying won't help, so **fail at once** and notify.

- **Tries:** 3 attempts in total by default, set by `retries:` in the config (globally or per job). The
  wait between them grows: 30 s, then 2 min.
- **After the last failed try:** the job fails and Pushover gets the error, including the fact that a
  partial receive is now waiting on the target.
- **Each retry is logged**, and a run that succeeded only after retrying counts as a warning, so a flaky
  link shows up before it becomes a failure.

### Partial state found by a later run

If a run starts and finds a resume token already on a target, an earlier run gave up (or was killed). The
tool **doesn't guess.** It fails that job with an error explaining the two choices, and keeps going with
the other jobs. You then pick one by hand:

- **`--partial-resume`:** finish the interrupted transfer with `zfs send -t <token>`, verify it, and then
  continue with a normal sync in the same run.
  - This fails if the source snapshot that the partial receive came from no longer exists. Then the only
    way forward is `--partial-abort`.
- **`--partial-abort`:** run `zfs receive -A <target>` to throw away the partial receive, then sync as
  normal from the common base.
  - This only discards the half-received data of a snapshot the target never finished getting. Every
    complete snapshot on the target stays untouched.
  - It's called "abort" rather than "ignore" because there's no way to leave the partial state in place and
    carry on, because ZFS refuses any new receive into that dataset until the partial state is resumed or
    aborted.

Both flags **require `--job`**, so the decision is made per dataset, never for every job at once.

## Holds: protecting the common base

### What `zfs hold` does

- `zfs hold <tag> <snapshot>` attaches a named tag to a snapshot. A snapshot can carry several tags.
- While a snapshot has **any** hold, `zfs destroy` refuses to delete it, with "dataset is busy". So does
  anything that would delete it on the way:
  - `zfs destroy -r` on the parent dataset
  - `zfs rollback -r` past it
  - a `zfs receive -F` that would need to delete it
- `zfs holds <snapshot>` lists the tags; `zfs release <tag> <snapshot>` removes one. Once the last hold is
  gone, the snapshot behaves normally again.
- `zfs destroy -d` on a held snapshot marks it for deletion instead of failing. It's deleted when the last
  hold is released.
- Holds are tiny bits of metadata. They don't use extra space beyond what the snapshot already keeps.

### Why it matters for us

- **Incremental sends depend on one snapshot:** the newest snapshot that both sides share. If it
  disappears from *either* side, the next run has no common base and can only do a full send. The design
  also refuses to do that on its own, so the job would stop until someone dealt with it.
- **For a big dataset, that full send could mean days of traffic.** It's the worst outcome short of
  losing data.
- **Ways that snapshot could disappear:**
  - a cleanup script we write later
  - a manual `zfs destroy -r foo/test@%` range or an unlucky glob
  - another snapshot tool's pruning
  - someone tidying up the backup pool
- **A hold turns each of those into a loud error** instead of a silent break in the chain.

### How snapsync would use holds

- **Tag:** use a fixed tag per target, for example `snapsync_bar_foo_test`. If one source is ever backed
  up to two targets, each target's base is held on its own. (See the
  [implementation notes](#implementation-notes-first-version) for the exact format.)
- **After a successful, verified sync:**
  1. Hold the new common snapshot, on the source and on the target.
  2. Then release our tag from the old base, on both sides.
  - Taking the new hold before releasing the old one means there's never a moment with no base held.
- **If a release fails**, two snapshots stay held. That's harmless. The next run releases any of our tags
  that aren't on the current base.
- **On the first run**, existing snapshots have no holds yet. Once the common base is found, it gets held.
- **Remote targets** need `hold` and `release` included in the backup user's `zfs allow` permissions.

### What holds don't protect against

- Root running `zfs release` and then `zfs destroy` on purpose.
- `zpool destroy`, or a failed disk or pool.

A hold is a guardrail against mistakes, not a security boundary.

## Snapshot naming

**Existing snapshots.** Because the common base is matched by guid, any snapshot that exists on both
sides is a valid base, whatever its name and whoever made it. So snapsync can take over a dataset pair
that was already being replicated some other way and carry on incrementally, with no full re-send.

**Scheme:**
- The first snapshot of a day is `@YYYYMMDD`.
- Any later snapshot that day is `@YYYYMMDD-HHMMSS`, for example `@20261209-153012`.
- If that name is somehow taken too (for example during the repeated hour when DST ends), add `-2`, `-3`,
  and so on.

Sorting by name still works: `20261209` < `20261209-153012` < `20261210`. But the logic never depends on
name order.

**Tagging.** Set a user property when creating each snapshot: `zfs snapshot -o snapsync:created=1 ...`.
Two reasons:
- Later tooling, such as a cleanup script, can tell our snapshots from manual ones without parsing names.
- The property survives send and receive, so the target's copies carry the tag too.

**Alternative considered:** a prefix such as `@snapsync-20261209T153012`. It's more explicit, but it
makes names longer, and the plain date matches a common convention. The user property gives the same
"this is ours" signal.

**Time zone:** use local time, so names match what you'd expect. Ordering comes
from `createtxg`, so DST and clock changes can't confuse the logic.

## Brainstorm: a "cheapest path" through snapshots

**Short version:** to reach the newest state, one `-i` from the **newest** common snapshot is always the
cheapest option. A search through possible paths can't do better.

Why:
- **Picking an older base never helps.** The blocks changed since an older base are a superset of the
  blocks changed since a newer one.
- **Hopping through intermediate snapshots never helps.** A chain `a→b→c` sends every block that changed
  in either stretch. A block written in `a→b` and then overwritten in `b→c` is sent twice. The direct
  `a→c` sends it once.
- **Receiving forces a linear order.** A target can only receive an incremental starting from its own
  newest snapshot (without rolling back). So there isn't really a tree to search: there's one chain,
  starting at the target's head.

Where intermediate snapshots *do* matter is **restore points on the target**:
- `zfs send -I @base @new` sends every snapshot in between, so the target gets the full history.
  It costs more traffic, but less than you'd expect: blocks that are still live are only sent once.
- This could be a per-job option, `intermediates: true`, off by default to match the "latest only" goal.

**Quick cost estimates** if we ever want them:
- `zfs get -Hp written@<base> <dataset>@<snap>` is almost instant. It's the bytes written between the
  two snapshots, which is close to the incremental size.
- `zfs send -nP` is a dry run. It's more accurate but slower.

Either could feed a "what would `-I` cost compared with `-i`" report, without building a full planner.

## Local vs remote targets

Treat a target as a pair: a `host` (missing means local) and a `dataset`. Every target-side `zfs`
command goes through one helper. Locally it runs argv directly; remotely it runs
`ssh <opts> host -- <shlex-quoted argv>`.

- **ssh options:** `-o BatchMode=yes` (never prompt), `-o ConnectTimeout=...` and `-o Compression=yes` or `no`
  (see [Compression](#compression)). Optionally a dedicated key.
- **Send flags (per job):**
  - `-c` sends blocks as they're compressed on disk. It's on by default, for local and remote targets
    alike; see [Compression](#compression).
  - `-L` and `-e` allow large blocks and embedded data.
  - `-w` is a raw send, for **encrypted** datasets. The data stays encrypted in transit and on the
    target, and the target never needs the key. This is a strong option for a remote backup we don't
    fully trust.
- **Optional buffering:** pipe through `mbuffer` to smooth out a bursty send on a slow link. This is
  future work. Progress display doesn't need it (see [Progress](#progress)).

### Compression

`zfs send -c` **doesn't compress anything.** It sends each block exactly as it's already stored on disk:
compressed if the source dataset uses compression, raw otherwise. Without `-c`, ZFS decompresses every
block to send it, and the receiving side compresses it again to store it.

- **Local target:** use `-c`. It's *less* work than leaving it off, because it skips decompressing and
  recompressing every block. Both pools are in the same box, so there's no bandwidth to save, but the
  CPU saving is real.
- **ssh target:** use `-c`. On top of the CPU saving, the stream is smaller, by about the dataset's
  `compressratio`.
- **ssh's own compression: per dataset, off by default** (decided 2026-12-10, replacing "always on").
  Each job sets `ssh_compression: true` or `false`, and the default is `false`. snapsync always passes
  `-o Compression=yes` or `no` explicitly, so the user's own ssh config can't change it.
  - **When to turn it on:** compressible data over a slow (WAN) link. Rough estimate for 75 Mbps:
    about 2x faster for data that compresses 2:1, because zlib keeps up with that speed easily.
  - **When to leave it off:** a fast (LAN) link, where single-threaded zlib (about 30-60 MB/s) is slower
    than a 750 Mbps link (about 94 MB/s), and data that doesn't compress, such as MP4s.
  - **Where it helps:** blocks that ZFS stores uncompressed. That covers datasets with
    `compression=off`, older blocks written before compression was turned on, and the stream's own
    metadata.
  - **The cost:** on blocks that are already compressed it gains little, and it's single-threaded zlib,
    which can cap speed on a fast link.
  - **Better still, for compressible data:** turn on `lz4` or `zstd` on the source dataset. Then `-c`
    sends compressed blocks at almost no CPU cost, on any link.
- **The trade-off with `-c`:** the target keeps blocks in the *source's* compression algorithm, so a
  different `compression` setting on the target (for example a heavier zstd level for archives) isn't
  applied to received blocks. That's fine for us. If we ever wanted it, that job would leave out `-c`
  and pay the CPU cost.
- **When `-c` doesn't help:** if the source dataset has `compression=off`, `-c` changes nothing. The
  better fix is to turn compression on at the source (`lz4` or `zstd`). That only affects newly written
  blocks, and new snapshots will carry them.
- **Raw sends:** `-w` (for encrypted datasets) also sends blocks exactly as they're stored, so it gets
  the same benefit.
- **Check before relying on it:** `zfs get compression,compressratio foo/test` shows whether there's
  anything to gain.
- **ssh cipher (later, if CPU-bound):** the ssh encryption itself can cap speed on fast links. If a remote
  send is CPU-bound, try `-o Ciphers=aes128-gcm@openssh.com`, which is fast on CPUs with AES-NI.

### Least privilege

- **Least privilege (later):** instead of root over ssh, give a backup user permissions with
  `zfs allow`:
  - remote: `zfs allow backup receive,create,mount,hold,release,userprop bar/foo`
  - local: `zfs allow <user> send,snapshot,hold,release,userprop foo/test`

## Configuration (YAML)

The config is loaded with `yaml.safe_load`. PyYAML (`apt install python3-yaml`) is the only dependency,
and an optional one: without it, snapsync reads the config as JSON instead. JSON is a subset of YAML, so
a JSON config works with or without PyYAML. That's handy on appliances where installing packages isn't
an option.

```yaml
# /etc/snapsync/snapsync.yaml
zfs: /sbin/zfs            # one path, used everywhere
lock: /var/run/snapsync.lock

pushover:
  # The token and user key live in a separate 0600 file, never in this YAML or in git.
  credentials: /etc/snapsync/pushover.env   # PUSHOVER_TOKEN=..., PUSHOVER_USER=...
  notify_on: [failure, warning]             # no success heartbeat, by decision

defaults:
  send_flags: [-c, -L, -e]
  allow_full: false
  intermediates: false
  retries: 3
  ssh_compression: false     # per job; only used for jobs with a host

jobs:
  - source: foo/test
    target: bar/foo/test          # local pool

  # A remote example, for later:
  # - source: foo/a
  #   target: baz/foo/a
  #   host: backup@remotehost
  #   port: 2222                       # optional: ssh on a non-standard port
  #   send_flags: [-w]                 # raw send of an encrypted dataset
```

When loading, check everything strictly: unknown keys are an error, every dataset name must match
`^[A-Za-z0-9_.:/-]+$`, and no two jobs may share a target. A bad config fails the whole run, loudly and
with a notification.

## Notifications (Pushover)

Pushover has a simple REST API: one form-encoded `POST` to `https://api.pushover.net/1/messages.json` with:
- `token`: the application token
- `user`: your user or group key
- `message`
- optionally `title`, `priority`, `url`, `monospace=1`

A success returns JSON with `"status": 1`. Python's `urllib.request` covers this, so we need no extra
library. The exact fields still need checking against Pushover's docs.

- **Priorities:**
  - `0` for warnings (large delta, resumed transfer)
  - `1` for failures (diverged target, send failed, config error)
- **One message per run**, not one per job, so a bad night doesn't flood your phone.
- **A failed notification is logged but never hides the real exit code.**
- **No success heartbeat** (decided). Successful runs send nothing.
- **Staleness check:** dropped in the first version. Each run already either brings the target up
  to date and verifies it, or fails and notifies, so a run can't "succeed" without moving the target
  forward. A static dataset (such as an archive) would also set off a false alarm, because its
  newest snapshot rightly stays old.
- **Accepted risk:** if cron stops running snapsync, or the box is down, nothing is sent at all.

## Progress

When snapsync runs on an interactive terminal it should show a live progress line for each send:
bytes sent against the estimate, the percentage, the current rate and an ETA. Under cron it shows none.

### Options

- **`zfs send -v` (built in, chosen).** OpenZFS prints the estimated stream size up front, then a line
  once a second with the elapsed time, the bytes sent so far and the snapshot name. All of this goes to
  stderr. With `-P` the lines are tab-separated, so they're easy to parse.
  - **Overhead:** none to speak of. It reads a counter once a second; the data itself doesn't pass
    through anything extra, so stdout still goes straight into `zfs receive`.
- **`zfs receive -v`:** only prints a line at the start and a summary at the end ("received 1.2G stream
  in 30 seconds (40M/sec)"). There's no live progress, but the summary is useful for the log.
- **`pv` or `mbuffer` in the pipe:** they show the rate, and `pv -s <estimate>` shows a percentage and an
  ETA too.
  - **Overhead:** every byte gets copied through one more process. `pv` manages several GB/s on a modern
    CPU, so a disk- or network-bound send barely notices, but it's an extra package and some CPU we
    don't need.
  - `mbuffer` really earns its place for buffering over ssh, not for progress.

### How snapsync would do it

1. Run every send as `zfs send -v -P ...`, including resumed `zfs send -t` sends. snapsync reads
   the send's stderr in a background thread.
2. **Progress lines:** lines in the progress format update the in-memory progress. Every other stderr line
   is kept as error text for the log and notifications.
3. **On a terminal** (`sys.stderr.isatty()`), redraw a one-line progress bar about once a second. See
   [Progress bar](#progress-bar). `--progress` and `--no-progress` override the terminal check.
4. **Not on a terminal** (cron): no live output. When each send finishes, log one summary line with the
   bytes sent, the time taken and the average rate, so cron mail shows how big each night's delta was.
5. `--dry-run` shows only the estimate.

**Caveat:** with `-c` (compressed send) the counts are bytes in the stream, which is compressed data,
not the logical data size. The estimate counts the same way, so the percentage still works.

### Progress bar

It's one line on stderr, redrawn in place with `\r`, written by snapsync itself with no extra library:

```
foo/test  [██████████░░░░░░░░░░░░░░░░░░]  35%  1.2 GiB / 3.4 GiB  110 MiB/s  ETA 0:00:20
```

- **Size:** bytes sent so far and the total, in binary units (KiB, MiB, GiB, TiB). The total is the
  `zfs send -nP` estimate from step 6.
- **Percent:** sent ÷ estimate. The estimate can be a little off, so the bar holds at 99% until the send
  actually finishes. If the bytes go past the estimate, the size shows the real count.
- **Speed:** averaged over the last ~10 seconds of progress lines, so it doesn't jump around every second.
- **ETA:** what's left of the estimate ÷ the averaged speed, as `H:MM:SS`. It shows `--:--:--` until
  there are a few seconds of data.
- **Width:** fits the terminal (`shutil.get_terminal_size`). The bar shrinks first; below about 60
  columns it's dropped and only the numbers remain.
- **Characters:** `█` and `░` when the terminal's encoding is UTF-8, `#` and `-` otherwise.
- **No estimate** (for example if a resumed `-t` send can't produce one): no bar, percentage or ETA, just
  the bytes sent and the speed.
- **When the send finishes:** the bar line is replaced with a normal log line:
  `foo/test  sent 3.4 GiB in 0:00:31 (112 MiB/s)`.
  This is the same summary line that's logged under cron.
- **Errors:** if the send fails, the bar line is cleared first, so the error message isn't tangled up
  with it.

## Command line (sketch)

```
snapsync.py [-c CONFIG] [--dry-run] [--initial] [--job SOURCE] [-v]
            [--partial-resume | --partial-abort] [--progress | --no-progress]
            [--notify-always]
```

- `--dry-run` prints every command it would run, plus the size estimates, and changes nothing. This is
  the first thing to run against real data.
- `--initial` allows full sends for jobs whose target doesn't exist yet.
- `--job` limits the run to one job.
- `--partial-resume` and `--partial-abort` decide what to do with a partial receive left by an earlier
  run. They need `--job`. See [Interrupted transfers](#interrupted-transfers).
- `--notify-always` sends the run's final status to Pushover even when everything succeeded. It's off
  by default. The priority is 1 if a job failed, 0 for warnings, and -1 (quiet, no sound) when all is
  well; the message lists every job. It also works with `--dry-run`, which makes it a handy way to test
  the Pushover setup (the title then says "(dry run)").
- `--progress` and `--no-progress` force the live progress line on or off. By default it's on only when
  stderr is a terminal. See [Progress](#progress).
- **Exit codes:**
  - `0`: everything is up to date
  - `1`: at least one job failed
  - `2`: config or lock error

Logs go to stdout/stderr (cron mail) and optionally syslog.

## Implementation plan

1. ~~Write `snapsync.py`: a single file, standard library plus PyYAML.~~ Done 2026-12-10.
2. ~~Add `snapsync.example.yaml` next to it, with the `foo/test` → `bar/foo/test` job.~~ Done.
3. ~~Add unit tests with a fake `zfs` runner~~ Done: `tests/test_snapsync.py`, with `tests/fakezfs.py`
   and `tests/fakessh.py`. `fakessh.py` can also cut a connection partway through a stream, the way
   a real drop does: the remote receive keeps its partial state, the local send gets a broken pipe and
   ssh exits 255. Tests use that for one drop, two drops in a row, a drop before any data, and running
   out of retries followed by `--partial-resume` or `--partial-abort`. The tests cover:
   - picking the common base, including when the same name has different guids on each side
   - a diverged target
   - a missing target, with and without `allow_full`
   - nothing changed
   - naming collisions
   - `send` or `recv` failing partway, the retry decisions, and a rejected receive that must not be
     retried
   - a partial receive found at startup, with no flag, `--partial-resume` and `--partial-abort`
   - moving holds, including a failed release
   - parsing `zfs send -vP` output: progress lines, plus error lines mixed in with them
   - progress-bar formatting: units, holding at 99%, no estimate, a narrow terminal, and the ASCII
     fallback
4. Test for real on file-backed pools. Make two throwaway pools on sparse files
   (`truncate -s 1G; zpool create`) and run every scenario above for real, including killing a send
   partway through to test retries and both `--partial-*` flags, and trying to `zfs destroy` a held base.
   Watch the progress line on a terminal, and check that a run with output redirected (as under cron)
   prints only the summary.
5. On the real machine: `--dry-run` against `foo/test`, then a real run, then run it from cron.
6. Later: remote targets over ssh, `zfs allow` delegation, cleanup and retention as a separate,
   explicitly opt-in tool.

## Decisions

Made on 2026-12-09 unless dated otherwise:

- **Name:** `snapsync.py`.
- **Never delete anything:** no snapshot cleanup or retention, no `receive -F`, no rollback. Cleanup may
  come later as a separate tool.
- **Latest state only:** by default the target gets the newest state with one `-i` from the newest common
  snapshot. Other local snapshots don't have to be sent. `-I` stays an opt-in per job.
- **Snapshot naming:** `@YYYYMMDD` for the first snapshot of a day, and `@YYYYMMDD-HHMMSS` for later ones
  that day.
- **Config:** YAML.
- **Notifications:** Pushover, failures and warnings only. **No success heartbeat.**
- **Interrupted transfers:** retry within the run, 3 tries by default, then send an error.
- **Partial state from an earlier run:** an error for that job. A person decides with `--partial-resume`
  or `--partial-abort` (the name "abort" was chosen over "ignore"). Both flags need `--job`.
- **Holds:** use them, as described in [Holds](#holds-protecting-the-common-base).
- **No recursion** (2026-12-10; this reverses a 2026-12-09 choice). A job is one dataset. Child datasets
  aren't sent; any child that needs backing up gets its own job. Recursion added too much new logic.
- **No atomic snapshots across datasets:** each job takes its own snapshot.
- **Progress** (2026-12-10): on an interactive terminal, show live progress by parsing `zfs send -vP`.
  There's a simple progress bar with size, percent, speed and ETA. No `pv` or `mbuffer`. See
  [Progress](#progress).
- **`--notify-always`** (2026-12-10): an opt-in flag to send the final status to Pushover whatever it
  is. Without it, successful runs still send nothing.
- **Compression** (2026-12-10): `zfs send -c` is on by default, for local and ssh targets alike. ssh's
  own compression is set per dataset with `ssh_compression`, **off by default** (revised 2026-12-10; it
  was "always on" earlier the same day). See
  [Compression](#compression).

## Implementation notes (first version)

Choices made while writing the code, on top of the design above:

- **Hold tag:** `snapsync_<target>`, or `snapsync_<host>_<target>` for a remote job, with every character
  except letters, digits, `_`, `.` and `-` replaced by `_`. For example: `snapsync_bar_foo_test`.
  This sidesteps the question of whether ZFS accepts `/` or `:` in a tag.
- **Unchanged source, unsent snapshot:** if nothing has been written since the source's newest snapshot,
  that snapshot is sent as it is, even if it was made by hand or by an earlier failed run, rather than
  taking a new one. That means fewer snapshots, which matters since we never delete any.
- **Resumed sends:** `zfs send -t` only accepts `-v -P` (the token carries the original flags), and the
  resumed `zfs receive` gets no `-o`. After a resumed receive, snapsync runs `zfs set readonly=on`
  if `readonly` isn't already on.
- **Retry decisions:** after a failed transfer, a resume token on the target means "resume". A remote
  job whose receive exited with 255, or whose target can't be asked at all, means "retry the original
  send". Anything else fails at once.
- **ssh:** `BatchMode=yes`, `ConnectTimeout=20`, `ServerAliveInterval=30` and `ServerAliveCountMax=4`, so
  a dead connection is noticed within about two minutes instead of hanging. `Compression` follows
  `ssh_compression`.
- **Extra config keys:** `ssh` (path), `retry_waits`, `ssh_options`, `remote_zfs`, `warn_size`, and
  `port` (added 2026-12-10). `port` is the remote host's ssh port, passed as `-p`. It can go in
  `defaults:` or on a job; unset means ssh's own default (22, or whatever `~/.ssh/config` says). Setting
  both `port` and `-p` in `ssh_options` is a config error. The hold tag doesn't include the port, so
  changing a job's port later leaves its holds working. See
  `snapsync.example.yaml`.
- **Config safety:** dataset and host names must start with a letter or digit (so they can't pass as an
  option), send flags are limited to `-c -L -e -w`, a local target can't overlap its source, and no two
  jobs can share a target.
- **`--job NAME`** matches a job's source or target. The `--partial-*` flags refuse to run if it
  matches more than one job.
- **A busy lock** (another run still going) exits with 2 and doesn't notify.
- **A dry run** runs only read-only commands (`list`, `get`, `holds`, `send -n`). When the snapshot
  doesn't exist yet, the size estimate comes from `written@<base>`. A dry run with `--partial-resume`
  stops after showing the resume, since everything after it depends on the result.
- **Pushover:** the fields haven't been checked against Pushover's API docs yet. The code uses the fields described above and treats any reply other than
  `"status": 1` as a failed notification. A failed notification is only logged.

## To verify on real ZFS

- Whether `zfs send -nP -t <token>` gives an estimate for a resumed send. If not, the bar falls back to
  showing bytes and speed only.
- The exact `zfs send -vP` output format on the OpenZFS version in use (the header lines, the `size` line,
  and the per-second progress lines), and that `zfs send -t` reports progress the same way.
- That `receive -o readonly=on` works on incremental receives, and that `-u` plus `readonly` keeps the
  target from changing between runs.
- The exact Pushover API fields and response, against their current docs.
- `zfs holds -H` output (snapshot, tag and time, tab-separated) and the `userrefs` column in
  `zfs list -t snapshot`.
- What an interrupted **full** receive leaves behind: snapsync expects the target dataset to exist with a
  `receive_resume_token`, so that the next run reports it. And that `zfs receive -A` cleans it up.
- That `zfs list` and `zfs get` on a missing dataset say "does not exist" (that's how snapsync tells
  "missing" from "error").
- What `zfs allow` permissions remote receive needs: `receive`, `create`, `mount`, `hold`, `release`,
  `userprop`, plus whatever `receive -A` needs.

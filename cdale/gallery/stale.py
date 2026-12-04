"""Find periods where the camera kept delivering the same stale image.

Such frames are byte-identical, so this only hashes files and never decodes
them. Per day it hashes a few files spread over the day: all equal means a
stale day, all different a normal one. Days that mix the two get a binary
search for each boundary between a stale and a fresh sample, so a stale
period's start and end are found to the frame in a handful of reads.

Results are written as time ranges to stale.txt, which every gallery command
reads to skip those frames.
"""
import hashlib
from datetime import datetime
from pathlib import Path

SAMPLES = 10          # files hashed per day before refining
MIN_REPEAT = 3        # a hash seen this often among a day's samples is stale


def file_hash(path):
    h = hashlib.blake2b(digest_size=12)
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def scan_day(day_dir, file_list, force_hash=None):
    """Stale spans of one day.

    Returns a dict: day, frames, reads, hash (the repeated image, if any),
    first/last (hashes of the day's first and last file), spans (first and
    last index of each stale run) and names (the same as file names).
    force_hash looks for that image even if it appears in too few samples
    (a stale period from the day before that ends early in the morning).
    """
    files = file_list(day_dir)
    n = len(files)
    out = {'day': day_dir.name, 'frames': n, 'reads': 0, 'hash': None, 'spans': [], 'names': [],
           'first': None, 'last': None}
    if n == 0:
        return out
    cache = {}

    def h(i):
        if i not in cache:
            try:
                cache[i] = file_hash(files[i])
            except OSError:
                cache[i] = None
        return cache[i]

    k = min(SAMPLES, n)
    idx = sorted({round(j * (n - 1) / max(1, k - 1)) for j in range(k)})
    hashes = [h(i) for i in idx]
    out['first'], out['last'] = hashes[0], hashes[-1]
    counts = {}
    for x in hashes:
        if x is not None:
            counts[x] = counts.get(x, 0) + 1
    if not counts:
        out['reads'] = len(cache)
        return out
    top, c = max(counts.items(), key=lambda kv: kv[1])
    if force_hash is not None and force_hash in counts:
        top, c = force_hash, MIN_REPEAT
    if c < MIN_REPEAT and not (c >= 2 and len(idx) < MIN_REPEAT):
        out['reads'] = len(cache)
        return out
    out['hash'] = top

    def stale(i):
        return h(i) == top

    # Refine each boundary between neighbouring samples that disagree.
    flags = [stale(i) for i in idx]
    edges = []                                     # index of first frame of each new state
    for (a, fa), (b, fb) in zip(zip(idx, flags), zip(idx[1:], flags[1:])):
        if fa == fb:
            continue
        lo, hi = a, b                               # state(lo) = fa, state(hi) = fb
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if stale(mid) == fa:
                lo = mid
            else:
                hi = mid
        edges.append(hi)
    state = flags[0]
    start = 0
    for e in edges + [n]:
        if state:
            out['spans'].append((start, e - 1))
        state = not state
        start = e
    out['names'] = [(files[a].name, files[b].name) for a, b in out['spans']]
    out['reads'] = len(cache)
    return out


def continued(results):
    """Days to re-scan for a stale image carried over from a neighbouring day.

    A day whose first sample is the stale image of the day before (or whose
    last sample is the stale image of the day after) may hold only a short
    stale run that its samples didn't catch. Returns [(day, hash)].
    """
    by_day = {r['day']: r for r in results}
    days = sorted(by_day)
    out = []
    for a, b in zip(days, days[1:]):
        ra, rb = by_day[a], by_day[b]
        if ra['hash'] and not rb['spans'] and rb['first'] == ra['hash']:
            out.append((b, ra['hash']))
        if rb['hash'] and not ra['spans'] and ra['last'] == rb['hash']:
            out.append((a, rb['hash']))
    return out


def merge(results, timestamp):
    """Join per-day stale spans of the same image into ranges of datetimes.

    Returns [(start, end, hash, days)], start/end as aware datetimes of the
    first and last stale frame.
    """
    ranges = []
    for r in sorted(results, key=lambda r: r['day']):
        for (first, last) in r['names']:
            s, e = timestamp(r['day'], first), timestamp(r['day'], last)
            if ranges and ranges[-1][2] == r['hash'] and (s - ranges[-1][1]).total_seconds() < 36 * 3600:
                ranges[-1][1] = e
                ranges[-1][3].add(r['day'])
            else:
                ranges.append([s, e, r['hash'], {r['day']}])
    return [(s, e, hsh, len(d)) for s, e, hsh, d in ranges]


def write(path, ranges, min_frames_note=''):
    lines = ['# Stale-image periods found by `gallery.py stale`: every frame in a range',
             '# is the same image. START END (local time, inclusive)  # days, image hash',
             '# Gallery commands skip these frames. Edit or delete lines freely.']
    for s, e, hsh, days in ranges:
        lines.append(f'{s:%Y-%m-%dT%H:%M:%S} {e:%Y-%m-%dT%H:%M:%S}  # {days} day(s), image {hsh[:10]}')
    Path(path).write_text('\n'.join(lines) + '\n')


def read(path, tz):
    """[(start, end)] aware datetimes from a stale.txt; [] if missing."""
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        line = line.split('#', 1)[0].split()
        if len(line) < 2:
            continue
        s = datetime.fromisoformat(line[0]).replace(tzinfo=tz)
        e = datetime.fromisoformat(line[1]).replace(tzinfo=tz)
        out.append((s, e))
    return out

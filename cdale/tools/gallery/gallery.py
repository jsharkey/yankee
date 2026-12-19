#!/usr/bin/env python3
"""Find the most aesthetically pleasing frames from the static mountain camera.

Images live outside the repo in ROOT/YYYY-MM-DD/HH-MM-SS.jpg, local time in
America/Denver. NEVER commit real images; outputs go to --cache / --out dirs
that are gitignored.

ROOT defaults to GALLERY_ROOT / site.local.json (DEFAULT_ROOT) and can be left out.

  gallery.py extract ROOT                 # slow: decode JPEGs, cache metrics per day
  gallery.py status ROOT                  # which days are extracted and up to date
  gallery.py rank ROOT --per-day 5        # fast: score cached metrics, print picks
  gallery.py check ROOT labels.txt        # do graded example frames score in order?
  gallery.py detect ROOT                  # optional, slow: animal detector on candidates
  gallery.py report ROOT --out out/       # HTML contact sheet of the picks
  gallery.py bundle ROOT --since D --until D   # zip data + sample photos for review
  gallery.py export ROOT --since D --until D   # copy the picks into one folder
  gallery.py clock ROOT                   # do file-name times match the sun?
  gallery.py stale ROOT                   # find periods of a repeated stale image
  gallery.py dump ROOT --day 2022-11-06   # all metrics for a day as CSV, for tuning
  gallery.py regions IMG out.png          # draw the metric regions on a frame

Requires numpy and Pillow; `detect` also needs `pip install megadetector`.
"""
import argparse
import html
import os
import re
import signal
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

import detect
import metrics
import score
import stale as stale_mod
import sun
from progress import Progress

TZ = ZoneInfo('America/Denver')
DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
TIME_RE = re.compile(r'(\d{2})-(\d{2})-(\d{2})')
EXTS = {'.jpg', '.jpeg'}
HERE = Path(__file__).resolve().parent
DEFAULT_CACHE = HERE / 'cache'
# Where the camera's day folders live: GALLERY_ROOT or site.local.json "root" (see sun.py);
# ROOT on the command line overrides it.
DEFAULT_ROOT = sun._local('root') or '/sierra/dump/cdale'
DEFAULT_STALE = HERE / 'stale.txt'


# --- discovery -------------------------------------------------------------

def find_days(root, since=None, until=None, days=None):
    root = Path(root)
    if not root.is_dir():
        sys.exit(f'image folder {root} not found: pass ROOT, the folder of YYYY-MM-DD/ day folders')
    if DAY_RE.match(root.name):          # pointed straight at one day
        out = [root]
    else:
        out = sorted(p for p in root.iterdir() if p.is_dir() and DAY_RE.match(p.name))
    if days:
        out = [p for p in out if p.name in days]
    if since:
        out = [p for p in out if p.name >= since]
    if until:
        out = [p for p in out if p.name <= until]
    return out


def day_files(day_dir):
    files = []
    for p in day_dir.iterdir():
        if p.suffix.lower() in EXTS and TIME_RE.search(p.stem):
            files.append(p)
    files.sort(key=lambda p: (TIME_RE.search(p.stem).groups(), p.name))
    return files


def timestamp(day, name):
    hh, mm, ss = (int(x) for x in TIME_RE.search(os.path.splitext(name)[0]).groups())
    return datetime(int(day[:4]), int(day[5:7]), int(day[8:10]), hh, mm, ss, tzinfo=TZ)


def minute_of_day(name):
    hh, mm, ss = (int(x) for x in TIME_RE.search(Path(name).stem).groups())
    return hh * 60 + mm + ss / 60


def in_ranges(ranges, day, name):
    if not ranges:
        return False
    t = timestamp(day, name)
    return any(s <= t <= e for s, e in ranges)


def day_stale(ranges, day):
    """True if a whole day lies inside one stale range."""
    if not ranges:
        return False
    # Ranges run from the first to the last stale frame, so allow a minute
    # either end of the day.
    start = timestamp(day, '00-01-00')
    end = timestamp(day, '23-58-00')
    return any(s <= start and end <= e for s, e in ranges)


def stale_ranges(args):
    return stale_mod.read(getattr(args, 'stale', None) or DEFAULT_STALE, TZ)


# --- cache -----------------------------------------------------------------

def cache_path(cache, day):
    return Path(cache) / f'{day}.npz'


# Each cached day records what it was made from, so it is reused only while
# that still holds:
#   version, columns   METRICS_VERSION and metrics.COLUMNS (mismatch: unusable)
#   input_names/sizes  every image file considered, unreadable ones included
#                      (stale-period frames excluded), and its size
#   code_hash          metrics.CODE_HASH (mismatch: reported, still used)
#   created, pillow    for information


def read_cache(cache, day):
    """The raw cache entry for a day, whatever its version; None if absent."""
    p = cache_path(cache, day)
    if not p.exists():
        return None
    z = np.load(p, allow_pickle=False)
    out = {k: z[k] for k in z.files}
    out['names'] = list(out['names'])
    # Older entries didn't store the input list separately.
    out.setdefault('input_names', np.array(out['names']))
    out.setdefault('input_sizes', out['sizes'])
    out['input_names'] = list(out['input_names'])
    return out


def usable(entry):
    return (entry is not None and int(entry['version']) == metrics.METRICS_VERSION
            and list(entry['columns']) == metrics.COLUMNS)


def load_day(cache, day):
    z = read_cache(cache, day)
    if not usable(z):
        return None
    return {'names': z['names'], 'sizes': z['sizes'], 'metrics': z['metrics'],
            'code_hash': str(z['code_hash']) if 'code_hash' in z else None}


def day_inputs(day_dir, stale=()):
    files = [f for f in day_files(day_dir) if not in_ranges(stale, day_dir.name, f.name)]
    return files, [f.name for f in files], np.array([f.stat().st_size for f in files], dtype=np.int64)


def day_status(day_dir, cache, stale=()):
    """'current', 'missing', 'outdated' (metrics version), 'files' (images
    added/removed/changed, or stale.txt changed) or 'code' (metrics.py
    changed without a version bump: usable, but maybe not what the code
    computes now)."""
    z = read_cache(cache, day_dir.name)
    if z is None:
        return 'missing'
    if not usable(z):
        return 'outdated'
    _, names, sizes = day_inputs(day_dir, stale)
    if z['input_names'] != names or not np.array_equal(z['input_sizes'], sizes):
        return 'files'
    if 'code_hash' not in z or str(z['code_hash']) != metrics.CODE_HASH:
        return 'code'
    return 'current'


def extract_day(day_dir, cache, lat, lon, force=False, stale=(), redo_code=False):
    """Compute and cache metrics for one day directory. Runs in a worker."""
    day = day_dir.name
    if not force:
        st = day_status(day_dir, cache, stale)
        if st == 'current' or (st == 'code' and not redo_code):
            return day, len(day_inputs(day_dir, stale)[1]), 'cached'
    files, names, sizes = day_inputs(day_dir, stale)
    results = []
    for i, f in enumerate(files):
        results.append(decode_one(i, f, f))
    return save_day(cache, day, files, names, sizes, results)


def decode_one(i, name, src):
    """(i, metric vector, grey frame, error) for one image; src is a path or bytes."""
    try:
        v, g = metrics.image_metrics(src)
        return i, v, g, None
    except Exception as e:  # truncated upload, etc.
        return i, None, None, f'{name}: {e}'


def decode_batch(batch):
    """Worker: decode [(i, name, bytes)] already read from disk."""
    return [decode_one(i, name, data) for i, name, data in batch]


def save_day(cache, day, files, names, sizes, results):
    """Change metrics over the day's decoded frames, then write the cache file.

    results: decode_one() tuples for files (any order). Returns (day, frames, 'extracted').
    """
    results = sorted(results, key=lambda r: r[0])
    errors = [r[3] for r in results if r[3]]
    good = [r for r in results if r[3] is None]
    keep = [files[r[0]] for r in good]
    m = np.stack([r[1] for r in good]) if good else np.zeros((0, len(metrics.COLUMNS)), np.float32)
    if good:
        c = metrics.COL['chg_max']
        m[:, c:c + 6] = metrics.change_metrics([r[2] for r in good], [minute_of_day(f.name) for f in keep])
    Path(cache).mkdir(parents=True, exist_ok=True)
    tmp = cache_path(cache, day).with_suffix('.tmp.npz')
    import PIL
    np.savez_compressed(
        tmp, version=metrics.METRICS_VERSION, columns=np.array(metrics.COLUMNS),
        names=np.array([f.name for f in keep]),
        sizes=np.array([sizes[r[0]] for r in good], dtype=np.int64),
        input_names=np.array(names), input_sizes=sizes,
        code_hash=metrics.CODE_HASH, created=datetime.now().isoformat(timespec='seconds'),
        pillow=PIL.__version__, metrics=m)
    os.replace(tmp, cache_path(cache, day))
    note = f'extracted, {len(errors)} unreadable (e.g. {errors[0]})' if errors else 'extracted'
    return day, len(keep), note


def finish_day(cache, day, files, names, sizes, results):
    """Worker wrapper for save_day (runs change detection off the main process)."""
    return save_day(cache, day, files, names, sizes, results)


def load_all(args, pad_days=0):
    """Load cached metrics for the selected days into flat arrays.

    pad_days also loads cached days up to that many days either side of the
    selection, for scoring that compares days (parked vehicles); the last
    return value marks the rows of the selected days.
    """
    selected = find_days(args.root, args.since, args.until, args.day)
    chosen = {d.name for d in selected}
    load = list(selected)
    if pad_days and selected and not DAY_RE.match(Path(args.root).name):
        near = {datetime.strptime(d.name, '%Y-%m-%d').toordinal() + k
                for d in selected for k in range(-pad_days, pad_days + 1)}
        load = [d for d in find_days(args.root)
                if datetime.strptime(d.name, '%Y-%m-%d').toordinal() in near]
    rows_day, rows_name, mats, sel = [], [], [], []
    missing = []
    code_seen = {}
    ranges = stale_ranges(args)
    from concurrent.futures import ThreadPoolExecutor
    load = [d for d in load if not day_stale(ranges, d.name)]
    # Decompressing the cache files releases the GIL, so threads overlap it.
    with ThreadPoolExecutor(8) as ex, Progress(len(load), 'load cache', 'days') as bar:
        def one(d):
            z = load_day(args.cache, d.name)
            bar.update(1)
            return z
        loaded = list(ex.map(one, load))
    for d, z in zip(load, loaded):
        if z is None:
            if d.name in chosen:
                missing.append(d.name)
            continue
        code_seen[d.name] = z['code_hash']
        keep = [k for k, n in enumerate(z['names']) if not in_ranges(ranges, d.name, n)]
        rows_day += [d.name] * len(keep)
        rows_name += [z['names'][k] for k in keep]
        sel += [d.name in chosen] * len(keep)
        mats.append(z['metrics'][keep])
    old_code = sorted({d for d, h in code_seen.items() if h != metrics.CODE_HASH})
    if old_code:
        print(f'note: {len(old_code)} day(s) were extracted by different metrics.py code '
              f'({", ".join(old_code[:3])}{" ..." if len(old_code) > 3 else ""}); '
              f'see `status`', file=sys.stderr)
    if missing:
        print(f'warning: {len(missing)} day(s) not extracted (run extract): '
              f'{", ".join(missing[:5])}{" ..." if len(missing) > 5 else ""}', file=sys.stderr)
    m = np.concatenate(mats) if mats else np.zeros((0, len(metrics.COLUMNS)), np.float32)
    ts = [timestamp(d, n) for d, n in zip(rows_day, rows_name)]
    elev = sun.elevation_array([t.timestamp() for t in ts], args.lat, args.lon).astype(np.float32)
    # Sun is rising (morning) or setting (evening); sunrise colour and alpenglow
    # behave a bit differently, and it lets scoring tell dawn from dusk.
    am = np.array([t.hour < 12 for t in ts])
    return rows_day, rows_name, ts, m, elev, am, np.array(sel, dtype=bool)


class Scored:
    """Everything the commands need about the selected frames, row-aligned."""

    def __init__(self, args, use_det=True):
        days, names, ts, m, elev, am, sel = load_all(args, pad_days=score.DRV_REF_DAYS)
        minutes = np.array([t.hour * 60 + t.minute for t in ts], dtype=np.float32)
        det = detect.arrays(args.cache, days, names, args.model) if use_det else None
        total, parts = score.score(m, elev, am, days, det, minutes)
        # Neighbouring days were loaded only as a reference; keep the selection.
        idx = np.flatnonzero(sel)
        self.days = [days[i] for i in idx]
        self.names = [names[i] for i in idx]
        self.ts = [ts[i] for i in idx]
        self.m, self.elev, self.am, self.minutes = m[idx], elev[idx], am[idx], minutes[idx]
        self.total = total[idx]
        self.parts = {k: v[idx] for k, v in parts.items()}
        self.det = None
        if det is not None:
            self.det = {k: (v[idx] if isinstance(v, np.ndarray) else [v[i] for i in idx]) for k, v in det.items()}

    def __len__(self):
        return len(self.days)

    def describe(self, i):
        s = ' '.join(f'{k}={v[i]:.2f}' for k, v in self.parts.items() if abs(v[i]) >= 0.005)
        if self.det is not None and self.det['checked'][i]:
            found = [f"{d['label']}:{d['conf']:.2f}{'(static)' if d.get('static') else ''}"
                     for d in self.det['boxes'][i] if d['conf'] >= 0.2]
            s += f"  [det {' '.join(found) or 'none'}]"
        return s


def scored(args):
    return Scored(args)


MOMENT_BREAK_MIN = 5   # a gap in frames longer than this separates moments
MOMENT_CLOSE = 15      # dips shorter than this many frames (a cloud shadow) don't split a moment


def closing(s, w):
    """Grey-level closing: fills dips narrower than w samples, keeps peaks."""
    if w <= 1 or len(s) < 2:
        return s.copy()
    h = w // 2
    pad = np.pad(s, h, mode='edge')
    win = np.lib.stride_tricks.sliding_window_view(pad, 2 * h + 1)
    dil = win.max(axis=1)
    pad = np.pad(dil, h, mode='edge')
    return np.lib.stride_tricks.sliding_window_view(pad, 2 * h + 1).min(axis=1)


def prominences(t, s):
    """Topographic prominence of every frame in one time-ordered series.

    A frame's prominence is how far the score must drop, on the way to any
    higher frame, before it can climb back: the higher of the two lowest points
    between it and the nearest higher frame on each side. A side with no
    higher frame doesn't constrain it, so the best frame of a series is always
    a peak. The best frame of a sunrise has the whole sunrise's height; a
    wiggle on its shoulder has almost none.
    """
    n = len(s)
    prom = np.zeros(n, dtype=np.float32)
    for k in range(n):
        if (k > 0 and s[k - 1] > s[k]) or (k + 1 < n and s[k + 1] >= s[k]):
            continue                                  # not a (left-most) local max
        lo_l, lo_r = s[k], s[k]
        for j in range(k - 1, -1, -1):
            if s[j] > s[k]:
                break
            lo_l = min(lo_l, s[j])
        else:
            lo_l = -np.inf
        for j in range(k + 1, n):
            if s[j] >= s[k]:
                break
            lo_r = min(lo_r, s[j])
        else:
            lo_r = -np.inf
        prom[k] = s[k] - max(lo_l, lo_r)
    return prom


def moment_regions(sm, prom, min_prom):
    """[(peak, member indices)] for every peak of `sm` with prominence >= min_prom.

    A peak's region is the contiguous span around it where `sm` stays above
    its base (peak height minus prominence), less the regions of lower
    prominent peaks inside that span, so every frame belongs to one moment.
    """
    n = len(sm)
    peaks = [k for k in np.flatnonzero(prom >= min_prom)]
    claimed = np.zeros(n, bool)
    out = []
    for k in sorted(peaks, key=lambda k: sm[k]):
        base = sm[k] - prom[k]
        lo = k
        while lo > 0 and sm[lo - 1] > base:
            lo -= 1
        hi = k
        while hi + 1 < n and sm[hi + 1] > base:
            hi += 1
        members = np.arange(lo, hi + 1)
        members = members[~claimed[members]]
        if not len(members):        # equal-height plateaus after closing
            continue
        claimed[members] = True
        out.append((k, members))
    return out


def pick(days, ts, total, per_day, gap_min, min_score, prominence=None):
    """The best frame of each moment, then the top `per_day` moments per day.

    A moment is a hill in the score over time: consecutive good frames of one
    sunrise or one passing storm. Its best frame is picked if it stands at
    least `prominence` above the dip separating it from any better frame, so
    a long sunset gives one pick, not five. Dips shorter than MOMENT_CLOSE
    minutes (cloud shadows sweeping the meadow) are bridged first, then the
    best raw frame of each hill is picked. Picks are also kept `gap_min`
    minutes apart. per_day 0 means no per-day limit.
    """
    if prominence is None:
        prominence = score.PROMINENCE
    by_day = {}
    for i, d in enumerate(days):
        by_day.setdefault(d, []).append(i)
    picks = []
    gap = timedelta(minutes=gap_min)
    brk = timedelta(minutes=MOMENT_BREAK_MIN)
    for d, idx in by_day.items():
        idx = sorted(idx, key=lambda i: ts[i])
        peaks = []
        seg = [idx[0]] if idx else []
        for a, b in zip(idx, idx[1:] + [None]):
            if b is not None and ts[b] - ts[a] <= brk:
                seg.append(b)
                continue
            raw = np.array([total[i] for i in seg], dtype=np.float32)
            sm = closing(raw, MOMENT_CLOSE)
            prom = prominences(None, sm)
            # Each prominent hill of the bridged series is a moment; its best
            # raw frame represents it.
            for k, members in moment_regions(sm, prom, prominence):
                peaks.append(seg[members[np.argmax(raw[members])]])
            seg = [b] if b is not None else []
        chosen = []
        for i in sorted(peaks, key=lambda i: -total[i]):
            if total[i] < min_score or (per_day and len(chosen) >= per_day):
                break
            if all(abs(ts[i] - ts[j]) >= gap for j in chosen):
                chosen.append(i)
        picks += chosen
    return picks


# --- commands --------------------------------------------------------------

def cmd_extract(args):
    days = find_days(args.root, args.since, args.until, args.day)
    ranges = stale_ranges(args)
    skip = [d for d in days if day_stale(ranges, d.name)]
    days = [d for d in days if not day_stale(ranges, d.name)]
    print(f'{len(days)} day(s), {args.jobs} worker(s)'
          + (f', {len(skip)} stale day(s) skipped' if skip else ''), file=sys.stderr)
    if args.jobs <= 1:
        with Progress(len(days), 'extract', 'days') as bar:
            for d in days:
                bar.write(' '.join(map(str, extract_day(d, args.cache, args.lat, args.lon, args.force,
                                                        ranges, args.code_changed))))
                bar.update(1)
        return
    extract_pipeline(days, args, ranges)


READ_BATCH = 24          # frames per decode task


def extract_pipeline(days, args, ranges):
    """Readers -> decoders -> per-day finish.

    The disk, not the CPU, is the limit: many processes each reading their
    own day make the disk seek between folders. Here --readers threads each
    read one day's files in order (whole files, so ZFS/readahead see
    sequential reads) and hand the bytes to -j decoder processes. A day is
    finished (change detection, cache write) by a worker once all its frames
    are decoded. Memory in flight is bounded by a queue of read batches.
    """
    import queue
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(16) as tp:
        sts = list(tp.map(lambda d: day_status(d, args.cache, ranges), days))
    todo = []
    for d, st in zip(days, sts):
        if args.force or st not in ('current', 'code') or (st == 'code' and args.code_changed):
            todo.append(d)
    print(f'{len(days) - len(todo)} day(s) already current; extracting {len(todo)} with '
          f'{args.readers} reader(s) and {args.jobs} decoder(s)', file=sys.stderr)
    if not todo:
        return
    with ThreadPoolExecutor(16) as tp:
        n_frames = sum(tp.map(lambda d: len(day_files(d)), todo))
    bar = Progress(n_frames, 'extract', 'frames')

    day_q = queue.Queue()
    for d in todo:
        day_q.put(d)
    batch_q = queue.Queue(maxsize=max(4, args.jobs * 2))
    info = {}                       # day -> (files, names, sizes)
    lock = threading.Lock()
    stats = {'bytes': 0, 'frames': 0}

    def reader():
        while True:
            try:
                d = day_q.get_nowait()
            except queue.Empty:
                batch_q.put(None)
                return
            files, names, sizes = day_inputs(d, ranges)
            with lock:
                info[d.name] = (files, names, sizes)
            batch_q.put(('start', d.name, len(files)))
            batch = []
            for i, f in enumerate(files):
                try:
                    data = f.read_bytes()
                except OSError as e:
                    data = b''
                    bar.write(f'  unreadable {f}: {e}')
                with lock:
                    stats['bytes'] += len(data)
                batch.append((i, f.name, data))
                if len(batch) >= READ_BATCH:
                    batch_q.put(('batch', d.name, batch))
                    batch = []
            if batch:
                batch_q.put(('batch', d.name, batch))

    threads = [threading.Thread(target=reader, daemon=True) for _ in range(args.readers)]
    for t in threads:
        t.start()

    expected, results, finishing = {}, {}, []
    done_readers, done_days, t0 = 0, 0, time.time()
    inflight = threading.Semaphore(args.jobs * 2)
    with ProcessPoolExecutor(args.jobs) as ex:
        def maybe_finish(day):
            if day in expected and len(results[day]) == expected[day]:
                files, names, sizes = info[day]
                finishing.append(ex.submit(finish_day, args.cache, day, files, names, sizes, results.pop(day)))
                del expected[day]

        def collect(fut, day, idx):
            inflight.release()
            try:
                out = fut.result()
            except Exception as e:         # a worker died: count the frames as skipped
                out = [(i, None, None, f'frame {i}: {type(e).__name__}: {e}') for i in idx]
            with lock:
                results[day].extend(out)
                maybe_finish(day)
            dt = max(time.time() - t0, 1e-3)
            bar.update(len(out), extra=f'{stats["bytes"] / dt / 1e6:.0f} MB/s')

        while done_readers < len(threads):
            item = batch_q.get()
            if item is None:
                done_readers += 1
                continue
            kind, day, payload = item
            if kind == 'start':
                with lock:
                    expected[day] = payload
                    results[day] = []
                    maybe_finish(day)          # a day with no files
                continue
            inflight.acquire()
            fut = ex.submit(decode_batch, payload)
            fut.add_done_callback(lambda f, day=day, idx=[b[0] for b in payload]: collect(f, day, idx))
            # Report finished days as they come.
            while finishing and finishing[0].done():
                done_days += 1
                bar.write(' '.join(map(str, finishing.pop(0).result())) + f'  [{done_days}/{len(todo)} days]')
        while inflight._value < args.jobs * 2 or expected:
            time.sleep(0.2)
            while finishing and finishing[0].done():
                done_days += 1
                bar.write(' '.join(map(str, finishing.pop(0).result())) + f'  [{done_days}/{len(todo)} days]')
        for f in finishing:
            done_days += 1
            bar.write(' '.join(map(str, f.result())) + f'  [{done_days}/{len(todo)} days]')
    bar.close()


def _spans(names):
    """'2024-01-01..2024-01-05, 2024-02-03' from sorted day names."""
    out, start, prev = [], None, None
    for n in names:
        d = datetime.strptime(n, '%Y-%m-%d')
        if prev is not None and (d - prev).days == 1:
            prev = d
            continue
        if start is not None:
            out.append(start.strftime('%Y-%m-%d') + ('' if start == prev else '..' + prev.strftime('%Y-%m-%d')))
        start = prev = d
    if start is not None:
        out.append(start.strftime('%Y-%m-%d') + ('' if start == prev else '..' + prev.strftime('%Y-%m-%d')))
    return ', '.join(out)


def cmd_status(args):
    """Which days' cached metrics are current, and what extract would redo."""
    from concurrent.futures import ThreadPoolExecutor
    days = find_days(args.root, args.since, args.until, args.day)
    ranges = stale_ranges(args)
    stale_days = [d.name for d in days if day_stale(ranges, d.name)]
    days = [d for d in days if not day_stale(ranges, d.name)]
    bar = Progress(len(days), 'status', 'days')
    def one(d):
        st = day_status(d, args.cache, ranges)
        bar.update(1)
        return st
    with ThreadPoolExecutor(16) as ex:
        sts = list(ex.map(one, days))
    bar.close()
    groups = {}
    for d, st in zip(days, sts):
        groups.setdefault(st, []).append(d.name)
    what = {
        'current': 'up to date',
        'code': 'extracted by different metrics.py code without a METRICS_VERSION bump: used as is; '
                '`extract --code-changed` redoes them',
        'files': 'images added, removed or changed, or stale.txt changed: `extract` redoes them',
        'outdated': f'older METRICS_VERSION (now {metrics.METRICS_VERSION}): unusable, `extract` redoes them',
        'missing': 'not extracted yet',
    }
    print(f'{len(days)} day(s); metrics version {metrics.METRICS_VERSION}, code {metrics.CODE_HASH}'
          + (f'; {len(stale_days)} fully stale day(s) skipped' if stale_days else ''))
    for st in ('current', 'code', 'files', 'outdated', 'missing'):
        if st in groups:
            names = groups[st]
            print(f'\n{st:9} {len(names):5}  {what[st]}')
            if st != 'current' or args.verbose:
                print('          ' + _spans(names))


def cmd_rank(args):
    S = scored(args)
    if args.per_day:
        idx = pick(S.days, S.ts, S.total, args.per_day, args.gap, args.min_score, args.prominence)
        idx.sort(key=lambda i: (S.days[i], S.names[i]) if args.chrono else -S.total[i])
    else:
        idx = sorted(range(len(S)), key=lambda i: -S.total[i])
    for i in idx[:args.limit] if args.limit else idx:
        print(f'{S.total[i]:6.2f}  {S.days[i]}/{S.names[i]}  elev={S.elev[i]:5.1f}  {S.describe(i)}')


GRADES = {'good': 3, 'mid': 2, 'low': 1, 'bad': 0, 'never': -1}


GOLD = 'gold'          # labels.txt section whose good frames must all be picked


def read_labels(path, sections=None):
    """{(day, name): grade} from a labels file; a line without a grade is 'good'.

    A line "[name]" starts a section: grades from separate grading passes
    aren't on the same scale, so `check` only compares frames within one
    section. sections, if given, is filled with {(day, name): section}.
    A frame listed twice keeps its first grade and section.
    """
    labels = {}
    section = ''
    for line in Path(path).read_text().splitlines():
        line = line.split('#', 1)[0].strip()
        if line.startswith('[') and line.endswith(']'):
            section = line[1:-1].strip()
            continue
        line = line.split()
        if not line:
            continue
        grade = line[1] if len(line) > 1 else 'good'
        if grade not in GRADES:
            sys.exit(f'{path}: unknown grade {grade!r} (use {", ".join(GRADES)})')
        d, n = line[0].split('/', 1)
        if (d, n) in labels:
            # Listed again by a later pass: the first listing (gold, or the
            # review it was graded in) keeps it.
            continue
        labels[(d, n)] = grade
        if sections is not None:
            sections[(d, n)] = section
    return labels


def read_known(path):
    wanted = {}
    for d, n in read_labels(path):
        wanted.setdefault(d, set()).add(n)
    return wanted


def cmd_check(args):
    """Score labelled frames and report everything that comes out of order.

    * 'never' frames must be excluded (score < 0).
    * Every pair of frames with different grades should score in grade order
      (across days too: scores are absolute).
    * 'good' frames should be among the picks of their day.
    """
    section = {}
    labels = read_labels(args.labels, section)
    args.day = {d for d, _ in labels}
    S = scored(args)
    # Grades describe the scene as if no vehicles or people were there, so
    # those penalties are taken out before comparing (--ignore '' keeps them).
    ignore = [k for k in (args.ignore or '').split(',') if k]
    if ignore:
        ok = S.total >= 0
        S.total = S.total - sum(S.parts[k] for k in ignore if k in S.parts)
        S.total[~ok] = -1.0
        for k in ignore:
            S.parts.pop(k, None)
    row = {(d, n): i for i, (d, n) in enumerate(zip(S.days, S.names))}
    picks = set(pick(S.days, S.ts, S.total, args.per_day, args.gap, args.min_score, args.prominence))
    by_day = {}
    for i, d in enumerate(S.days):
        by_day.setdefault(d, []).append(i)
    rank = {}
    for d, idx in by_day.items():
        for r, i in enumerate(sorted(idx, key=lambda i: -S.total[i])):
            rank[i] = (r + 1, len(idx))

    found = [(k, g, row[k]) for k, g in labels.items() if k in row]
    for k in sorted(set(labels) - set(row)):
        print(f'  ??   {k[0]}/{k[1]}: not in cache (missing file or day not extracted)')
    problems = []
    print(f'{"grade":6} {"score":>6} {"day rank":>9}  frame')
    for k, g, i in sorted(found, key=lambda x: (-GRADES[x[1]], -S.total[x[2]])):
        flag = ''
        if g == 'never' and S.total[i] >= 0:
            flag = '  <-- should be excluded'
            problems.append(f'not excluded: {k[0]}/{k[1]}')
        elif g == 'good' and section[k] == GOLD and not any(
                S.days[j] == S.days[i] and abs(S.ts[j] - S.ts[i]) < timedelta(minutes=args.gap) for j in picks):
            flag = f'  <-- gold, but no pick within {args.gap} min (top {args.per_day}/day)'
            problems.append(f'gold not picked: {k[0]}/{k[1]}')
        r, n = rank[i]
        print(f'{g:6} {S.total[i]:6.2f} {r:4d}/{n:<4d}  {k[0]}/{k[1]}  {S.describe(i)}{flag}')

    graded = [(GRADES[g], S.total[i], k) for k, g, i in found if g != 'never']
    pairs = bad = 0
    worst = []
    per = {}
    for ga, sa, ka in graded:
        for gb, sb, kb in graded:
            if ga > gb and section[ka] == section[kb]:
                pairs += 1
                c = per.setdefault(section[ka], [0, 0])
                c[1] += 1
                if sa <= sb:
                    bad += 1
                    worst.append((sb - sa, ka, sa, kb, sb))
                else:
                    c[0] += 1
    worst.sort(reverse=True)
    if worst:
        print(f'\nout of order (higher grade scored lower), worst first:')
        for gap, ka, sa, kb, sb in worst[:args.show]:
            print(f'  {labels[ka]:4} {ka[0]}/{ka[1]} {sa:5.2f}  <=  {labels[kb]:4} {kb[0]}/{kb[1]} {sb:5.2f}')
        if len(worst) > args.show:
            print(f'  ... {len(worst) - args.show} more')
    gap = timedelta(minutes=args.gap)
    near = lambda i: any(S.days[j] == S.days[i] and abs(S.ts[j] - S.ts[i]) < gap for j in picks)
    gold = [i for k, g, i in found if g == 'good' and section[k] == GOLD]
    good = [i for k, g, i in found if g == 'good' and section[k] != GOLD]
    if len(per) > 1:
        print('\npairs in order by section: ' + '   '.join(
            f'{name or "(top)"} {ok}/{n}' for name, (ok, n) in per.items()))
    print(f'\npairs in grade order: {pairs - bad}/{pairs}'
          f'   gold picked: {sum(map(near, gold))}/{len(gold)}   other good picked: {sum(map(near, good))}/{len(good)}'
          f' (a pick within {args.gap} min; top {args.per_day}/day)'
          f'   never excluded: {sum(S.total[i] < 0 for k, g, i in found if g == "never")}'
          f'/{sum(g == "never" for k, g, i in found)}')
    for p in problems:
        print('  ' + p)


def cmd_dump(args):
    S = scored(args)
    labels = list(detect.LABELS.values())
    cols = (['day', 'name', 'elev', 'score'] + [f'p_{k}' for k in S.parts] + ['det_checked']
            + [f'det_{lab}' for lab in labels] + metrics.COLUMNS)
    print(','.join(cols))
    for i in range(len(S)):
        vals = [S.days[i], S.names[i], f'{S.elev[i]:.2f}', f'{S.total[i]:.3f}']
        vals += [f'{S.parts[k][i]:.3f}' for k in S.parts]
        vals += [str(int(S.det['checked'][i]))] + [f'{S.det[lab][i]:.3f}' for lab in labels]
        vals += [f'{x:.4g}' for x in S.m[i]]
        print(','.join(vals))


def cmd_detect(args):
    """Stage 3: run the detector on candidate frames (see detect.py)."""
    import time
    S = Scored(args, use_det=False)
    ok = S.total >= 0
    mot = score.motion(S.m, S.elev, S.days, S.minutes)
    focus = {}                                   # row -> (cx, cy) zoom point
    cand = set()
    if args.all:
        cand = set(np.flatnonzero(ok))
    else:
        cand |= set(pick(S.days, S.ts, S.total, args.top, args.gap, 0.0))
    for i in np.flatnonzero(ok & (mot >= args.motion)):
        cand.add(i)
        focus[i] = (float(S.m[i, metrics.COL['chg_x']]), float(S.m[i, metrics.COL['chg_y']]))
    if args.known:
        wanted = read_known(args.known)
        cand |= {i for i in range(len(S)) if S.names[i] in wanted.get(S.days[i], ())}
    by_day = {}
    for i in sorted(cand):
        by_day.setdefault(S.days[i], []).append(i)
    todo = {d: [i for i in idx if args.model not in detect.load_day(args.cache, d).get(S.names[i], {})]
            for d, idx in by_day.items()}
    n = sum(len(v) for v in todo.values())
    print(f'{len(cand)} candidate frame(s), {n} not yet run through {args.model}', file=sys.stderr)
    if not n:
        return
    det = detect.Detector(args.model, cpu=args.cpu)
    root = Path(args.root)
    if DAY_RE.match(root.name):
        root = root.parent
    t0, done = time.time(), 0
    bar = Progress(n, 'detect', 'frames')
    for d, idx in sorted(todo.items()):
        data = detect.load_day(args.cache, d)
        for i in idx:
            try:
                dets = det.detect(root / d / S.names[i], focus.get(i))
            except Exception as e:
                bar.write(f'  skip {d}/{S.names[i]}: {e}')
                bar.update(1)
                continue
            data.setdefault(S.names[i], {})[args.model] = dets
            done += 1
            bar.update(1)
            hits = ' '.join(f"{x['label']}:{x['conf']:.2f}" for x in dets if x['conf'] >= 0.2)
            if hits:
                bar.write(f'{d}/{S.names[i]}  {hits}')
        detect.save_day(args.cache, d, data)
    bar.close()


def cmd_report(args):
    S = scored(args)
    idx = pick(S.days, S.ts, S.total, args.per_day, args.gap, args.min_score, args.prominence)
    idx.sort(key=lambda i: (S.days[i], S.names[i]) if args.chrono else -S.total[i])
    if args.limit:
        idx = idx[:args.limit]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    root = Path(args.root).resolve()
    if DAY_RE.match(root.name):
        root = root.parent
    cards = []
    for i in idx:
        src = (root / S.days[i] / S.names[i]).as_uri()
        tip = html.escape(S.describe(i))
        boxes = ''
        if S.det['checked'][i]:
            for d in S.det['boxes'][i]:
                if d['conf'] < 0.2 or d.get('static'):
                    continue
                x, y, w, h = (v * 100 for v in d['bbox'])
                boxes += (f'<span class="box" style="left:{x:.2f}%;top:{y:.2f}%;width:{w:.2f}%;'
                          f'height:{h:.2f}%">{d["label"]} {d["conf"]:.2f}</span>')
        cards.append(
            f'<figure><a href="{src}"><img loading="lazy" src="{src}" title="{tip}">{boxes}</a>'
            f'<figcaption><b>{S.total[i]:.2f}</b> {S.days[i]} {S.names[i][:8].replace("-", ":")} '
            f'<small>sun {S.elev[i]:.0f}&deg;<br>{tip}</small></figcaption></figure>')
    page = f'''<!DOCTYPE html><html><head><meta charset="utf-8"><title>gallery picks</title>
<style>body{{background:#111;color:#ddd;font:13px system-ui;margin:12px}}
main{{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:10px}}
figure{{margin:0}}figure a{{position:relative;display:block}}img{{width:100%;display:block}}
.box{{position:absolute;border:2px solid #ff0;color:#ff0;font-size:11px;line-height:1;
white-space:nowrap}}small{{color:#999}}</style></head>
<body><p>{len(idx)} picks, per-day {args.per_day}, gap {args.gap} min, min score {args.min_score}</p>
<main>{"".join(cards)}</main></body></html>'''
    (out / 'index.html').write_text(page)
    print(out / 'index.html')


def cmd_bundle(args):
    """Zip scores, metrics and sample photos for offline analysis (see bundle.py)."""
    import bundle
    S = scored(args)
    if not len(S):
        sys.exit('nothing cached for those days: run extract first')
    picks = pick(S.days, S.ts, S.total, args.per_day, args.gap, args.min_score, args.prominence)
    root = Path(args.root)
    if DAY_RE.match(root.name):
        root = root.parent
    if not args.zip:
        args.zip = str(HERE / 'out' / f'bundle_{min(S.days)}_{max(S.days)}.zip')
    bundle.build(S, picks, args, root, HERE)


def cmd_export(args):
    """Copy the picked frames, full size, into one folder for browsing."""
    import csv
    import shutil
    S = scored(args)
    if not len(S):
        sys.exit('nothing cached for those days: run extract first')
    picks = pick(S.days, S.ts, S.total, args.per_day, args.gap, args.min_score, args.prominence)
    root = Path(args.root)
    if DAY_RE.match(root.name):
        root = root.parent
    out = Path(args.out or HERE / 'out' / f'picks_{min(S.days)}_{max(S.days)}')
    out.mkdir(parents=True, exist_ok=True)
    order = sorted(picks, key=lambda i: -S.total[i])[:args.limit]
    with open(out / 'picks.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['file', 'rank', 'score', 'day', 'name', 'elev', 'parts'])
        bar = Progress(len(order), 'export', 'files')
        for r, i in enumerate(order, 1):
            bar.update(1)
            stem = f'{S.days[i]}_{Path(S.names[i]).stem}'
            name = f'{r:04d}_{stem}.jpg' if args.by_score else f'{stem}.jpg'
            src = root / S.days[i] / S.names[i]
            dst = out / name
            if args.link:
                if dst.exists() or dst.is_symlink():
                    dst.unlink()
                dst.symlink_to(src.resolve())
            else:
                shutil.copy2(src, dst)
            w.writerow([name, r, f'{S.total[i]:.2f}', S.days[i], S.names[i], f'{S.elev[i]:.1f}', S.describe(i)])
        bar.close()
    print(f'{out}: {len(order)} picks from {len(set(S.days))} days (picks.csv lists them best first)')


def cmd_clock(args):
    """Estimate each sampled day's file-name clock error from dawn/dusk symmetry (see clock.py)."""
    import clock
    from functools import partial
    all_days = find_days(args.root, args.since, args.until, args.day)
    ranges = stale_ranges(args)
    all_days = [d for d in all_days if not day_stale(ranges, d.name)]
    days = all_days if args.all_days else clock.sample_days(all_days, TZ)
    print(f'{len(days)} of {len(all_days)} day(s), {args.jobs} worker(s)', file=sys.stderr)
    work = partial(clock.check_day, step=args.step, tz=TZ, lat=args.lat, lon=args.lon,
                   file_list=day_files, minute_of_day=minute_of_day)
    rows, shots = [], {}
    bar = Progress(len(days), 'clock', 'days')
    with ProcessPoolExecutor(max(1, args.jobs)) as ex:
        for fut in as_completed([ex.submit(work, d) for d in days]):
            row, files = fut.result()
            rows.append(row)
            shots[row['day']] = files
            bar.update(1)
            bar.write(f"{row['day']}  utc{row['utc_offset_h']:+.0f}  noon {row['solar_noon']}  "
                  f"IR {row['ir_am'] or '--:--'}-{row['ir_pm'] or '--:--'} -> {row['ir_offset_min']!s:>4} min  "
                  f"bright {row['lum_am'] or '--:--'}-{row['lum_pm'] or '--:--'} -> {row['lum_offset_min']!s:>4} min"
                  + (f"  [{row['unreadable']} unreadable: {row.get('error', '')}]" if row['unreadable'] else ''))
    bar.close()
    rows.sort(key=lambda r: r['day'])
    out = Path(args.zip or HERE / 'out' / f'clock_{days[0].name}_{days[-1].name}.zip') if days else None
    if out:
        n = clock.write_zip(out, rows, shots, args.max_mb)
        print(f'{out}: {out.stat().st_size / 1e6:.1f} MB, {len(rows)} days, {n} images', file=sys.stderr)


def cmd_stale(args):
    """Find stale-image periods by hashing a few files per day (see stale.py)."""
    from functools import partial
    days = find_days(args.root, args.since, args.until, args.day)
    print(f'{len(days)} day(s), {args.jobs} worker(s)', file=sys.stderr)
    results = []
    reads = 0
    bar = Progress(len(days), 'stale', 'days')
    def show(r):
        if r['spans']:
            n = sum(b - a + 1 for a, b in r['spans'])
            hm = lambda name: name[:5].replace('-', ':')
            bar.write(f"{r['day']}  {n}/{r['frames']} stale  "
                      + ', '.join(f'{hm(a)}-{hm(b)}' for a, b in r['names']) + f"  image {r['hash'][:10]}")

    by_name = {d.name: d for d in days}
    with ProcessPoolExecutor(max(1, args.jobs)) as ex:
        for fut in as_completed([ex.submit(partial(stale_mod.scan_day, file_list=day_files), d) for d in days]):
            r = fut.result()
            results.append(r)
            reads += r['reads']
            bar.update(1)
            show(r)
        bar.close()
        # Stale runs carried over from a neighbouring day, too short for the samples.
        while True:
            again = stale_mod.continued(results)
            if not again:
                break
            futs = [ex.submit(partial(stale_mod.scan_day, file_list=day_files, force_hash=h), by_name[d])
                    for d, h in again]
            redo = {f.result()['day']: f.result() for f in futs}
            if not any(r['spans'] for r in redo.values()):
                break
            results = [redo.get(r['day'], r) for r in results]
            for r in redo.values():
                reads += r['reads']
                show(r)
    ranges = stale_mod.merge(results, timestamp)
    out = Path(args.out or DEFAULT_STALE)
    if args.since or args.until or args.day:
        # Keep ranges found earlier outside the scanned days.
        scanned = {d.name for d in days}
        for s, e in stale_mod.read(out, TZ):
            if s.strftime('%Y-%m-%d') not in scanned and e.strftime('%Y-%m-%d') not in scanned:
                ranges.append((s, e, 'earlier', 0))
        ranges.sort(key=lambda r: r[0])
    stale_mod.write(out, ranges)
    print(f'\n{len(ranges)} stale period(s), {reads} files read:', file=sys.stderr)
    for s, e, h, n in ranges:
        print(f'  {s:%Y-%m-%d %H:%M} .. {e:%Y-%m-%d %H:%M}  ({n} day(s))', file=sys.stderr)
    print(f'written to {out}', file=sys.stderr)


def cmd_regions(args):
    from PIL import Image, ImageDraw
    im = Image.open(args.image).convert('RGB')
    w, h = im.size
    d = ImageDraw.Draw(im)
    colors = ['#ff4040', '#40ff40', '#4080ff', '#ffff40', '#ff40ff', '#40ffff']
    for (name, (x0, y0, x1, y1)), c in zip(metrics.REGIONS.items(), colors):
        d.rectangle([x0 * w, y0 * h, x1 * w - 1, y1 * h - 1], outline=c, width=max(2, w // 400))
        d.text((x0 * w + 8, y0 * h + 8), name, fill=c)
    d.polygon([(x * w, y * h) for x, y in metrics.DRIVEWAY], outline='#ffa000', width=max(2, w // 400))
    d.text((metrics.DRIVEWAY[0][0] * w + 8, metrics.DRIVEWAY[0][1] * h), 'driveway', fill='#ffa000')
    for name, (x0, y0, x1, y1) in (('flare', metrics.FLARE_LAND), ('edge', metrics.FLARE_EDGE)):
        d.rectangle([x0 * w, y0 * h, x1 * w - 1, y1 * h - 1], outline='#ff0000', width=1)
        d.text((x0 * w + 8, y1 * h - 24), name, fill='#ff0000')
    im.save(args.output)


def main():
    if hasattr(signal, 'SIGPIPE'):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # quiet `| head`
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)

    def common(sp, root=True):
        if root:
            sp.add_argument('root', nargs='?', default=DEFAULT_ROOT,
                            help='directory of YYYY-MM-DD/ folders, or one such folder (default: %(default)s)')
        sp.add_argument('--cache', default=str(DEFAULT_CACHE), help='metrics cache dir (default: %(default)s)')
        sp.add_argument('--since', help='first day, YYYY-MM-DD')
        sp.add_argument('--until', help='last day, YYYY-MM-DD')
        sp.add_argument('--day', action='append', help='only this day (repeatable)')
        sp.add_argument('--lat', type=float, default=sun.DEFAULT_LAT)
        sp.add_argument('--lon', type=float, default=sun.DEFAULT_LON)
        sp.add_argument('--stale', help='stale-image ranges to skip (default: stale.txt next to this script)')
        sp.add_argument('--model', default=detect.DEFAULT_MODEL,
                        help='detector whose cached results to use (default: %(default)s)')

    def picking(sp, per_day=3):
        sp.add_argument('--per-day', type=int, default=per_day, help='picks per day (default: %(default)s)')
        sp.add_argument('--gap', type=int, default=10, help='min minutes between picks in a day (default: %(default)s)')
        sp.add_argument('--prominence', type=float, default=score.PROMINENCE,
                        help='how far the score must dip between two picks in a day (default: %(default)s)')
        sp.add_argument('--min-score', type=float, default=score.MIN_SCORE,
                        help='ignore frames scoring below this (default: %(default)s)')
        sp.add_argument('--limit', type=int, help='at most this many, best first')
        sp.add_argument('--chrono', action='store_true', help='sort output by time instead of score')

    sp = sub.add_parser('extract', help='decode images and cache metrics (slow, incremental)')
    common(sp)
    sp.add_argument('-j', '--jobs', type=int, default=os.cpu_count() or 1,
                    help='decoder processes (default: all cores)')
    sp.add_argument('--readers', type=int, default=4,
                    help='threads reading files from disk, one day each (default: %(default)s); '
                         'more helps on SSD or a wide pool, fewer on a single disk')
    sp.add_argument('--force', action='store_true', help='recompute even if cached')
    sp.add_argument('--code-changed', action='store_true',
                    help='also redo days extracted by a different metrics.py (see status)')
    sp.set_defaults(fn=cmd_extract)

    sp = sub.add_parser('status', help='which days are extracted and current')
    common(sp)
    sp.add_argument('-v', '--verbose', action='store_true', help='list current days too')
    sp.set_defaults(fn=cmd_status)

    sp = sub.add_parser('rank', help='score cached metrics and print the best frames')
    common(sp)
    picking(sp, per_day=0)
    sp.set_defaults(fn=cmd_rank)

    sp = sub.add_parser('check', help='score graded example frames and report ordering problems')
    common(sp)
    sp.add_argument('labels', help='file of "YYYY-MM-DD/HH-MM-SS.jpg GRADE" lines (see labels.txt)')
    sp.add_argument('--show', type=int, default=15, help='out-of-order pairs to list (default: %(default)s)')
    sp.add_argument('-v', '--verbose', action='store_true', help='show what was picked instead of misses')
    sp.add_argument('--ignore', default='driveway',
                    help="score components left out, comma-separated: grades ignore vehicles and people "
                         "(default: %(default)s; '' keeps everything)")
    picking(sp)
    sp.set_defaults(fn=cmd_check)

    sp = sub.add_parser('detect', help='run the animal detector on candidate frames (slow, optional)')
    common(sp)
    sp.add_argument('--top', type=int, default=5, help="also check each day's top N aesthetic frames "
                    '(default: %(default)s)')
    sp.add_argument('--gap', type=int, default=10, help='min minutes between those top frames')
    sp.add_argument('--motion', type=float, default=0.2,
                    help='check frames whose motion hint is at least this, 0..1 (default: %(default)s)')
    sp.add_argument('--known', help='also check every frame listed in this labels file')
    sp.add_argument('--all', action='store_true',
                    help='check every non-night frame (slow; for calibrating the motion hint)')
    sp.add_argument('--cpu', action='store_true', help='force CPU even if a GPU is available')
    sp.set_defaults(fn=cmd_detect)

    sp = sub.add_parser('report', help='write an HTML contact sheet of the picks')
    common(sp)
    sp.add_argument('--out', default=str(HERE / 'out'))
    picking(sp)
    sp.set_defaults(fn=cmd_report)

    sp = sub.add_parser('bundle', help='zip scores, metrics and sample photos for offline analysis')
    common(sp)
    picking(sp)
    sp.add_argument('--zip', help='output zip (default: out/bundle_FIRSTDAY_LASTDAY.zip)')
    sp.add_argument('--max-mb', type=float, default=25, help='size cap for the zip (default: %(default)s)')
    sp.add_argument('--seed', type=int, default=1, help='random seed for sampled photos')
    sp.add_argument('--best', type=int, default=20, help='top picks to include (default: %(default)s)')
    sp.add_argument('--moments', type=int, default=5,
                    help='best moments to include neighbouring frames for (default: %(default)s)')
    sp.add_argument('--motion', type=int, default=6, help='motion/animal frames (default: %(default)s)')
    sp.add_argument('--strata-bins', type=int, default=10, help='score bins for random frames')
    sp.add_argument('--strata-per-bin', type=int, default=4, help='random frames per score bin')
    sp.add_argument('--keep-night', action='store_true', help='include deep-night frames in the data')
    sp.add_argument('--window', action='append', metavar='START/END',
                    help='also include every frame in this window at 640 px, e.g. 2025-01-07T15:20/16:20 '
                         '(repeatable; added before the other photos)')
    sp.set_defaults(fn=cmd_bundle)

    sp = sub.add_parser('export', help='copy the picked frames into one folder to look through')
    common(sp)
    picking(sp, per_day=0)
    sp.add_argument('--out', help='folder (default: out/picks_FIRSTDAY_LASTDAY)')
    sp.add_argument('--by-score', action='store_true', help='prefix file names with their rank, best first')
    sp.add_argument('--link', action='store_true', help='symlink instead of copying')
    sp.set_defaults(fn=cmd_export)

    sp = sub.add_parser('clock', help='check file-name times against the sun (dawn/dusk symmetry)')
    common(sp)
    sp.add_argument('--step', type=float, default=10, help='minutes between coarse samples (default: %(default)s)')
    sp.add_argument('--all-days', action='store_true',
                    help='every day instead of the 1st/15th of each month plus days around DST changes')
    sp.add_argument('-j', '--jobs', type=int, default=os.cpu_count() or 1)
    sp.add_argument('--zip', help='output zip (default: out/clock_FIRST_LAST.zip)')
    sp.add_argument('--max-mb', type=float, default=25, help='size cap for the zip (default: %(default)s)')
    sp.set_defaults(fn=cmd_clock)

    sp = sub.add_parser('stale', help='find periods where the camera repeated one stale image')
    common(sp)
    sp.add_argument('-j', '--jobs', type=int, default=os.cpu_count() or 1)
    sp.add_argument('--out', help='where to write the ranges (default: stale.txt next to this script)')
    sp.set_defaults(fn=cmd_stale)

    sp = sub.add_parser('dump', help='CSV of all metrics and score parts')
    common(sp)
    sp.set_defaults(fn=cmd_dump)

    sp = sub.add_parser('regions', help='draw metric regions on an image')
    sp.add_argument('image')
    sp.add_argument('output')
    sp.set_defaults(fn=cmd_regions)

    args = p.parse_args()
    if getattr(args, 'lat', 0) is None or getattr(args, 'lon', 0) is None:
        raise SystemExit('Camera site unknown: pass --lat/--lon, set GALLERY_LAT/GALLERY_LON, '
                         'or create cdale/tools/gallery/site.local.json (see README).')
    if args.cmd == 'check':
        args.since = args.until = None
    args.fn(args)


if __name__ == '__main__':
    main()

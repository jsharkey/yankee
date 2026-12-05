"""Pack scores, metrics and a sample of photos into one zip for offline analysis.

The zip is meant to be uploaded for review, so it is size-capped (--max-mb):
data files go in first, then photos in priority order until the budget is
spent. Photos are downscaled copies; nothing is written outside --out.

Photo categories, in priority order (manifest: photos.csv):
  window   every frame in each --window, at WINDOW_W: sequences for
           designing motion/animal detection
  best     top picks overall, at most one per moment
  daybest  each day's best pick
  moment   neighbours of the best moments, a few minutes either side, to
           design "best of a burst of good frames"
  motion   strongest motion hints / detections, plus a full-res crop
  herd     the busiest frame of each day score.herd fires on
  driveway, flare  frames those penalties hit, to check them
  edge     frames near the night/IR cutoff, partly hidden mountain, fog
  strata   random daylight frames across the whole score range, so bad and
           middling frames are seen too (seeded, reproducible)
"""
import csv
import io
import json
import os
import platform
import random
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

import detect
import metrics
import score
from progress import Progress

PHOTO_W = 1024          # long side of photo copies
WINDOW_W = 640          # long side of --window sequence frames
PHOTO_Q = 80
CROP = (640, 360)       # full-res crop around a motion hint
KEEP_ELEV = -12.0       # frames with the sun below this are left out of the data
MARGIN = 256 * 1024     # bytes kept free under --max-mb for the zip directory


def _git_rev(here):
    try:
        return subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=here, capture_output=True,
                              text=True, timeout=5).stdout.strip() or 'unknown'
    except Exception:
        return 'unknown'


def _photo(path, focus=None, width=PHOTO_W):
    from PIL import Image
    im = Image.open(path)
    if focus is None:
        im.draft('RGB', (width, width))
        im = im.convert('RGB')
        im.thumbnail((width, width), Image.LANCZOS)
    else:
        im = im.convert('RGB')
        w, h = im.size
        x0 = int(min(max(focus[0] * w - CROP[0] / 2, 0), w - CROP[0]))
        y0 = int(min(max(focus[1] * h - CROP[1] / 2, 0), h - CROP[1]))
        im = im.crop((x0, y0, x0 + CROP[0], y0 + CROP[1]))
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=PHOTO_Q)
    return buf.getvalue()


def parse_windows(specs):
    """'2025-01-07T15:20/16:20' -> [(start, end)] as aware local datetimes."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo('America/Denver')
    out = []
    for spec in specs or []:
        a, b = spec.split('/', 1)
        start = datetime.fromisoformat(a).replace(tzinfo=tz)
        end = (datetime.fromisoformat(b) if 'T' in b else
               datetime.fromisoformat(f'{a[:10]}T{b}')).replace(tzinfo=tz)
        out.append((start, end))
    return out


def select(S, picks, args):
    """Ordered list of (reason, row, focus) for photos, highest priority first."""
    rng = random.Random(args.seed)
    n = len(S)
    ok = S.total >= 0
    col = metrics.COL
    out, seen = [], set()

    def add(reason, i, focus=None):
        key = (i, focus is not None)
        if key in seen:
            return False
        seen.add(key)
        out.append((reason, i, focus))
        return True

    # Requested time windows first: every frame, in time order.
    for start, end in parse_windows(args.window):
        for i in range(n):
            if start <= S.ts[i] <= end:
                add('window', i)

    by_score = sorted(picks, key=lambda i: -S.total[i])
    for i in by_score[:args.best]:
        add('best', i)
    best_of_day = {}
    for i in by_score:
        best_of_day.setdefault(S.days[i], i)
    for d in sorted(best_of_day):
        add('daybest', best_of_day[d])

    # Neighbours of the best moments, by time offset in minutes.
    by_time = {}
    for i in range(n):
        by_time.setdefault(S.days[i], []).append(i)
    for i in by_score[:args.moments]:
        for off in (-8, -4, -2, 2, 4, 8):
            t = S.ts[i] + timedelta(minutes=off)
            cands = [j for j in by_time[S.days[i]] if abs(S.ts[j] - t) <= timedelta(seconds=40)]
            if cands:
                add('moment', cands[0])

    mot = score.motion(S.m, S.elev, S.days, S.minutes)
    animal = S.det['animal'] if S.det is not None else np.zeros(n)
    hot = [i for i in np.argsort(-(mot + 2 * animal)) if ok[i] and (mot[i] > 0.1 or animal[i] > 0.2)]
    for i in hot[:args.motion]:
        add('motion', i)
        add('motion-crop', i, (float(S.m[i, col['chg_x']]), float(S.m[i, col['chg_y']])))

    # Herds (score.herd): the busiest frame of each day with one, most
    # sustained days first, to check what it finds.
    herd = S.parts['herd'] / score.WEIGHTS['herd']
    herd_days = {}
    for i in np.flatnonzero(ok & (herd > 0.5)):
        herd_days.setdefault(S.days[i], []).append(i)
    for d in sorted(herd_days, key=lambda d: -len(herd_days[d]))[:args.motion]:
        add('herd', max(herd_days[d], key=lambda i: (herd[i], S.m[i, col['chg_blocks']])))

    # The driveway and flare penalties, to check them.
    for part, k in (('driveway', 5), ('flare', 3)):
        hits = [i for i in np.argsort(S.parts[part]) if ok[i] and S.parts[part][i] < 0]
        for i in rng.sample(hits, min(k, len(hits))):
            add(part, i)

    # Edges of the exclusion rules and penalties.
    gray = S.m[:, col['gray_frac']]
    exc = score.excluded(S.m, S.elev)
    excluded_twilight = [i for i in range(n) if exc[i] and S.elev[i] > score.NIGHT_ELEV - 4]
    for i in sorted(excluded_twilight, key=lambda i: -S.elev[i])[:3]:
        add('edge-excluded', i)
    dim_ok = [i for i in range(n) if not exc[i] and S.elev[i] < -4]
    for i in sorted(dim_ok, key=lambda i: S.elev[i])[:3]:
        add('edge-included', i)
    ir_day = [i for i in range(n) if gray[i] > 0.5 and S.elev[i] > 0]
    for i in rng.sample(ir_day, min(2, len(ir_day))):
        add('edge-grey', i)
    hidden = S.parts['hidden'] / score.WEIGHTS['hidden']
    part_hidden = [i for i in range(n) if ok[i] and 0.3 < hidden[i] < 0.8 and S.elev[i] > -4]
    for i in rng.sample(part_hidden, min(4, len(part_hidden))):
        add('edge-hidden', i)
    fog = S.parts['fog'] / score.WEIGHTS['fog']
    foggy = [i for i in range(n) if fog[i] > 0.2 and S.elev[i] > -4]
    for i in rng.sample(foggy, min(3, len(foggy))):
        add('edge-fog', i)

    # Stratified random daylight frames across the score range.
    daylight = [i for i in range(n) if ok[i] and S.elev[i] > -6]
    if daylight:
        lo, hi = np.percentile(S.total[daylight], [0, 100])
        bins = np.linspace(lo, hi + 1e-6, args.strata_bins + 1)
        strata = []
        for b in range(args.strata_bins):
            members = [i for i in daylight if bins[b] <= S.total[i] < bins[b + 1]]
            strata.append(rng.sample(members, min(args.strata_per_bin, len(members))))
        # Interleave so a budget cut still covers every bin.
        for k in range(args.strata_per_bin):
            for members in strata:
                if k < len(members):
                    add('strata', members[k])
    return out


def build(S, picks, args, root, here):
    out = Path(args.zip)
    out.parent.mkdir(parents=True, exist_ok=True)
    budget = int(args.max_mb * 1024 * 1024) - MARGIN
    keep = np.flatnonzero(S.elev >= KEEP_ELEV) if not args.keep_night else np.arange(len(S))
    rank = {}
    by_day = {}
    for i in range(len(S)):
        by_day.setdefault(S.days[i], []).append(i)
    for d, idx in by_day.items():
        for r, i in enumerate(sorted(idx, key=lambda i: -S.total[i])):
            rank[i] = r + 1
    pickset = set(picks)

    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        # --- data -----------------------------------------------------------
        buf = io.BytesIO()
        np.savez_compressed(
            buf, version=metrics.METRICS_VERSION, columns=np.array(metrics.COLUMNS),
            days=np.array([S.days[i] for i in keep]), names=np.array([S.names[i] for i in keep]),
            elev=S.elev[keep].astype(np.float32), metrics=S.m[keep].astype(np.float16))
        zf.writestr('metrics.npz', buf.getvalue(), compress_type=zipfile.ZIP_STORED)

        parts = list(S.parts)
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(['day', 'name', 'elev', 'score', 'day_rank', 'picked'] + parts)
        for i in keep:
            w.writerow([S.days[i], S.names[i], f'{S.elev[i]:.1f}', f'{S.total[i]:.3f}', rank[i],
                        int(i in pickset)] + [f'{S.parts[k][i]:.3f}' for k in parts])
        zf.writestr('scores.csv', s.getvalue())

        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(['day', 'frames', 'scored', 'excluded', 'best', 'best_score', 'picks'])
        for d in sorted(by_day):
            idx = by_day[d]
            ok = [i for i in idx if S.total[i] >= 0]
            best = max(idx, key=lambda i: S.total[i])
            dp = sorted((i for i in idx if i in pickset), key=lambda i: S.ts[i])
            w.writerow([d, len(idx), len(ok), len(idx) - len(ok), S.names[best], f'{S.total[best]:.2f}',
                        ' '.join(S.names[i][:5] for i in dp)])
        zf.writestr('days.csv', s.getvalue())

        dets = {d: detect.load_day(args.cache, d) for d in sorted(by_day)}
        dets = {d: v for d, v in dets.items() if v}
        if dets:
            zf.writestr('detect.json', json.dumps(dets))

        # --- photos ---------------------------------------------------------
        chosen = select(S, picks, args)
        manifest = io.StringIO()
        mw = csv.writer(manifest)
        mw.writerow(['file', 'reason', 'day', 'name', 'score', 'day_rank', 'elev', 'parts'])
        counts, skipped = {}, {}
        num = 0
        bar = Progress(len(chosen), 'bundle photos', 'photos')
        for reason, i, focus in chosen:
            bar.update(1)
            if zf.fp.tell() > budget:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            try:
                data = _photo(root / S.days[i] / S.names[i], focus,
                              WINDOW_W if reason == 'window' else PHOTO_W)
            except Exception as e:
                bar.write(f'  skip photo {S.days[i]}/{S.names[i]}: {e}')
                continue
            if zf.fp.tell() + len(data) > budget:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            num += 1
            name = f'photos/{num:03d}_{reason}_{S.days[i]}_{S.names[i][:8]}.jpg'
            zf.writestr(name, data, compress_type=zipfile.ZIP_STORED)
            counts[reason] = counts.get(reason, 0) + 1
            mw.writerow([name, reason, S.days[i], S.names[i], f'{S.total[i]:.3f}', rank[i],
                         f'{S.elev[i]:.1f}', S.describe(i)])
        bar.close()
        zf.writestr('photos.csv', manifest.getvalue())

        info = {
            'created': datetime.now().isoformat(timespec='seconds'),
            'git': _git_rev(here), 'metrics_version': metrics.METRICS_VERSION,
            'python': platform.python_version(), 'args': {k: v for k, v in vars(args).items()
                                                         if isinstance(v, (str, int, float, bool, type(None)))},
            'days': len(by_day), 'frames': len(S), 'frames_in_data': int(len(keep)),
            'picks': len(picks), 'photos': counts, 'photos_skipped_for_size': skipped,
            'weights': score.WEIGHTS,
        }
        zf.writestr('bundle.json', json.dumps(info, indent=1, default=str))
    size = os.path.getsize(out)
    print(f'{out}: {size / 1e6:.1f} MB, {len(by_day)} days, {len(S)} frames, '
          f'{sum(counts.values())} photos {counts}' + (f', skipped for size {skipped}' if skipped else ''))

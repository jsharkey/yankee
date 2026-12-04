"""Check how far each day's file-name clock is from the sun.

The camera switches between colour and IR (night) mode at a light level, and
the frame brightness crosses any threshold at matching sun elevations at dawn
and at dusk. So the midpoint of the morning and evening switches should fall
on solar noon. The difference is the error of the file-name clock for that
day: ~0 if names are true Mountain time, +60 if they are an hour fast (e.g.
Central time), and a jump at a DST change if one clock follows DST and the
other doesn't. Terrain hides the horizon a little differently east and west,
so expect a constant bias of some minutes; what matters is jumps.

Only a sample of days is read (the 1st and 15th of each month, plus the days
around each DST change), and of each only frames within 2.5 h of the
expected dawn and dusk: every --step minutes, then every frame around each
switch, at 1/8 scale. About 50-80 frames per day. The optional zip holds the numbers plus, per day, small frames at
the morning and evening switches and full-resolution crops of the camera's
burned-in clock, to compare against the file names.
"""
import csv
import io
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

import metrics
import sun

COLOUR_MAX_GRAY = 0.85     # gray_frac below this: colour (day) mode
LUM_LEVEL = 0.15           # brightness threshold for the second estimate
OSD_BOX = (0.68, 0.0, 1.0, 0.09)   # the camera's burned-in date/time, top right
FRAME_W = 640


def dst_days(years, tz):
    """Days on which the UTC offset changes, for the given years."""
    out = set()
    for y in years:
        d = date(y, 1, 1)
        prev = datetime(y, 1, 1, 12, tzinfo=tz).utcoffset()
        while d.year == y:
            off = datetime(d.year, d.month, d.day, 12, tzinfo=tz).utcoffset()
            if off != prev:
                out.add(d)
            prev = off
            d += timedelta(days=1)
    return out


def sample_days(day_dirs, tz, every=(1, 15), around_dst=1):
    """Day folders to check: fixed days of the month, plus days around DST changes."""
    by_name = {d.name: d for d in day_dirs}
    years = {int(n[:4]) for n in by_name}
    want = set()
    for n in by_name:
        if int(n[8:10]) in every:
            want.add(n)
    for d in dst_days(years, tz):
        for k in range(-around_dst, around_dst + 1):
            want.add((d + timedelta(days=k)).isoformat())
    return [by_name[n] for n in sorted(want) if n in by_name]


def solar_noon(day, tz, lat, lon):
    """Local clock minute of the sun's highest point on that date."""
    d = datetime.strptime(day, '%Y-%m-%d').replace(hour=10, tzinfo=tz)
    best, best_e = 0, -99.0
    for m in range(0, 241):
        t = d + timedelta(minutes=m)
        e = sun.elevation(t, lat, lon)
        if e > best_e:
            best, best_e = m, e
    return 600 + best


def _crossing(day, tz, lat, lon, level, morning):
    """Clock minute when the sun crosses `level` degrees (rising or setting)."""
    base = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=tz)
    rng = range(0, 720) if morning else range(1439, 719, -1)
    for m in rng:
        if sun.elevation(base + timedelta(minutes=m), lat, lon) >= level:
            return m
    return 360 if morning else 1080


def check_day(day_dir, step, tz, lat, lon, file_list, minute_of_day, window=150):
    """Numbers for one day; runs in a worker.

    Reads only frames within `window` minutes of the expected dawn and dusk:
    first every `step` minutes, then every frame between the two samples
    that bracket each switch.
    """
    files = file_list(day_dir)
    tm = np.array([minute_of_day(f.name) for f in files])
    day = day_dir.name
    noon = solar_noon(day, tz, lat, lon)
    cache = {}

    def state(i):
        if i not in cache:
            try:
                rgb, hsv, _ = metrics.load(files[i])
                colour = float((hsv[..., 1] < 0.06).mean()) < COLOUR_MAX_GRAY
                # IR frames can be bright: brightness only counts in colour mode.
                cache[i] = (colour, colour and float(rgb.mean()) > LUM_LEVEL)
            except Exception:
                cache[i] = None
        return cache[i]

    def find(kind, morning):
        k = 0 if kind == 'ir' else 1
        centre = _crossing(day, tz, lat, lon, -4, morning)
        lo, hi = centre - window, centre + window
        idx = [i for i in range(len(files)) if lo <= tm[i] <= hi]
        if not morning:
            idx = idx[::-1]
        coarse, last = [], -1e9
        for i in idx:
            if abs(tm[i] - last) >= step:
                coarse.append(i)
                last = tm[i]
        prev = None
        hits = [c for c in coarse if state(c) is not None]
        for a, b in zip(hits, hits[1:] + [None]):
            on = state(a)[k] and (b is None or state(b)[k])
            if on:
                if prev is None:
                    return None             # already switched at the window edge
                # Refine: every frame between the last "off" sample and this one.
                between = [i for i in idx if min(tm[prev], tm[a]) <= tm[i] <= max(tm[prev], tm[a])]
                if not morning:
                    between = between[::-1]
                for j, i in enumerate(between):
                    nxt = between[j + 1] if j + 1 < len(between) else a
                    if state(i) is not None and state(i)[k] and state(nxt) is not None and state(nxt)[k]:
                        return i
                return a
            if not state(a)[k]:
                prev = a
        return None

    row = {'day': day, 'frames': len(files), 'solar_noon': _hm(noon),
           'utc_offset_h': datetime.strptime(day, '%Y-%m-%d').replace(hour=12, tzinfo=tz)
           .utcoffset().total_seconds() / 3600}
    out_files = {}
    for kind in ('ir', 'lum'):
        ia, ip = find(kind, True), find(kind, False)
        am = None if ia is None else float(tm[ia])
        pm = None if ip is None else float(tm[ip])
        row[f'{kind}_am'], row[f'{kind}_pm'] = _hm(am), _hm(pm)
        for which, t in (('am', am), ('pm', pm)):
            row[f'{kind}_{which}_elev'] = '' if t is None else round(_elev(day, t, tz, lat, lon), 1)
        row[f'{kind}_offset_min'] = '' if am is None or pm is None else round((am + pm) / 2 - noon)
        if kind == 'ir':
            out_files = {'am': None if ia is None else files[ia], 'pm': None if ip is None else files[ip]}
    if len(files):
        out_files['noon'] = files[int(np.argmin(np.abs(tm - noon)))]
    row['sampled'] = len(cache)
    row['unreadable'] = sum(v is None for v in cache.values())
    bad = next((files[i] for i, v in cache.items() if v is None), None)
    if bad is not None:
        try:
            metrics.load(bad)
        except Exception as e:
            row['error'] = f'{bad.name}: {type(e).__name__}: {e}'[:200]
    return row, out_files


def _elev(day, minute, tz, lat, lon):
    # Wall-clock arithmetic, as gallery.timestamp() reads file names.
    t = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=tz) + timedelta(minutes=float(minute))
    return sun.elevation(t, lat, lon)


def _hm(m):
    if m is None:
        return ''
    m = int(round(m))
    return f'{m // 60:02d}:{m % 60:02d}'


def _nearest(picked, t):
    if t is None or not picked:
        return None
    return min(picked, key=lambda p: abs(p[0] - t))[1]


def _jpeg(im, q=80):
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=q)
    return buf.getvalue()


def photos(f):
    """(small frame, full-res crop of the burned-in clock) as JPEG bytes."""
    from PIL import Image
    im = Image.open(f)
    im = im.convert('RGB')
    w, h = im.size
    x0, y0, x1, y1 = OSD_BOX
    osd = im.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
    small = im.copy()
    small.thumbnail((FRAME_W, FRAME_W))
    return _jpeg(small, 75), _jpeg(osd, 85)


COLUMNS = ['day', 'frames', 'sampled', 'unreadable', 'error', 'utc_offset_h', 'solar_noon',
           'ir_am', 'ir_pm', 'ir_am_elev', 'ir_pm_elev', 'ir_offset_min',
           'lum_am', 'lum_pm', 'lum_am_elev', 'lum_pm_elev', 'lum_offset_min']


def write_csv(rows):
    s = io.StringIO()
    w = csv.DictWriter(s, COLUMNS, extrasaction='ignore')
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return s.getvalue()


def write_zip(path, rows, shots, max_mb):
    """rows: per-day dicts; shots: {day: {'am'|'pm'|'noon': path}}."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    budget = int(max_mb * 1024 * 1024) - 128 * 1024
    n = 0
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('clock.csv', write_csv(rows))
        zf.writestr('README.txt', __doc__)
        # Clock crops first (tiny, and what matters), then frames.
        for want_frame in (False, True):
            for day in sorted(shots):
                for which, f in sorted(shots[day].items()):
                    if f is None:
                        continue
                    try:
                        small, osd = photos(f)
                    except Exception:
                        continue
                    data = small if want_frame else osd
                    if zf.fp.tell() + len(data) > budget:
                        continue
                    kind = 'frame' if want_frame else 'clock'
                    zf.writestr(f'{kind}/{day}_{which}_{Path(f).stem}.jpg', data,
                                compress_type=zipfile.ZIP_STORED)
                    n += 1
    return n

"""The "is this a good photo" algorithm, run over cached metrics.

This is the file to iterate on. It only sees the metric matrix (see
metrics.COLUMNS) and the sun elevation, so a re-score of years of images takes
seconds. Each component is roughly 0..1 before weighting; `rank`/`check`
print the weighted components so you can see why a frame scored as it did.
"""
import numpy as np

import metrics
from metrics import COL
from progress import Progress

# Frames below this are never picked.
MIN_SCORE = 3.0

# Two picks on one day must be separated by a dip in score at least this deep;
# otherwise they are one moment and only its best frame is picked.
PROMINENCE = 1.0

WEIGHTS = {
    'light': 0.6,      # sun near the horizon: blue hour / golden hour
    'sunset': 4.0,     # warm (red/orange/pink/gold) sky: the main event
    'colorful': 2.0,   # overall sky colourfulness
    'alpenglow': 0.3,  # warm light on the summit (common on any clear dawn/dusk;
                       # on snow see alpensnow)
    'golden': 0.5,     # warm low sun on the meadow
    'sunlit': 0.3,     # direct sun on the land (crisp shadows), daytime
    'drama': 0.8,      # textured clouds while the land is sunlit
    'snowcap': 1.0,    # snow on the peak, visible (not fogged in)
    'snowlight': 1.0,  # snowcapped peak in dawn/dusk light (pastel skies too)
    'snow': 0.5,       # snow on the ground
    'redsky': 3.0,     # red/orange-red/pink in the sky with a low sun
    'warmcool': 3.0,   # warm-lit clouds against blue sky, side by side (and
                       # pink/peach pastels against pale blue)
    'verdant': 2.0,    # lush green meadow under a colourful sky
    'pastel': 2.0,     # much of the sky in soft pink/peach
    'alpensnow': 2.0,  # warm light on a snowy peak
    'stormlight': 0.5, # dramatic clouds over land lit by a low sun
    'clouds': 0.3,     # structure in the sky rather than flat blue/grey
    'litclouds': 1.2,  # textured clouds while the sun is low enough to light them warmly
    'contrast': 0.3,   # daytime tonal range: storm light works without any colour
    'animal': 2.5,     # detector (gallery.py detect) found an animal
    'motion': 0.5,     # compact change vs neighbouring frames, not yet run
                       # through the detector: a hint only
    'herd': 2.5,       # animals grazing in the meadow: change off the gravel
                       # that keeps up for many minutes
    'driveway': -2.0,  # vehicle parked or person/vehicle moving on the gravel
    'flare': -2.0,     # lens flare: red ghost over the land, or glow up the left edge
    'dark': -1.5,      # underexposed
    'fog': -2.0,       # whole valley fogged in
    'hidden': -2.5,    # mountain hidden by cloud (partly covered is fine)
}

# Red/pink fraction of the sky (sky_hue bins) -> 0..1 for 'redsky'.
RED_SKY = (0.01, 0.05)
# Local warm/cool range of the sky (sky_wc) -> 0..1 for 'warmcool'. Clear and
# overcast skies sit at 0.02-0.04; the best-of 5s at 0.05-0.15.
WARM_COOL = (0.03, 0.12)
# Pastel (pale but bright warm) fraction of the sky band -> 0..1 for 'pastel'.
# Among skies that already score well, the best-of 5s have ~0.24 of it,
# the rest ~0.18.
PASTEL = (0.12, 0.28)
# Meadow green chromaticity (fg_gchrom) -> 0..1 for 'verdant': dry or snowy
# ground ~0.33-0.36, lush late spring and summer 0.38-0.40.
VERDANT = (0.36, 0.39)
# alpensnow keeps this share without anything interesting in the sky.
ALPENSNOW_PLAIN = 0.25

# Detector confidence -> 0..1 for the 'animal' component.
ANIMAL_CONF = (0.20, 0.70)

# "Night": sun far below the horizon, or the camera in IR (monochrome) mode.
# IR only kicks in when it's dark, so a grey overcast midday isn't mistaken
# for it.
NIGHT_ELEV = -10.0
IR_GRAY_FRAC = 0.85
IR_MAX_ELEV = 8.0


# Parked vehicles: each frame's driveway signature (metrics.DRV_BLOCKS) is
# compared with the median of other days at the same time of day, so tree
# shadows, which fall the same way from day to day, cancel out. A block counts
# as different when its brightness differs by more than DRV_DEV (log ratio).
DRV_REF_DAYS = 14       # other days within this many days form the reference
DRV_REF_MIN = 15        # ... at a time of day within this many minutes
DRV_REF_MIN_DAYS = 4    # fewer reference days than this: no verdict
DRV_DEV = 0.5
DRV_BLOCKS = (3, 7)     # changed blocks -> 0..1; a truck covers ~6
DRV_MAX_FRAC = 0.4      # more of the driveway than this changed: snow, a
                        # different light; not a vehicle

# Snow melting off the gravel (or falling on it) changes a block as much as
# a car does. A changed block doesn't count when it is bare brown dirt that
# was brighter (snow) on the reference days, or white that was brown dirt:
# dirt is warm and saturated (warmth 0.11-0.33, saturation 0.30+ in winter
# 2024-25), cars neutral (warmth ~0, saturation <0.25).
DRV_DIRT_WARM = 0.10
DRV_DIRT_SAT = 0.28
DRV_DIRT_LUM = 0.09     # absolute brightness; dark blocks at dusk aren't judged
DRV_WHITE_SAT = 0.15

# Camera aim: each frame's skyline (metrics sky_y*) against the median of
# the other days within AIM_REF_DAYS (frames with the sun above 5 deg and a
# strong skyline). The best horizontal shift (up to AIM_MAX_DX column bands
# of 1/64 frame) and vertical offset are fitted on the stronger half of the
# columns. A good fit (residual < AIM_FIT) that is shifted by AIM_DX bands or
# AIM_DY of the frame height means the camera was knocked: July 2024 had
# shifts of 2-4 bands / 3-18%; aligned frames stay within 1 band and 3%.
# Frames where storm or fog hides all but the near hill can be flagged too;
# they score low anyway.
AIM_REF_DAYS = 14
AIM_MAX_DX = 4
AIM_DX = 2
AIM_DY = 0.03
AIM_FIT = 0.02
AIM_MIN_FRAMES = 5     # daylight frames for a day to serve as reference

# Motion at the same spot and time of day on several days is light moving
# over the scenery (sunrise on a tree), not an animal.
RECUR_DIST = 0.04       # frame fractions
RECUR_MIN = 30
RECUR_DAYS = 2          # other days with the same change -> ignored

# Herds: elk or deer grazing in the meadow change dozens of blocks in every
# frame, spread over the foreground, for an hour or more; they wander onto
# the gravel too. People and vehicles stay on the gravel or pass in a few
# minutes; cloud shadows and haze change the valley band above HERD_MIN_Y.
# A frame qualifies when its change is this big and below HERD_MIN_Y. A herd
# needs many qualifying frames within +-HERD_NEAR minutes, and some of them
# centred off the driveway within +-HERD_FAR. Winter 2024-25: the two elk
# afternoons reach 21 near / 16-25 off-gravel; no other day in the month
# passes 2 off-gravel (people shovelling and parking: up to 12 near).
# February 2025: people unloading cars just off the gravel looked like a
# herd; a vehicle parked nearby (parked()) now vetoes it.
HERD_BLOCKS = 10
HERD_MAX = 0.5          # chg_max
HERD_MIN_Y = 0.62
HERD_NEAR = 10          # minutes either side
HERD_FAR = 30
HERD_COUNT = (4, 10)    # qualifying frames within HERD_NEAR -> 0..1
HERD_OFF = (3, 7)       # ... centred off the driveway within HERD_FAR -> 0..1
HERD_PARKED = (0.3, 0.8)  # median parked() nearby -> veto
HERD_ELEV = (-7, -5)    # sun elevation -> 0..1: the foreground is quiet in
                        # dusk until the IR switch (~-7), and elk graze late


def ramp(x, lo, hi):
    """0 at lo, 1 at hi, clipped. Works for lo > hi too (falling ramp)."""
    return np.clip((x - lo) / (hi - lo), 0.0, 1.0)


def day_level(values, days, elev, min_elev=15.0):
    """Replace a per-frame metric with that day's midday median where possible.

    Snow is hard to judge at twilight (everything is dim and tinted) but
    obvious under a high sun, and it doesn't change much within a day.
    Days with no midday frames keep the per-frame values.
    """
    out = values.copy()
    days = np.asarray(days)
    for d in np.unique(days):
        sel = days == d
        mid = sel & (elev > min_elev)
        if mid.sum() >= 3:
            out[sel] = np.median(values[mid])
    return out


def excluded(m, elev):
    """Frames never considered: deep twilight/night, or the camera in IR mode."""
    return (elev < NIGHT_ELEV) | ((m[:, COL['gray_frac']] > IR_GRAY_FRAC) & (elev < IR_MAX_ELEV))


def _raw_motion(m, elev=None):
    g = lambda c: m[:, COL[c]]
    # Near foreground only (animals far out in the valley are a few pixels;
    # headlights there at dusk are compact changes too), and only in usable
    # light.
    out = ramp(g('chg_max'), 0.25, 0.6) * ramp(g('chg_spread'), 0.25, 0.08) * (g('chg_y') >= 0.60)
    if elev is not None:
        out = out * ramp(elev, -4, -1)
    return out


# The parking spots right under the camera, either side of the gravel's
# near end: a car's roof box or people walking past fill a corner (July
# 2024: both counted as animal motion).
NEAR_CORNERS = [(0.00, 0.88, 0.15, 1.00), (0.70, 0.92, 1.00, 1.00)]   # x0, y0, x1, y1


def in_driveway(m):
    """Change centred on the gravel or in a parking corner under the camera."""
    x, y = m[:, COL['chg_x']], m[:, COL['chg_y']]
    out = metrics.inside(metrics.DRIVEWAY, x, y)
    for x0, y0, x1, y1 in NEAR_CORNERS:
        out |= (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    return out


def recurring(m, mot, days, minutes):
    """Rows whose change is at the same spot and time of day on other days."""
    out = np.zeros(len(m), dtype=bool)
    if days is None or minutes is None:
        return out
    idx = np.flatnonzero(mot > 0.1)
    if not len(idx):
        return out
    # Sorted by time of day, each row only looks at rows within RECUR_MIN
    # (comparing every pair took hours on a year of windy days).
    t = np.asarray(minutes, dtype=np.float32)[idx]
    order = np.argsort(t, kind='stable')
    idx, t = idx[order], t[order]
    x, y = m[idx, COL['chg_x']], m[idx, COL['chg_y']]
    _, d = np.unique(np.asarray(days)[idx], return_inverse=True)
    lo = np.searchsorted(t, t - RECUR_MIN, 'left')
    hi = np.searchsorted(t, t + RECUR_MIN, 'right')
    bar = Progress(len(idx), 'score: recurring motion', 'frames')
    for k in range(len(idx)):
        if k % 1000 == 0:
            bar.update(min(1000, len(idx) - k))
        a, b = lo[k], hi[k]
        near = ((np.abs(x[a:b] - x[k]) <= RECUR_DIST) & (np.abs(y[a:b] - y[k]) <= RECUR_DIST)
                & (d[a:b] != d[k]))
        if near.sum() >= RECUR_DAYS:
            out[idx[k]] = len(np.unique(d[a:b][near])) >= RECUR_DAYS
    bar.close()
    return out


def motion(m, elev=None, days=None, minutes=None):
    """0..1: a strong, compact change against the neighbouring frames, off the driveway.

    Wind in the trees and exposure drift make change scattered across the
    frame; an animal (near or far) makes one cluster. Changes on the driveway
    are people and vehicles (see driveway_motion), and changes that recur at
    the same place and time on other days are light, not animals (needs
    days and minutes). Also used by `gallery.py detect` to pick candidates.
    """
    mot = _raw_motion(m, elev)
    out = mot * ~in_driveway(m)
    return out * ~recurring(m, out, days, minutes)


def driveway_motion(m, elev=None):
    """0..1: a compact change centred on the driveway: someone coming or going."""
    return _raw_motion(m, elev) * in_driveway(m)


def herd(m, elev, days, minutes, park=None):
    """0..1 per row: sustained, widespread change in the foreground (grazing animals).

    Unlike motion(), the change needn't be compact: a herd is spread over the
    foreground. It must keep up for many minutes, and not only on the
    driveway (see HERD_*). Needs days and minutes; 0 without them.
    park, parked() per row if already computed: a vehicle parked through
    +-HERD_NEAR minutes (median, since elk on the gravel trip parked() in
    odd frames) means people unloading and walking about, not a herd.
    """
    n = len(m)
    out = np.zeros(n, dtype=np.float32)
    if days is None or minutes is None or not n:
        return out
    g = lambda c: m[:, COL[c]]
    q = ((g('chg_blocks') >= HERD_BLOCKS) & (g('chg_max') > HERD_MAX) & (g('chg_y') >= HERD_MIN_Y)
         & (elev > HERD_ELEV[0]) & ~excluded(m, elev))
    q &= ~recurring(m, q.astype(np.float32), days, minutes)
    off = q & ~in_driveway(m)
    days = np.asarray(days)
    t = np.asarray(minutes, dtype=np.float64)

    def count(mask, rows, tt, w):
        c = np.concatenate([[0], np.cumsum(mask[rows])])
        return c[np.searchsorted(tt, tt + w, 'right')] - c[np.searchsorted(tt, tt - w, 'left')]

    for d in np.unique(days[off]):
        rows = np.flatnonzero(days == d)
        rows = rows[np.argsort(t[rows], kind='stable')]
        tt = t[rows]
        veto = 1.0
        if park is not None:
            lo = np.searchsorted(tt, tt - HERD_NEAR, 'left')
            hi = np.searchsorted(tt, tt + HERD_NEAR, 'right')
            pr = np.asarray(park)[rows]
            veto = 1 - ramp(np.array([np.median(pr[a:b]) for a, b in zip(lo, hi)]), *HERD_PARKED)
        out[rows] = veto * (np.minimum(ramp(count(q, rows, tt, HERD_NEAR), *HERD_COUNT),
                                ramp(count(off, rows, tt, HERD_FAR), *HERD_OFF))
                     # Frames with nothing changing (the herd out of view or
                     # still) get less.
                     * ramp(g('chg_blocks')[rows], 2, HERD_BLOCKS) * ramp(elev[rows], *HERD_ELEV))
    return out


def parked(m, elev, days, minutes):
    """0..1 per row: something on the driveway that isn't there on other days."""
    n = len(m)
    out = np.zeros(n, dtype=np.float32)
    if minutes is None or not n:
        return out
    c0 = COL['drv0']
    k = len(metrics.DRV_BLOCKS)
    sig = np.log(np.maximum(m[:, c0:c0 + k], 0.05))
    warm = m[:, COL['drw0']:COL['drw0'] + k]
    sat = m[:, COL['drs0']:COL['drs0'] + k]
    lum = m[:, c0:c0 + k] * m[:, [COL['drv_med']]]
    dirt = (warm > DRV_DIRT_WARM) & (sat > DRV_DIRT_SAT) & (lum > DRV_DIRT_LUM)
    white = sat < DRV_WHITE_SAT
    ok = (elev > -4) & ~excluded(m, elev)
    dnum = np.array([np.datetime64(d, 'D').astype(np.int64) for d in days])
    tbin = (np.asarray(minutes) // 10).astype(np.int64)
    # Median signature of each (day, 10-minute bin) first, so one day's
    # dozens of frames don't outvote another's.
    keys = {}
    for i in np.flatnonzero(ok):
        keys.setdefault((dnum[i], tbin[i]), []).append(i)
    kd = np.array([a for a, _ in keys], dtype=np.int64)
    kb = np.array([b for _, b in keys], dtype=np.int64)
    kmed = np.stack([np.median(sig[v], axis=0) for v in keys.values()]) if keys else np.zeros((0, k))
    kdirt = np.stack([np.mean(dirt[v], axis=0) for v in keys.values()]) if keys else np.zeros((0, k))
    span = DRV_REF_MIN // 10 + 1
    # Keys sorted by day, so each key's reference is searched in a window
    # (years of days would make an all-pairs search slow).
    order = np.argsort(kd, kind='stable')
    kd_sorted = kd[order]
    bar = Progress(len(keys), 'score: parked check', '10-min slots')
    for j, ((d, b), rows) in enumerate(keys.items()):
        bar.update(1)
        lo = np.searchsorted(kd_sorted, d - DRV_REF_DAYS, 'left')
        hi = np.searchsorted(kd_sorted, d + DRV_REF_DAYS, 'right')
        cand = order[lo:hi]
        ref = cand[(kd[cand] != d) & (np.abs(kb[cand] - b) <= span)]
        if len(np.unique(kd[ref])) < DRV_REF_MIN_DAYS:
            continue
        refsig = np.median(kmed[ref], axis=0)
        refdirt = np.mean(kdirt[ref], axis=0) > 0.5
        dev = sig[rows] - refsig
        # Snow gone (dirt now, brighter before) or come (white now, dirt before).
        ground = ((dirt[rows] & (dev < 0)) | (white[rows] & refdirt & (dev > 0)))
        changed = ((np.abs(dev) > DRV_DEV) & ~ground).sum(axis=1)
        v = ramp(changed, *DRV_BLOCKS)
        v[changed > DRV_MAX_FRAC * k] = 0
        out[rows] = v
    bar.close()
    return out


def off_aim(m, elev, days):
    """Bool per row: the camera's view is shifted from the neighbouring days' (see AIM_*)."""
    n = len(m)
    out = np.zeros(n, dtype=bool)
    if days is None or not n:
        return out
    k = metrics.AIM_COLS
    ys = m[:, COL['sky_y0']:COL['sky_y0'] + k]
    es = m[:, COL['sky_e0']:COL['sky_e0'] + k]
    days = np.asarray(days)
    dnum = np.array([np.datetime64(d, 'D').astype(np.int64) for d in days])
    ok = (elev > 5) & ~excluded(m, elev)
    strength = np.median(es, axis=1)
    udays = np.unique(dnum)
    med = {}
    for d in udays:
        r = ok & (dnum == d)
        if r.sum() >= AIM_MIN_FRAMES:
            strong = r & (strength >= np.median(strength[r]))
            med[d] = np.median(ys[strong], axis=0)
    judge = (elev > -8) & ~excluded(m, elev)
    bar = Progress(len(udays), 'score: aim check', 'days')
    for d in udays:
        bar.update(1)
        refs = [v for e, v in med.items() if e != d and abs(e - d) <= AIM_REF_DAYS]
        if len(refs) < 3:
            continue
        ref = np.median(refs, axis=0)
        rows = np.flatnonzero(judge & (dnum == d))
        if not len(rows):
            continue
        best_res = np.full(len(rows), np.inf)
        best_dx = np.zeros(len(rows))
        best_dy = np.zeros(len(rows))
        for dx in range(-AIM_MAX_DX, AIM_MAX_DX + 1):
            a, b = slice(max(0, dx), k + min(0, dx)), slice(max(0, -dx), k + min(0, -dx))
            diff, w = ys[rows, a] - ref[b], es[rows, a]
            # Fit on each frame's stronger half of the columns.
            top = np.argsort(-w, axis=1)[:, :max(1, w.shape[1] // 2)]
            diff = np.take_along_axis(diff, top, axis=1)
            dy = np.median(diff, axis=1)
            res = np.median(np.abs(diff - dy[:, None]), axis=1)
            better = res < best_res
            best_res[better], best_dx[better], best_dy[better] = res[better], dx, dy[better]
        out[rows] = (best_res < AIM_FIT) & ((np.abs(best_dx) >= AIM_DX) | (np.abs(best_dy) > AIM_DY))
    bar.close()
    return out


def score(m, elev, am, days, det=None, minutes=None):
    """Return (total score per row, {component: weighted score per row}).

    det, if given, is a dict of per-row arrays from the detector cache:
    'checked' (bool), 'animal', 'person', 'vehicle' (max confidence, 0 if none).
    minutes: minute of day per row; needed to compare days for parked
    vehicles and recurring motion.
    """
    g = lambda c: m[:, COL[c]]
    parts = {}

    # Best light from civil twilight to a few degrees of sun; falls off into
    # night and into flat midday light.
    parts['light'] = np.minimum(ramp(elev, NIGHT_ELEV, -5), ramp(elev, 15, 5))
    # Ceilings set high enough that the most vivid frame of a sunrise still
    # outscores its paler neighbours.
    # Only with a low sun: by day, sunlit cream/yellow clouds read as "warm"
    # and a blue sky with white clouds as "colourful" (reviews rated those
    # low); every sunset-coloured sky rated well had the sun below ~9 deg.
    low_sun = ramp(elev, 14, 8)
    parts['sunset'] = np.maximum(ramp(g('sky_warm'), 0.02, 0.30),
                                 ramp(g('sky_hi_warm'), 0.02, 0.30)) * low_sun
    parts['colorful'] = ramp(g('sky_colorful'), 25, 70) * low_sun
    # Red, orange-red and pink sky (hue 0-30 and 300-360 deg, by saturation):
    # every review's 4-5s have ~1.5% of the sky in it, their 2-3s ~0.2%, and
    # the gold examples (labels.txt top) up to 5%+; the ramp starts late so a
    # glow just starting (2025-07-01 20:29, graded mid) doesn't outrank them. The
    # warm fraction above also counts pale yellow, which summer evening
    # clouds are full of (rated 3).
    red = g('sky_hue0') + g('sky_hue10') + g('sky_hue11')
    parts['redsky'] = ramp(red, RED_SKY[0], RED_SKY[1]) * low_sun
    # A warm-lit peak shows up on nearly every clear sunrise/sunset
    # (peak_warm 0.3-0.8), so it's a modest bonus rather than a highlight.
    parts['alpenglow'] = ramp(g('peak_warm'), 0.05, 0.40)
    # Sunlit hills in the middle distance; the foreground alone is fooled by
    # brown dirt, so there it must also be bright.
    # Only with a low sun: at midday dry summer grass is "warm" too.
    parts['golden'] = np.maximum(ramp(g('mid_warm'), 0.05, 0.35),
                                 ramp(g('fg_warm') * g('fg_l'), 0.12, 0.35)) * ramp(elev, 25, 15)
    # Direct sun on the meadow makes crisp shadows and texture; under cloud
    # shade or in twilight the foreground goes soft.
    sunlit = ramp(g('fg_grad'), 3.0, 5.5) * ramp(elev, 2, 8)
    parts['sunlit'] = sunlit
    # Ordinary fair-weather cumulus is ~2-2.5; towering, contrasty clouds 3+.
    parts['drama'] = ramp(g('sky_grad'), 2.0, 3.5) * sunlit
    # Storm light: the same with the sun low, the land lit gold under a
    # dark, textured sky (gold 2022-11-05 16:48; July 2024's one 4). Midday
    # drama was mostly rated 2, so this stays small.
    parts['stormlight'] = parts['drama'] * ramp(elev, 2, 6) * ramp(elev, 22, 16)
    # How much of the mountain shows: texture on the snowcap face (hidden
    # ~0.005), or the peak's contrast against the sky, which survives the flat
    # hazy light of mid-morning when the face texture doesn't (hidden ~0.02,
    # hazy but visible 0.25+).
    visible = np.maximum(ramp(g('cap_std'), 0.006, 0.03), ramp(g('peak_contrast'), 0.05, 0.20))
    parts['hidden'] = 1 - visible
    # Snow lies in streaks on dark rock, so a snowy face is strongly textured
    # (0.065-0.14) while bare summer rock stays under ~0.05 at any sun angle.
    # Brightness alone can't tell: bare rock in sun is as bright as dim snow.
    parts['snowcap'] = ramp(day_level(g('cap_std'), days, elev), 0.045, 0.09) * visible
    # A snowy peak at dawn/dusk is the classic shot even when the sky's
    # colour is too pale for 'sunset' to see, but it needs some: a snowy
    # dawn under a plain grey or blue sky was rated "not very interesting".
    warm_hint = ramp(np.maximum(g('sky_warm'), g('sky_hi_warm')), 0.0, 0.08)
    parts['snowlight'] = parts['snowcap'] * np.maximum(parts['light'], ramp(elev, 12, 6)) * warm_hint
    # Warm light and pastels side by side: orange or pink clouds with blue
    # between them. The best-of review's 5s nearly all had it ("love the warm
    # and cool contrasting clouds"); a clear sky's smooth gradient doesn't count.
    parts['warmcool'] = ramp(g('sky_wc'), *WARM_COOL) * low_sun
    # Soft pinks and peaches over much of the sky ("love the pastels in the
    # sky"): what set the best-of 5s apart from other colourful skies.
    parts['pastel'] = ramp(g('sky_pastel'), *PASTEL) * low_sun
    # Bright dry dirt and grass in summer reach ~0.06; snow cover is 0.1+.
    parts['snow'] = ramp(day_level(g('fg_white'), days, elev), 0.08, 0.30)
    # Clouds: large-scale light/dark variation plus fine structure. Overcast
    # with texture counts; a flat grey lid and a cloudless sky don't.
    # Measured as texture: a clear twilight sky has a large smooth gradient
    # (high std) but no texture (sky_grad ~1.05); clouds give 1.2-3.6.
    parts['clouds'] = ramp(g('sky_grad'), 1.1, 3.0)
    # Reviews: a clear golden hour is ordinary; clouds to catch the light
    # are what make it.
    # Lit from below by a sun a few degrees up; after sunset they go grey
    # unless they glow, which 'sunset' already rewards.
    parts['litclouds'] = parts['clouds'] * np.minimum(ramp(elev, -2, 3), ramp(elev, 15, 6))
    # Warm light on a snowy peak: February's 4-5s (alpenglow on bare summer
    # rock was rated 2). But in spring every clear dawn lights the snowy peak,
    # and those were rated 2-3: full credit only with something in the sky
    # too (warm/cool clouds, lit clouds or sunset colour).
    # A lush green meadow under a colourful sky ("pastel colors contrasted
    # with the lush green meadow"). Green alone isn't enough: spring's plain
    # dusks are just as green and were rated 2-3. Warm light turns grass
    # yellow, so a day's daylight greenness counts too.
    green = np.maximum(g('fg_gchrom'), day_level(g('fg_gchrom'), days, elev))
    sky_colour = np.maximum.reduce([ramp(g('sky_wc'), 0.04, 0.10), parts['sunset'], parts['redsky']])
    parts['verdant'] = ramp(green, *VERDANT) * sky_colour * low_sun
    sky_interest = np.maximum.reduce([ramp(g('sky_wc'), WARM_COOL[0], 0.07),
                                      ramp(parts['litclouds'], 0.0, 0.4),
                                      ramp(parts['sunset'], 0.05, 0.3)])
    parts['alpensnow'] = (parts['alpenglow'] * parts['snowcap']
                          * (ALPENSNOW_PLAIN + (1 - ALPENSNOW_PLAIN) * sky_interest))
    # Twilight silhouettes always have high contrast, so it only counts by day.
    parts['contrast'] = ramp(g('std_l'), 0.12, 0.25) * ramp(elev, 0, 5)
    if det is not None:
        parts['animal'] = ramp(det['animal'], *ANIMAL_CONF)
        unchecked = ~det['checked']
    else:
        parts['animal'] = np.zeros(len(m), dtype=np.float32)
        unchecked = np.ones(len(m), dtype=bool)
    parts['motion'] = motion(m, elev, days, minutes) * unchecked
    park = parked(m, elev, days, minutes)
    parts['herd'] = herd(m, elev, days, minutes, park) * unchecked
    # Animals wander onto the gravel too: while a herd is about, moving
    # change there is them, not a car (parked vehicles still count).
    drive = np.maximum(park,
                       driveway_motion(m, elev) * (1 - parts['herd']))
    if det is not None:
        # A detector-confirmed person or vehicle anywhere counts too.
        drive = np.maximum(drive, ramp(np.maximum(det['person'], det['vehicle']), *ANIMAL_CONF))
    parts['driveway'] = drive
    # Red ghost: no landscape colour here is that red (0 on clean frames,
    # ~0.01 with flare). Edge glow: the dark tree at the left edge lit up to
    # twice the foreground's brightness (clean frames stay under ~1.1; the
    # low summer evening sun lighting that tree directly reaches ~1.28).
    # Midday ghost: a soft reddish disc over the meadow (clean frames <= 0.31,
    # flared 0.42+); only with a high sun, since low sun reddens everything.
    blob = ramp(g('flare_blob'), 0.33, 0.42) * ramp(elev, 10, 16)
    parts['flare'] = np.maximum(np.maximum(ramp(g('flare_red'), 0.002, 0.006),
                                           ramp(g('flare_edge'), 1.3, 1.6)) * ramp(elev, -2, 0), blob)
    parts['dark'] = ramp(g('mean_l'), 0.15, 0.06)
    # Fog flattens the valley's detail. Both cameras stay well above 1.5 on
    # clear frames (the 2024 camera is softer: ~2.3+, vs ~3+ in 2022).
    parts['fog'] = ramp(g('mid_grad'), 1.5, 0.6)

    total = np.zeros(len(m), dtype=np.float32)
    for k in parts:
        parts[k] = parts[k] * WEIGHTS[k]
        total += parts[k]


    # A camera knocked off aim puts every region in the wrong place.
    total[excluded(m, elev) | off_aim(m, elev, days)] = -1.0
    return total, parts

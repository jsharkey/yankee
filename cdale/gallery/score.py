"""The "is this a good photo" algorithm, run over cached metrics.

This is the file to iterate on. It only sees the metric matrix (see
metrics.COLUMNS) and the sun elevation, so a re-score of years of images takes
seconds. Each component is roughly 0..1 before weighting; `rank`/`check`
print the weighted components so you can see why a frame scored as it did.
"""
import numpy as np

from metrics import COL

# Frames below this are never picked.
MIN_SCORE = 1.0

WEIGHTS = {
    'light': 1.0,      # sun near the horizon: blue hour / golden hour
    'sunset': 2.0,     # warm (red/orange/pink/gold) sky
    'colorful': 1.0,   # overall sky colourfulness
    'alpenglow': 1.5,  # warm light on the summit
    'golden': 0.7,     # warm low sun on the meadow
    'snowcap': 0.5,    # snow on the peak, visible (not fogged in)
    'snow': 0.5,       # snow on the ground
    'clouds': 0.5,     # texture in the sky rather than flat blue/grey
    'animal': 1.5,     # something compact that isn't in the neighbouring frames
    'dark': -1.5,      # underexposed
    'hidden': -1.0,    # peak lost in fog / cloud
}

# "Night": sun far below the horizon, or the camera in IR (monochrome) mode.
# IR only kicks in when it's dark, so a grey overcast midday isn't mistaken
# for it.
NIGHT_ELEV = -10.0
IR_GRAY_FRAC = 0.85
IR_MAX_ELEV = 8.0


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


def score(m, elev, am, days):
    """Return (total score per row, {component: weighted score per row})."""
    g = lambda c: m[:, COL[c]]
    parts = {}

    # Best light from civil twilight to a few degrees of sun; falls off into
    # night and into flat midday light.
    parts['light'] = np.minimum(ramp(elev, NIGHT_ELEV, -5), ramp(elev, 15, 5))
    parts['sunset'] = np.maximum(ramp(g('sky_warm'), 0.02, 0.20),
                                 ramp(g('sky_hi_warm'), 0.02, 0.20))
    parts['colorful'] = ramp(g('sky_colorful'), 25, 60)
    parts['alpenglow'] = ramp(g('peak_warm'), 0.03, 0.20)
    # Sunlit hills in the middle distance; the foreground alone is fooled by
    # brown dirt, so there it must also be bright.
    parts['golden'] = np.maximum(ramp(g('mid_warm'), 0.05, 0.35),
                                 ramp(g('fg_warm') * g('fg_l'), 0.12, 0.35))
    parts['snowcap'] = ramp(day_level(g('cap_rel'), days, elev), 0.15, 0.27)
    parts['snow'] = ramp(day_level(g('fg_white'), days, elev), 0.03, 0.30)
    parts['clouds'] = ramp(g('sky_std'), 0.04, 0.14)
    # Experimental until calibrated on real sequences: a strong, compact
    # change (few hot blocks) against the neighbours, not wind everywhere.
    compact = ramp(g('chg_blocks'), 40, 10)
    parts['animal'] = ramp(g('chg_max'), 0.25, 0.6) * compact
    parts['dark'] = ramp(g('mean_l'), 0.15, 0.06)
    parts['hidden'] = ramp(g('peak_contrast'), 0.12, 0.04)

    total = np.zeros(len(m), dtype=np.float32)
    for k in parts:
        parts[k] = parts[k] * WEIGHTS[k]
        total += parts[k]

    night = (elev < NIGHT_ELEV) | ((g('gray_frac') > IR_GRAY_FRAC) & (elev < IR_MAX_ELEV))
    total[night] = -1.0
    return total, parts

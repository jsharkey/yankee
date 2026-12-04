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
    'sunlit': 0.5,     # direct sun on the land (crisp shadows), daytime
    'drama': 1.5,      # textured clouds while the land is sunlit
    'snowcap': 1.0,    # snow on the peak, visible (not fogged in)
    'snow': 0.5,       # snow on the ground
    'snowfall': 1.0,   # flakes falling, only as a bonus on an already good frame
    'clouds': 1.0,     # structure in the sky rather than flat blue/grey
    'contrast': 0.7,   # tonal range: storm light works without any colour
    'animal': 2.5,     # detector (gallery.py detect) found an animal
    'motion': 0.5,     # compact change vs neighbouring frames, not yet run
                       # through the detector: a hint only
    'dark': -1.5,      # underexposed
    'fog': -2.0,       # whole valley fogged in
    'hidden': -2.5,    # mountain hidden by cloud (partly covered is fine)
}

# Snowfall only adds to frames whose other positives reach this range.
SNOWFALL_BASE = (2.5, 4.5)

# Detector confidence -> 0..1 for the 'animal' component.
ANIMAL_CONF = (0.20, 0.70)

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


def motion(m):
    """0..1: a strong, compact change against the neighbouring frames.

    Wind in the trees and exposure drift make change scattered across the
    frame; an animal (near or far) makes one cluster. Thresholds are guesses
    until calibrated on real sequences (`detect --all` on a few days, then
    compare p_motion with det_animal in `dump`). Also used by
    `gallery.py detect` to pick candidates.
    """
    g = lambda c: m[:, COL[c]]
    return ramp(g('chg_max'), 0.25, 0.6) * ramp(g('chg_spread'), 0.25, 0.08)


def score(m, elev, am, days, det=None):
    """Return (total score per row, {component: weighted score per row}).

    det, if given, is a dict of per-row arrays from the detector cache:
    'checked' (bool), 'animal', 'person', 'vehicle' (max confidence, 0 if none).
    """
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
    # Only with a low sun: at midday dry summer grass is "warm" too.
    parts['golden'] = np.maximum(ramp(g('mid_warm'), 0.05, 0.35),
                                 ramp(g('fg_warm') * g('fg_l'), 0.12, 0.35)) * ramp(elev, 25, 15)
    # Direct sun on the meadow makes crisp shadows and texture; under cloud
    # shade or in twilight the foreground goes soft.
    sunlit = ramp(g('fg_grad'), 3.0, 5.5) * ramp(elev, 2, 8)
    parts['sunlit'] = sunlit
    parts['drama'] = ramp(g('sky_grad'), 1.5, 3.0) * sunlit
    # How much of the mountain shows: texture on the snowcap face. Hidden
    # ~0.005, mostly hidden ~0.02, visible even in flat haze 0.02+.
    visible = ramp(g('cap_std'), 0.006, 0.03)
    parts['hidden'] = 1 - visible
    # Snow lies in streaks on dark rock, so a snowy face is strongly textured
    # (0.065-0.14) while bare summer rock stays under ~0.05 at any sun angle.
    # Brightness alone can't tell: bare rock in sun is as bright as dim snow.
    parts['snowcap'] = ramp(day_level(g('cap_std'), days, elev), 0.045, 0.09) * visible
    # Bright dry dirt and grass in summer reach ~0.06; snow cover is 0.1+.
    parts['snow'] = ramp(day_level(g('fg_white'), days, elev), 0.08, 0.30)
    # Clouds: large-scale light/dark variation plus fine structure. Overcast
    # with texture counts; a flat grey lid and a cloudless sky don't.
    parts['clouds'] = 0.5 * ramp(g('sky_std'), 0.04, 0.14) + 0.5 * ramp(g('sky_grad'), 1.0, 3.0)
    parts['contrast'] = ramp(g('std_l'), 0.12, 0.25)
    if det is not None:
        parts['animal'] = ramp(det['animal'], *ANIMAL_CONF)
        unchecked = ~det['checked']
    else:
        parts['animal'] = np.zeros(len(m), dtype=np.float32)
        unchecked = np.ones(len(m), dtype=bool)
    parts['motion'] = motion(m) * unchecked
    parts['dark'] = ramp(g('mean_l'), 0.15, 0.06)
    # Fog flattens the valley's detail. Both cameras stay well above 1.5 on
    # clear frames (the 2024 camera is softer: ~2.3+, vs ~3+ in 2022).
    parts['fog'] = ramp(g('mid_grad'), 1.5, 0.6)

    total = np.zeros(len(m), dtype=np.float32)
    for k in parts:
        parts[k] = parts[k] * WEIGHTS[k]
        total += parts[k]


    # Falling snow: flakes flicker over the land between frames (the sky
    # flickers with moving clouds, so it isn't used). On its own it's just a
    # grey day, so it scales with how good the frame already is.
    parts['snowfall'] = (ramp(g('flick_land'), 7, 15) * ramp(total, *SNOWFALL_BASE)
                         * WEIGHTS['snowfall'])
    total += parts['snowfall']

    night = (elev < NIGHT_ELEV) | ((g('gray_frac') > IR_GRAY_FRAC) & (elev < IR_MAX_ELEV))
    total[night] = -1.0
    return total, parts

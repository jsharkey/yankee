"""Per-image metric extraction.

Everything here is the slow part (JPEG decode). The output is a flat vector of
named floats per image, cached per day, so scoring can be re-tuned and re-run
over years of images in seconds.

Bump METRICS_VERSION whenever a metric changes meaning; the cache is rebuilt
for any day whose stored version differs.
"""
import numpy as np
from PIL import Image

METRICS_VERSION = 3

# Working resolution. Both camera resolutions seen so far (2560x1440 and
# 2688x1520) are ~16:9. JPEG draft mode decodes at 1/4 scale cheaply (~11 ms);
# that is kept for snowflake flicker and downscaled to W x H for the rest.
W, H = 320, 180
W4, H4 = 640, 360
# Rows (fractions) kept at 1/4 scale for flicker: below the timestamp overlay.
HI_ROWS = (0.07, 1.00)

# Regions as (x0, y0, x1, y1) fractions of the frame. The camera is static, so
# these are fixed. Run `gallery.py regions IMG` to draw them on a frame.
REGIONS = {
    # Open sky, right of the big tree on the left, below the timestamp overlay.
    'sky': (0.22, 0.08, 1.00, 0.39),
    # Upper sky band including the left part (clouds over the tree).
    'sky_hi': (0.00, 0.07, 1.00, 0.22),
    # The snowcap / summit of the mountain.
    'peak': (0.43, 0.37, 0.59, 0.45),
    # Inside the mountain face just below the summit: no sky, so its
    # brightness relative to the valley says "snow" regardless of tint.
    'cap': (0.49, 0.39, 0.57, 0.44),
    # Distant valley and lower slopes.
    'mid': (0.20, 0.46, 0.80, 0.58),
    # Meadow, road, cabin: where animals show up.
    'fg': (0.00, 0.62, 1.00, 1.00),
}

# Hue histogram bins (12 x 30 degrees), saturation-weighted, for the sky.
HUE_BINS = 12
# Luminance histogram bins for the whole frame.
LUM_BINS = 8


def _box(name, w=W, h=H):
    x0, y0, x1, y1 = REGIONS[name]
    return slice(int(y0 * h), int(y1 * h)), slice(int(x0 * w), int(x1 * w))


def columns():
    cols = ['src_w', 'src_h', 'mean_l', 'std_l', 'mean_s', 'colorful', 'gray_frac', 'clip_hi', 'clip_lo', 'sharp']
    for r in REGIONS:
        cols += [f'{r}_l', f'{r}_std', f'{r}_s', f'{r}_warm', f'{r}_colorful', f'{r}_white']
    cols += ['peak_contrast', 'peak_sharp', 'cap_rel']
    # Texture (mean gradient) per region: cloud structure in the sky, and
    # detail in the valley that fog wipes out. Measured at working res, where
    # the two cameras' sharpness difference mostly disappears.
    cols += [f'{r}_grad' for r in REGIONS]
    # Sky that is cloud (grey/white) rather than blue or coloured.
    cols += ['sky_cloud']
    cols += [f'sky_hue{i}' for i in range(HUE_BINS)]
    cols += [f'lum{i}' for i in range(LUM_BINS)]
    # Filled in per day by change_metrics(); 0 until then.
    # chg_x/chg_y: centre of the strongest change, as frame fractions, so a
    # detector can zoom in there.
    # chg_spread: how scattered the changed blocks are (frame fractions);
    # an animal is one cluster, wind in the trees is everywhere.
    cols += ['chg_max', 'chg_frac', 'chg_blocks', 'chg_x', 'chg_y', 'chg_spread']
    # Isolated specks present in one frame but not its neighbours, per 1000
    # px, at 1/4 scale: falling snow (or rain). Split at the skyline.
    cols += ['flick_sky', 'flick_land']
    return cols


COLUMNS = columns()
COL = {c: i for i, c in enumerate(COLUMNS)}


def load(path):
    """Decode a JPEG at ~1/4 scale.

    Returns (rgb float32 HxWx3 in 0..1 at W x H, hsv same, source size,
    uint8 grey band at W4 x H4 scale covering HI_ROWS).
    """
    im = Image.open(path)
    src = im.size
    im.draft('RGB', (W4, H4))
    im = im.convert('RGB')
    if im.size != (W4, H4):
        im = im.resize((W4, H4), Image.BILINEAR)
    hi = np.asarray(im.convert('L'))[int(HI_ROWS[0] * H4):int(HI_ROWS[1] * H4)]
    im = im.resize((W, H), Image.BILINEAR)
    rgb = np.asarray(im, dtype=np.float32) / 255.0
    hsv = np.asarray(im.convert('HSV'), dtype=np.float32) / 255.0
    return rgb, hsv, src, hi


def _colorfulness(rgb):
    """Hasler & Suesstrunk colorfulness, on 0..1 RGB (scaled x255 to match the paper)."""
    r, g, b = rgb[..., 0] * 255, rgb[..., 1] * 255, rgb[..., 2] * 255
    rg = r - g
    yb = 0.5 * (r + g) - b
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def _warm_mask(hsv):
    """Sunrise/sunset/alpenglow colors: red, orange, gold, pink, magenta."""
    h, s, v = hsv[..., 0] * 360, hsv[..., 1], hsv[..., 2]
    hue_ok = (h <= 60) | (h >= 290)
    return hue_ok & (s > 0.25) & (v > 0.20)


def _white_mask(hsv):
    """Snow-ish: bright and unsaturated (dawn snow is bluish, so allow some s)."""
    return (hsv[..., 1] < 0.40) & (hsv[..., 2] > 0.42)


def _sharpness(gray):
    """Variance of a 4-neighbour Laplacian. Low => fog, rain on lens, haze."""
    lap = (-4 * gray[1:-1, 1:-1] + gray[:-2, 1:-1] + gray[2:, 1:-1]
           + gray[1:-1, :-2] + gray[1:-1, 2:])
    return float(lap.var() * 1000)


def image_metrics(path):
    """Return (metric vector, grey frame for change detection, 1/4-scale grey band)."""
    rgb, hsv, src, hi = load(path)
    gray = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    s = hsv[..., 1]
    out = {
        # Two cameras so far (2560x1440, 2688x1520) with different sharpness
        # and colour; scoring can normalise per camera with these.
        'src_w': src[0],
        'src_h': src[1],
        'mean_l': gray.mean(),
        'std_l': gray.std(),
        'mean_s': s.mean(),
        'colorful': _colorfulness(rgb),
        # IR night mode produces a near-monochrome frame.
        'gray_frac': float((s < 0.06).mean()),
        'clip_hi': float((gray > 0.97).mean()),
        'clip_lo': float((gray < 0.03).mean()),
        'sharp': _sharpness(gray),
    }
    warm, white = _warm_mask(hsv), _white_mask(hsv)
    for r in REGIONS:
        sl = _box(r)
        out[f'{r}_l'] = gray[sl].mean()
        out[f'{r}_std'] = gray[sl].std()
        out[f'{r}_s'] = s[sl].mean()
        out[f'{r}_warm'] = warm[sl].mean()
        out[f'{r}_colorful'] = _colorfulness(rgb[sl])
        out[f'{r}_white'] = white[sl].mean()

    pk = gray[_box('peak')]
    out['peak_contrast'] = float(np.percentile(pk, 95) - np.percentile(pk, 30))
    out['peak_sharp'] = _sharpness(pk)
    out['cap_rel'] = out['cap_l'] - out['mid_l']
    gx = np.abs(np.diff(gray, axis=1))[:-1, :]
    gy = np.abs(np.diff(gray, axis=0))[:, :-1]
    grad = np.pad(gx + gy, ((0, 1), (0, 1)))
    for r in REGIONS:
        out[f'{r}_grad'] = grad[_box(r)].mean() * 100
    sk = _box('sky')
    out['sky_cloud'] = float(((s[sk] < 0.15) & (hsv[sk][..., 2] > 0.35)).mean())

    sky = _box('sky')
    hist, _ = np.histogram(hsv[sky][..., 0].ravel(), bins=HUE_BINS, range=(0, 1),
                           weights=hsv[sky][..., 1].ravel())
    hist = hist / max(1, hsv[sky][..., 0].size)
    for i, v in enumerate(hist):
        out[f'sky_hue{i}'] = v
    lh, _ = np.histogram(gray.ravel(), bins=LUM_BINS, range=(0, 1))
    lh = lh / gray.size
    for i, v in enumerate(lh):
        out[f'lum{i}'] = v

    vec = np.zeros(len(COLUMNS), dtype=np.float32)
    for k, v in out.items():
        vec[COL[k]] = v
    return vec, (gray * 255).astype(np.uint8), hi


# --- change detection (animals, people, vehicles) -------------------------

CHANGE_REGION = (0.00, 0.46, 1.00, 1.00)   # everything below the skyline
CHANGE_BLOCK = 4                          # px at working res (~32 px full res)
CHANGE_NEIGHBORS = 3                      # frames each side for the reference
# Neighbours further away in time than this are ignored (camera outages,
# sample sets made of short bursts).
MAX_GAP_MIN = 5.0


def change_metrics(grays, minutes=None):
    """Compare each frame to the median of its neighbours (same day, sorted).

    Something that is present in one frame but not the surrounding ones (a
    deer, a fox, a person) shows up as a compact patch of difference. Wind in
    the trees and exposure drift show up as diffuse difference, so we report
    both the strongest block and the overall changed fraction.

    minutes: time of each frame in minutes, to skip neighbours across gaps.

    Returns array (N, 6): chg_max, chg_frac, chg_blocks, chg_x, chg_y, chg_spread.
    """
    n = len(grays)
    if minutes is None:
        minutes = np.arange(n, dtype=np.float32)
    res = np.zeros((n, 6), dtype=np.float32)
    if n < 3:
        return res
    x0, y0, x1, y1 = CHANGE_REGION
    sl = slice(int(y0 * H), int(y1 * H)), slice(int(x0 * W), int(x1 * W))
    stack = np.stack([g[sl].astype(np.float32) for g in grays])
    # Normalise exposure so twilight brightening is not "change".
    means = stack.mean(axis=(1, 2), keepdims=True)
    stack = stack / np.maximum(means, 1.0)
    b = CHANGE_BLOCK
    hh, ww = (stack.shape[1] // b) * b, (stack.shape[2] // b) * b
    for i in range(n):
        lo, hi = max(0, i - CHANGE_NEIGHBORS), min(n, i + CHANGE_NEIGHBORS + 1)
        idx = [j for j in range(lo, hi)
               if j != i and abs(minutes[j] - minutes[i]) <= MAX_GAP_MIN]
        if len(idx) < 2:
            continue
        ref = np.median(stack[idx], axis=0)
        d = np.abs(stack[i] - ref)[:hh, :ww]
        blocks = d.reshape(hh // b, b, ww // b, b).mean(axis=(1, 3))
        med = float(np.median(blocks))
        res[i, 0] = float(blocks.max()) - med
        res[i, 1] = float((d > 0.25).mean())
        res[i, 2] = float((blocks > med + 0.25).sum())
        by, bx = np.unravel_index(int(blocks.argmax()), blocks.shape)
        res[i, 3] = x0 + (x1 - x0) * (bx + 0.5) * b / stack.shape[2]
        res[i, 4] = y0 + (y1 - y0) * (by + 0.5) * b / stack.shape[1]
        hy, hx = np.nonzero(blocks > med + 0.25)
        if len(hx) > 1:
            # RMS distance of hot blocks from the strongest one, frame fractions.
            dx = (hx - bx) * b / W
            dy = (hy - by) * b / H
            res[i, 5] = float(np.sqrt(np.mean(dx * dx + dy * dy)))
    return res


# --- flicker (falling snow) ---------------------------------------------------

FLICKER_NEIGHBORS = 2      # frames each side
FLICKER_THRESH = 14.0      # grey levels (0..255) of difference from the reference
FLICKER_MAX_NEIGHBORS = 3  # a speck has at most this many changed pixels around it (5x5)
SKYLINE = 0.40             # rows above this (frame fraction) count as sky


def _box_sum(a, r):
    """Sum over a (2r+1)^2 window, same shape, zero padded."""
    k = 2 * r + 1
    p = np.pad(a, ((r + 1, r), (r + 1, r))).cumsum(0).cumsum(1)
    return p[k:, k:] - p[:-k, k:] - p[k:, :-k] + p[:-k, :-k]


def flicker(frame, neighbors):
    """(flick_sky, flick_land) for one 1/4-scale grey band vs its neighbours.

    Falling flakes are small and in a different place every minute, so they
    show up as isolated pixels that differ from the per-pixel median of the
    neighbouring frames. Clouds, shadows and wind-blown brush change in
    connected patches and are rejected by the isolation test.
    """
    if not neighbors:
        return 0.0, 0.0
    a = frame.astype(np.float32)
    ref = np.median(np.stack(neighbors).astype(np.float32), axis=0)
    a *= ref.mean() / max(1.0, a.mean())           # exposure drift
    mask = (np.abs(a - ref) > FLICKER_THRESH).astype(np.int32)
    iso = mask.astype(bool) & (_box_sum(mask, 2) - 1 <= FLICKER_MAX_NEIGHBORS)
    split = int((SKYLINE - HI_ROWS[0]) / (HI_ROWS[1] - HI_ROWS[0]) * iso.shape[0])
    return float(iso[:split].mean() * 1000), float(iso[split:].mean() * 1000)


def _flicker_at(win, c):
    t, band = win[c]
    nb = [b for j, (u, b) in enumerate(win) if j != c and abs(u - t) <= MAX_GAP_MIN]
    return flicker(band, nb)


def flicker_series(bands):
    """flicker() for every frame of a day, given a sequence of (minute, band).

    `bands` may be a generator; only a window of 2*FLICKER_NEIGHBORS+1 bands
    is held in memory. Neighbours more than MAX_GAP_MIN away are ignored.
    Returns array (N, 2).
    """
    from collections import deque
    k = FLICKER_NEIGHBORS
    win = deque()
    out = []
    centre = 0          # index into win of the next frame to evaluate
    for b in bands:
        win.append(b)
        if len(win) > 2 * k + 1:
            win.popleft()
            centre -= 1
        while centre < len(win) and len(win) - 1 - centre >= k:
            out.append(_flicker_at(win, centre))
            centre += 1
    while centre < len(win):
        out.append(_flicker_at(win, centre))
        centre += 1
    return np.array(out, dtype=np.float32).reshape(-1, 2)

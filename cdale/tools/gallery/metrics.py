"""Per-image metric extraction.

Everything here is the slow part (JPEG decode). The output is a flat vector of
named floats per image, cached per day, so scoring can be re-tuned and re-run
over years of images in seconds.

Bump METRICS_VERSION whenever a metric changes meaning; the cache is rebuilt
for any day whose stored version differs.
"""
import ast
import hashlib
import io
from pathlib import Path

import numpy as np
from PIL import Image

METRICS_VERSION = 9


def _code_hash():
    """Fingerprint of this file's code, ignoring comments, docstrings and layout.

    Stored with each cached day. A change here without a METRICS_VERSION bump
    is reported (`gallery.py status`), not acted on: most edits don't change
    any number, and re-extracting years of frames is slow.
    """
    tree = ast.parse(Path(__file__).read_text())
    for node in ast.walk(tree):
        body = getattr(node, 'body', None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)):
            node.body = body[1:] or [ast.Pass()]
    return hashlib.sha1(ast.dump(tree).encode()).hexdigest()[:12]


CODE_HASH = _code_hash()

# Working resolution. Both camera resolutions seen so far (2560x1440 and
# 2688x1520) are ~16:9, and JPEG draft mode decodes at 1/8 scale almost free.
W, H = 320, 180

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

# The gravel driveway and road, as a polygon of (x, y) frame fractions. People
# and vehicles there aren't wanted; animals in the meadow around it are.
DRIVEWAY = [(0.13, 0.80), (0.25, 0.75), (0.65, 0.76), (1.00, 0.70), (1.00, 0.79), (0.83, 0.85),
            (0.70, 0.93), (0.64, 1.00), (0.35, 1.00), (0.15, 0.93)]
# Block grid over the driveway's bounding box; blocks whose centre is inside
# the polygon form the driveway signature (block brightness relative to the
# driveway's median), compared across days in score.py to find parked
# vehicles. A truck covers ~6 blocks.
DRV_BOX = (0.10, 0.68, 1.00, 0.98)
DRV_GRID = (18, 6)   # columns, rows

# Lens flare: the sun in or just out of frame puts a red ghost over the land,
# or a bright glow up the left edge. Around midday the ghost is a fainter,
# soft reddish disc over the meadow (FLARE_BLOB).
FLARE_LAND = (0.10, 0.45, 0.90, 0.80)
FLARE_BLOB = (0.10, 0.45, 0.90, 0.85)
FLARE_EDGE = (0.00, 0.35, 0.05, 0.90)

# Aim signature: the skyline. In each of AIM_COLS column bands, the height
# (frame fraction) of the strongest vertical brightness edge between
# AIM_Y[0] and AIM_Y[1], and that edge's strength. Scoring compares it with
# the neighbouring days' to spot a camera knocked off aim (July 2024).
# Warm/cool sky (see _warm_cool): the whole sky band, minus most of the big
# tree on the left; 8 px blocks at working resolution.
WC_BOX = (0.18, 0.07, 1.00, 0.39)
WC_BLOCK = 8
AIM_COLS = 64
AIM_Y = (0.12, 0.62)

# Hue histogram bins (12 x 30 degrees), saturation-weighted, for the sky.
HUE_BINS = 12
# Luminance histogram bins for the whole frame.
LUM_BINS = 8


def _box(name, w=W, h=H):
    x0, y0, x1, y1 = REGIONS[name]
    return slice(int(y0 * h), int(y1 * h)), slice(int(x0 * w), int(x1 * w))


def inside(poly, x, y):
    """Point-in-polygon (even-odd rule) for arrays of frame fractions."""
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    out = np.zeros(np.broadcast(x, y).shape, dtype=bool)
    for (xa, ya), (xb, yb) in zip(poly, poly[1:] + poly[:1]):
        cross = (ya > y) != (yb > y)
        with np.errstate(divide='ignore', invalid='ignore'):
            xi = xa + (y - ya) * (xb - xa) / (yb - ya)
        out ^= cross & (x < xi)
    return out


def _drv_blocks():
    x0, y0, x1, y1 = DRV_BOX
    nx, ny = DRV_GRID
    cx = x0 + (np.arange(nx) + 0.5) * (x1 - x0) / nx
    cy = y0 + (np.arange(ny) + 0.5) * (y1 - y0) / ny
    gx, gy = np.meshgrid(cx, cy)
    return np.flatnonzero(inside(DRIVEWAY, gx.ravel(), gy.ravel()))


DRV_BLOCKS = _drv_blocks()


def _frac_box(box, w=W, h=H):
    x0, y0, x1, y1 = box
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
    cols += ['flare_red', 'flare_edge', 'flare_blob']
    cols += [f'drv{i}' for i in range(len(DRV_BLOCKS))]
    # Driveway block colour: warmth (R-B)/(R+G+B) and saturation, and the
    # driveway's median brightness (drv* are relative to it). Bare brown dirt
    # is warm and saturated; cars are neutral. Tells snow melting off the
    # gravel from a parked vehicle.
    cols += [f'drw{i}' for i in range(len(DRV_BLOCKS))]
    cols += [f'drs{i}' for i in range(len(DRV_BLOCKS))]
    cols += ['drv_med']
    cols += [f'sky_y{i}' for i in range(AIM_COLS)]
    cols += [f'sky_e{i}' for i in range(AIM_COLS)]
    # Warm/cool sky and foreground colour (see _warm_cool, image_metrics).
    cols += ['sky_wc', 'sky_wfrac', 'sky_cfrac', 'sky_pastel', 'fg_green', 'fg_gchrom']
    return cols


COLUMNS = columns()
COL = {c: i for i, c in enumerate(COLUMNS)}


def load(path):
    """Decode a JPEG at ~1/8 scale. path may also be the file's bytes.

    Returns (rgb float32 HxWx3 in 0..1, hsv same, source size).
    """
    im = Image.open(io.BytesIO(path) if isinstance(path, (bytes, bytearray)) else path)
    src = im.size
    im.draft('RGB', (W, H))
    im = im.convert('RGB')
    if im.size != (W, H):
        im = im.resize((W, H), Image.BILINEAR)
    rgb = np.asarray(im, dtype=np.float32) / 255.0
    hsv = np.asarray(im.convert('HSV'), dtype=np.float32) / 255.0
    return rgb, hsv, src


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


def _red_blob(rgb, block=8):
    """How much the reddest ~16 px patch stands out from the region's median.

    Redness is red minus the larger of green and blue, relative to
    brightness, so a faint red disc over green sagebrush counts. Low warm sun
    makes the whole land red too; scoring only uses this with a high sun.
    """
    lum = np.maximum(rgb.mean(axis=2), 0.05)
    red = (rgb[..., 0] - np.maximum(rgb[..., 1], rgb[..., 2])) / lum
    h, w = red.shape[0] // block * block, red.shape[1] // block * block
    b = red[:h, :w].reshape(h // block, block, w // block, block).mean(axis=(1, 3))
    win = (b[:-1, :-1] + b[1:, :-1] + b[:-1, 1:] + b[1:, 1:]) / 4
    return float(win.max() - np.median(b))


def _warm_cool(rgb):
    """Warm and cool colour side by side in the sky: lit clouds against blue.

    Warmth per pixel is (R-B)/(R+G+B): orange, pink and peach clouds are
    positive even when pale, blue sky negative. Over 8 px blocks, sky_wc is the
    mean range of warmth within each block's 3x3 neighbourhood. Clouds lit
    warm with blue gaps between them score high (~0.10-0.15); a clear sky's
    smooth horizon-to-zenith gradient, grey overcast and plain blue stay low
    (~0.02-0.04). Also the fractions of the sky that are clearly warm and
    clearly blue.
    """
    sky = rgb[_frac_box(WC_BOX)]
    lum = sky.mean(axis=2)
    w = (sky[..., 0] - sky[..., 2]) / np.maximum(sky.sum(axis=2), 0.05)
    ok = lum > 0.12                      # too dark to have a colour
    b = WC_BLOCK
    hh, ww = w.shape[0] // b * b, w.shape[1] // b * b
    blk = lambda a: a[:hh, :ww].reshape(hh // b, b, ww // b, b).mean(axis=(1, 3))
    wb = blk(np.where(ok, w, 0))
    okb = blk(ok.astype(np.float32)) > 0.5
    def around(x, f):
        p = np.pad(x, 1, mode='edge')
        return f([p[i:i + x.shape[0], j:j + x.shape[1]] for i in range(3) for j in range(3)], axis=0)
    hi = around(np.where(okb, wb, -9), np.max)
    lo = around(np.where(okb, wb, 9), np.min)
    wc = np.where(okb, np.clip(hi, -1, 1) - np.clip(lo, -1, 1), 0).mean()
    return float(wc), float((ok & (w > 0.08)).mean()), float((ok & (w < -0.04)).mean())


def _sharpness(gray):
    """Variance of a 4-neighbour Laplacian. Low => fog, rain on lens, haze."""
    lap = (-4 * gray[1:-1, 1:-1] + gray[:-2, 1:-1] + gray[2:, 1:-1]
           + gray[1:-1, :-2] + gray[1:-1, 2:])
    return float(lap.var() * 1000)


def image_metrics(path):
    """Return (metric vector, grey frame for change detection)."""
    rgb, hsv, src = load(path)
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

    # Lens flare. The red ghost is a saturated red no landscape colour here
    # reaches (autumn leaves are orange); the edge glow lights up the dark
    # tree at the left edge, measured against the foreground.
    h, v = hsv[..., 0], hsv[..., 2]
    red = ((h < 0.03) | (h > 0.94)) & (s > 0.45) & (v > 0.35)
    out['flare_red'] = float(red[_frac_box(FLARE_LAND)].mean())
    out['flare_blob'] = _red_blob(rgb[_frac_box(FLARE_BLOB)])
    out['flare_edge'] = float(gray[_frac_box(FLARE_EDGE)].mean() / max(np.median(gray[_box('fg')]), 1e-3))

    # Driveway signature: block means relative to the driveway median.
    x0, y0, x1, y1 = DRV_BOX
    nx, ny = DRV_GRID
    d = gray[_frac_box(DRV_BOX)]
    bh, bw = d.shape[0] // ny, d.shape[1] // nx
    blocks = d[:bh * ny, :bw * nx].reshape(ny, bh, nx, bw).mean(axis=(1, 3)).ravel()[DRV_BLOCKS]
    med = max(float(np.median(blocks)), 1e-3)
    blocks = blocks / med
    for i, b in enumerate(blocks):
        out[f'drv{i}'] = b
    out['drv_med'] = med
    c = rgb[_frac_box(DRV_BOX)][:bh * ny, :bw * nx].reshape(ny, bh, nx, bw, 3).mean(axis=(1, 3))
    c = c.reshape(ny * nx, 3)[DRV_BLOCKS]
    warm = (c[:, 0] - c[:, 2]) / np.maximum(c.sum(axis=1), 1e-3)
    sat = s[_frac_box(DRV_BOX)][:bh * ny, :bw * nx].reshape(ny, bh, nx, bw).mean(axis=(1, 3)).ravel()[DRV_BLOCKS]
    for i in range(len(DRV_BLOCKS)):
        out[f'drw{i}'] = warm[i]
        out[f'drs{i}'] = sat[i]

    # Aim signature (see AIM_*): per column band, the strongest vertical
    # edge (smoothed over 3 rows) and its height.
    gh, gw = gray.shape
    band = gray[:, :gw // AIM_COLS * AIM_COLS].reshape(gh, AIM_COLS, -1).mean(axis=2)
    gy = np.abs(np.diff(band, axis=0))
    gy = (gy[:-2] + gy[1:-1] + gy[2:]) / 3
    a, b = int(AIM_Y[0] * gh), int(AIM_Y[1] * gh)
    for i in range(AIM_COLS):
        k = int(np.argmax(gy[a:b, i]))
        out[f'sky_y{i}'] = (a + 1 + k) / gh
        out[f'sky_e{i}'] = gy[a + k, i]

    out['sky_wc'], out['sky_wfrac'], out['sky_cfrac'] = _warm_cool(rgb)
    # Pastel: warm hues, pale but bright (pink/peach clouds), over the whole
    # sky band. Green: lit, saturated meadow and trees in the foreground.
    band = hsv[_frac_box((0.00, 0.07, 1.00, 0.39))]
    bh, bs, bv = band[..., 0] * 360, band[..., 1], band[..., 2]
    out['sky_pastel'] = float((((bh <= 50) | (bh >= 280)) & (bs > 0.10) & (bs < 0.45) & (bv > 0.55)).mean())
    fgh = hsv[_box('fg')]
    out['fg_green'] = float(((fgh[..., 0] * 360 >= 65) & (fgh[..., 0] * 360 <= 170)
                             & (fgh[..., 1] > 0.25) & (fgh[..., 2] > 0.12)).mean())
    # Green chromaticity G/(R+G+B), median over the foreground: how lush the
    # meadow is. Unlike a hue test it still works at dawn/dusk, when warm
    # light turns green grass yellow: daylight May ~0.40, July ~0.39, Oct
    # ~0.37, Feb ~0.34; the lush late-spring dusks rated 4-5 reach 0.38-0.40.
    fgc = rgb[_box('fg')].reshape(-1, 3)
    fs = fgc.sum(axis=1)
    lit = fs > 0.09
    out['fg_gchrom'] = float(np.median(fgc[lit, 1] / fs[lit])) if lit.any() else 1 / 3

    vec = np.zeros(len(COLUMNS), dtype=np.float32)
    for k, v in out.items():
        vec[COL[k]] = v
    return vec, (gray * 255).astype(np.uint8)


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

# Mountain camera gallery picker

These scripts find the most attractive frames from the static security camera
looking at the mountain: sunrises and sunsets, alpenglow on the peak, snow,
dramatic clouds, and animals in the meadow. Frames taken in full darkness are
dropped.

**Never commit real images.** The scripts read images from wherever they live
on disk. Everything they derive goes into `cache/` and `out/`, which
`.gitignore` excludes.

Requires Python 3.9+, numpy and Pillow.

## Layout expected

```
ROOT/2026-01-20/03-46-16.jpg     # HH-MM-SS, local time America/Denver
```

## Workflow

```bash
# 1. Slow, incremental, parallel: decode each JPEG at 1/8 scale and cache ~70
#    metrics per frame in cache/YYYY-MM-DD.npz. Re-running skips days whose
#    files haven't changed.
./gallery.py extract ROOT --since 2022-11-01 --until 2022-11-30

# 2. Fast: does each known-good frame make its day's top picks?
./gallery.py check ROOT known_good.txt -v

# 3. Fast: browse picks (top 3 per day, at least 10 min apart).
./gallery.py report ROOT --since 2022-11-01 --out out/ && open out/index.html
./gallery.py rank ROOT --day 2022-11-06          # every frame of a day, scored
```

`check` extracts nothing. Run `extract` first for the days in
`known_good.txt`, with one `--day` per day, or use `--since`/`--until` to cover
them all.

## How it works

* `metrics.py` is the slow part, done once per image. It measures brightness,
  contrast, saturation, colourfulness, warm-hue fraction (red, orange, gold,
  pink) and white (snow) fraction. Each is measured whole-frame and in fixed
  regions: `sky`, `sky_hi`, `peak`, `cap` (snowcap face), `mid` (valley) and
  `fg` (meadow). It also records a saturation-weighted sky hue histogram, a
  luminance histogram, sharpness and the source resolution. Change detection
  compares each frame with the median of its neighbours that day. A strong,
  compact difference suggests an animal; diffuse difference is wind or
  exposure drift. Run `./gallery.py regions IMG out.png` to see the regions.
* `sun.py` gives the sun's elevation at each frame's timestamp, which separates
  night, twilight and day without looking at the pixels.
* `score.py` is the part to iterate on. It turns cached metrics into weighted
  components (`light`, `sunset`, `colorful`, `alpenglow`, `golden`,
  `snowcap`, `snow`, `clouds`, `animal`, minus `dark` and `hidden`). Frames
  with the sun below -10° or in IR night mode are excluded. Re-scoring years
  of cached metrics takes seconds, so tune `WEIGHTS` and the ramps there.
  `rank` and `check` print each frame's components, so you can see why it
  scored as it did.
* If you change what a metric *means*, bump `METRICS_VERSION` in `metrics.py`.
  Every day is then re-extracted on the next `extract`.

`./gallery.py dump ROOT --day D > d.csv` writes every metric and score
component as CSV. It holds numbers only, no imagery, so it is safe to share
when tuning.

## Status / known gaps

* Tuned only on the 23 known-good examples. No full days and no "bad" frames
  have been seen yet, so expect to adjust thresholds once `check` runs on
  whole days.
* Snow is hard to judge at twilight. `snowcap` and `snow` use the day's
  midday frames when a day has them.
* Animal detection was tested only on a synthetic frame. Its thresholds
  (`chg_*`) need calibrating on real sequences.
* Both cameras seen so far, 2560x1440 and 2688x1520, frame the scene almost
  identically. They differ a lot in sharpness, so `src_w` is stored in case
  scoring needs to normalise per camera.

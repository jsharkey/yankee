# Mountain camera gallery picker

These scripts find the most attractive frames from the static security camera
looking at the mountain: sunrises and sunsets, alpenglow on the peak, snow,
dramatic or stormy clouds, and animals in the meadow. Frames taken in full
darkness, and frames with the whole valley fogged in, are dropped.

**Never commit real images.** The scripts read images from wherever they live
on disk. Everything they derive goes into `cache/` and `out/`, which
`.gitignore` excludes.

Requires Python 3.9+, numpy and Pillow. The optional `detect` stage also needs
`pip install megadetector`, which pulls in PyTorch (use a venv).

## Layout expected

```
ROOT/2026-01-20/03-46-16.jpg     # one frame a minute; HH-MM-SS local time, America/Denver
```

The camera's on-screen timestamp ignores DST, so only the file names are used
for time.

## Pipeline

| stage | command | cost | output |
|---|---|---|---|
| 1+2. colour metrics + change detection | `extract` | ~10 ms/frame (one 1/8-scale JPEG decode serves both) | `cache/DAY.npz` |
| 3. animal detector on candidates (optional) | `detect` | ~1.5 s/frame on CPU, much less on a GPU | `cache/detect/DAY.json` |
| scoring | `rank`, `check`, `report`, `dump` | seconds for years of frames | stdout / `out/index.html` |

Every stage is incremental. `extract` skips days whose files haven't changed,
and `detect` skips frames it has already run with the same model.

```bash
./gallery.py extract ROOT --since 2022-11-01 --until 2022-11-30
./gallery.py detect  ROOT --since 2022-11-01 --until 2022-11-30   # optional
./gallery.py check   ROOT known_good.txt -v       # do known-good frames make their day's picks?
./gallery.py report  ROOT --since 2022-11-01 --out out/ && open out/index.html
./gallery.py rank    ROOT --day 2022-11-06        # every frame of a day, scored and explained
```

`check` and `report` use whatever is cached. Run `extract` first for the days
in `known_good.txt` (`--since`/`--until` covering them all is easiest).

## How it works

* **`metrics.py`** (stage 1+2) measures brightness, contrast, saturation,
  colourfulness, warm-hue (red/orange/gold/pink) and white (snow) fractions,
  and texture. Each is measured over the whole frame and in fixed regions:
  `sky`, `sky_hi`, `peak`, `cap` (snowcap face), `mid` (valley) and `fg`
  (meadow). It also stores a sky hue histogram, a luminance histogram, a
  cloud fraction and the source resolution.

  Change detection compares each frame's foreground with the median of the
  three frames either side (exposure-normalised). It records how strong the
  change is, where it is, and how scattered it is: an animal is one cluster,
  wind in the trees is everywhere. Run `./gallery.py regions IMG out.png` to
  see the regions.
* **`detect.py`** (stage 3) runs [MegaDetector](https://github.com/agentmorris/MegaDetector),
  a camera-trap model that finds animals, people and vehicles. It runs on two
  kinds of candidate frame:
  - frames with a clustered foreground change. These also get a second,
    zoomed-in pass at full resolution around the change, which is what finds
    distant deer.
  - each day's top 5 aesthetic frames, to catch animals standing still, which
    change detection can't see.

  `--known known_good.txt` also runs every known-good frame. `--all` runs
  every daylight frame, which is slow but calibrates the motion hint.
  `--model` picks another MegaDetector version, e.g. `MDV1000-sorrel` for
  speed.
* **`sun.py`** gives the sun's elevation for each timestamp. This separates
  night, twilight and day without looking at pixels.
* **`score.py`** is the part to iterate on. It combines weighted components:
  `light`, `sunset`, `colorful`, `alpenglow`, `golden`, `snowcap`, `snow`,
  `clouds`, `contrast`, `animal` (detector), `motion` (an unconfirmed change,
  only a hint), and penalties `dark` and `fog`. A cloud on the peak is not
  penalised, and textured overcast scores through `clouds` and `contrast`.
  Frames with the sun below -10°, or in IR night mode, are excluded. `rank` and
  `check` print each frame's components.
* If you change what a metric *means*, bump `METRICS_VERSION` in `metrics.py`.
  Every day is then re-extracted on the next `extract`.

`./gallery.py dump ROOT --day D > d.csv` writes every metric, score component
and detector result as CSV. It holds numbers only, no imagery, so it is safe
to share when tuning.

## Status / known gaps

* Tuned on 23 known-good examples plus synthetic test days (night, IR, fog,
  pasted-in animals). No real full day has been scored yet, so expect to
  adjust thresholds once `check` runs on whole days.
* Snow is hard to judge at twilight. `snowcap` and `snow` use the day's
  midday frames when a day has them.
* The motion thresholds (`score.motion`) are uncalibrated. To calibrate, run
  `detect --all` on a few days, then compare `p_motion` against `det_animal`
  in `dump`.
* An animal that stays put for 7+ minutes vanishes from change detection. It
  is still found if its frame is among the day's top aesthetic picks.
* Both cameras seen so far, 2560x1440 and 2688x1520, frame the scene almost
  identically. The 2024 camera is softer, so the texture thresholds sit below
  its range.

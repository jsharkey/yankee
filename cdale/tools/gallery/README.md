# Mountain camera gallery picker

These scripts find the most attractive frames from the static security camera
looking at the mountain: sunrises and sunsets, alpenglow on the peak, a
snowcapped mountain, dramatic clouds over a sunlit landscape, and animals in
the meadow. Frames taken in full
darkness or IR night vision are dropped. Frames where cloud or fog hides the
mountain sink to the bottom.

**Never commit real images.** The scripts read images from wherever they live
on disk. Everything they derive goes into `cache/` and `out/`, which
`.gitignore` excludes.

Requires Python 3.9+, numpy and Pillow. The optional `detect` stage also needs
`pip install megadetector`, which pulls in PyTorch (use a venv).

## Layout expected

```
ROOT/2026-01-20/03-46-16.jpg     # one frame a minute; HH-MM-SS local time, America/Denver
```

The camera site and image folder are kept out of the repo. Put them in
`site.local.json` next to the scripts (gitignored), or in environment variables:

```
{"lat": 0.0, "lon": 0.0, "root": "/path/to/day/folders"}     # site.local.json
GALLERY_LAT=... GALLERY_LON=... GALLERY_ROOT=...               # or environment
```

`ROOT` then defaults to that folder, so every command below works without it; give a path to use another folder,
e.g. `./gallery.py rank --day 2022-11-06` or `./gallery.py rank /other/root --day 2022-11-06`.

The camera's on-screen timestamp ignores DST, so only the file names are used
for time. The sun's position is computed for the configured site
(`--lat`/`--lon` on the command line override it).

To check that file names really are Mountain time, run `clock`. It reads a
sample of days: the 1st and 15th of each month, plus the days either side of
every DST change (`--all-days` for all of them). For each day it finds when
the camera switches between colour and night-vision mode, and when the frames
cross a brightness level, at dawn and at dusk. Both happen at matching sun
elevations, so the midpoint should be solar noon. The difference is that
day's clock error in minutes: about 0 if the names are right, about +60 if
they're an hour fast (Central time), and a jump at a DST change if the clock
handles DST differently. Terrain makes a few minutes of constant bias. It
takes a few seconds per day and writes `out/clock_FIRST_LAST.zip`: a CSV of
the results, crops of the camera's burned-in clock, and frames at each
switch.

```bash
./gallery.py clock ROOT --since 2023-01-01
```

Result for 2022-10..2025-12 (91 sampled days): every day with a clean dawn
and dusk is within ±7 minutes of solar noon (median +2), straight through
all eight DST changes. File names are true Mountain time with DST, so no
correction is applied. The burned-in clock is Mountain *standard* time all
year (an hour behind the file name in summer), within about a minute. A
storm dark enough to switch the camera to night mode shows up as a large
error for that day (e.g. 2025-07-15); that's weather, not the clock.

## Pipeline

| stage | command | cost | output |
|---|---|---|---|
| 1+2. colour metrics + change detection | `extract` | ~20 ms/frame, about 30 s per day per core (one 1/8-scale JPEG decode serves both) | `cache/DAY.npz` |
| 3. animal detector on candidates (optional) | `detect` | ~1.5 s per pass on CPU; a day's ~5-10 candidates take ~30 s plus ~30 s to load the model | `cache/detect/DAY.json` |
| scoring | `rank`, `check`, `report`, `dump` | seconds for years of frames | stdout / `out/index.html` |

`extract` is limited by the disk, not the CPU (a 1/8-scale decode is
cheap; every byte of each JPEG must still be read). So it runs as a
pipeline: `--readers` threads (default 4) each read one day's files in
order, as whole files, and pass the bytes to `-j` decoder processes (default:
all cores). Many processes each reading their own folder make a spinning
pool seek constantly (on a 48-core ZFS box: ~100 MB/s with 42 processes
blocked on I/O). Try `--readers 2` to `8` and watch the MB/s figure on the
progress bar; `-j 1` runs everything in one process, as before.

Anything slow (extract, loading the cache, the parked and aim checks while
scoring, status, stale, clock, detect, export, bundle photos) shows a progress
bar on stderr with a rate and an ETA. It appears only once a step has run for
2 s, so quick runs stay quiet. On a terminal it redraws in place; when stderr
goes to a file or pipe (`2>&1 | tee extract.log`) it prints a plain line every
30 s instead. Per-day lines still print above the bar.

Every stage is incremental. `extract` skips days whose files haven't changed,
and `detect` skips frames it has already run with the same model. Scores are
never cached: they are recomputed from the cached metrics on every run, so
changes to `score.py` never need a re-extract.

Each cached day records what it was made from: the metrics version and column
list, the name and size of every image considered (unreadable ones included,
stale frames excluded), and a fingerprint of the `metrics.py` code (ignoring
comments and docstrings). `./gallery.py status ROOT` sorts days into:

* **current**: nothing to do.
* **files**: images added, removed or changed, or `stale.txt` changed;
  `extract` redoes them.
* **outdated**: an older `METRICS_VERSION`; unusable, and `extract` redoes them.
* **code**: `metrics.py` changed without a version bump. These are still used,
  since most edits don't change any number and re-extracting years is slow.
  `extract --code-changed` redoes them; scoring commands print a note while
  any are in use.
* **missing**: not extracted yet.

```bash
./gallery.py extract ROOT --since 2022-11-01 --until 2022-11-30
./gallery.py detect  ROOT --since 2022-11-01 --until 2022-11-30   # optional
./gallery.py check   ROOT labels.txt              # do the graded examples score in order?
./gallery.py report  ROOT --since 2022-11-01 --out out/ && open out/index.html
./gallery.py rank    ROOT --day 2022-11-06        # every frame of a day, scored and explained
./gallery.py export  ROOT --since 2022-11-01 --until 2022-11-30   # copy the picks into out/picks_.../
```

`export` copies the full-size picked frames into one folder (`--out`) with a
`picks.csv` listing them best first. Names are `DAY_HH-MM-SS.jpg`, so a file
browser shows them in time order; `--by-score` prefixes the rank instead, and
`--link` makes symlinks rather than copies. It takes the same picking options
as `rank` (`--per-day`, `--min-score`, `--prominence`, ...).

`check` and `report` use whatever is cached. Run `extract` first for the days
in `labels.txt` (`--since`/`--until` covering them all is easiest).

## Rating the picks

Open `review.html` in a browser (double-click it; nothing to install), press
the button and choose an `export` folder. Each photo fills the screen; type a
rating and an optional note, then press Enter to go to the next:

```
1 lens flare in middle
4 dramatic sunset colors
```

Use 4 = wow, I like this; 3 = has some interesting parts; 2 = not very
interesting (5 and 1 are there for the rare exceptional or broken frame,
e.g. a camera glitch). Rated photos drop out of the rotation: Enter and Up/Down only visit
photos still unrated (wrapping around), so you can skim, rate what stands
out, and keep going round until nothing is left. Shift+Up/Down steps through
every photo, to change a rating. Ratings are kept in the browser, so choosing the same
folder again resumes where you stopped. Only the photos `picks.csv` lists are
shown, so files left from an older export into the same folder are ignored.

Ctrl+S saves at any time, with however many photos are rated so far. It
downloads `review_FOLDER_batchN.zip`: `ratings.csv` (rating, note, score and
its components) plus 1024 px copies of the rated photos. The zip has to fit
one upload (25 MB), so the info line shows the batch's size against a 24 MB
cap. A rating that would push past it is refused, and the end screen asks you
to save and send that zip, then start the next batch (N). Each zip holds only
its own batch's ratings. Changing a rating from an earlier batch moves it into
the current one. Like everything with photos in it, never commit it.

A refinement pass over the best of the whole collection:

```bash
./gallery.py export --by-score --limit 200 --out out/best_all
```

Then open `out/best_all` in `review.html`; files are named by rank, so it goes
best first.

## Stale images

For some periods the camera kept delivering one old image, byte for byte.
`stale` finds them without decoding anything. It hashes about 10 files spread
over each day: all equal is a stale day. A day that is partly stale gets a
binary search for the minute where the stale image starts or stops, and a
day next to a stale period is checked for a short leftover run. That's
roughly 10 to 30 file reads per day.

```bash
./gallery.py stale ROOT                 # writes stale.txt
```

`stale.txt` lists the periods as `START END` local times. `extract`, the
scoring commands and `clock` all skip those frames (`--stale FILE` to use
another list), so a stale day neither costs extraction time nor produces
picks. Re-running `stale` over part of the range keeps ranges found earlier
outside it. If `stale.txt` changes, affected days re-extract on the next
`extract`.

The first full run (2022-10..2025-12) found 11 periods, about 140 days in
all. The long ones are 2023-05-28..06-03, 2023-06-20..08-31,
2023-11-05..11-16, 2023-11-20..12-22 and 2024-01-10..01-14; the rest last a
day or two. They are also the days `clock` couldn't read.

## Bundles for review

```bash
./gallery.py bundle ROOT --since 2025-10-15 --until 2025-11-14     # -> out/bundle_<first>_<last>.zip
```

`bundle` packs everything needed to analyse a span offline into one
size-capped zip (`--max-mb`, default 25):

* `metrics.npz`: every metric for every frame with the sun above -12°, at
  half precision, so scoring can be re-run and re-tuned offline.
* `scores.csv`: score, components, day rank and pick flag per frame.
* `days.csv`: per-day summary and picks.
* `detect.json`: detector results, if `detect` has been run.
* `photos/` (with `photos.csv` saying why each was chosen): 1024 px copies of
  the best picks, each day's best, frames a few minutes either side of the
  best moments, motion hints with full-resolution crops, frames at the edges
  of the night/IR/hidden/fog rules, and random daylight frames across the
  whole score range. Photos are added in that priority order until the
  budget is spent.

`--window 2025-01-07T15:20/16:20` (repeatable) adds every frame in that time
window at 640 px, ahead of the other photos: a minute-by-minute sequence, for
working on motion and animal detection.

The zip contains photos, so like everything in `out/` it must never be
committed.

## Labels

`labels.txt` grades example frames `good` > `mid` > `low` > `bad`, or `never`
(night or IR, which must be excluded). `check` scores them all and lists every
pair that comes out in the wrong order. It also reports whether each good
frame's moment was picked (a pick within `--gap` minutes) and whether every
`never` frame was excluded. Add frames whenever the picker gets something
wrong; it is the regression test for tuning `score.py`.

Grades judge the scene as if no vehicles or people were there, so `check`
leaves the `driveway` penalty out when comparing (`--ignore`, default
`driveway`; `--ignore ''` keeps it). How hard vehicles are penalised is a
separate choice, made in `WEIGHTS`, not fitted to the grades.

A line `[name]` starts a section. Grades from different passes aren't on the
same scale (a "good" July alpenglow from one pass vs a "mid" vivid sunset from
a review), so `check` only compares pairs within a section, and prints a
count per section. Ratings from `review.html` go in their own section
(4-5 good, 3 mid, 2 low). A frame listed twice keeps its first grade and
section.

`[gold]` is the reference set: the 23 frames first sent as "really
impressive". Every one must be picked on its day, and `check` flags any that
isn't. Good frames elsewhere (later reviews, the best-of pass) are desirable:
`check` counts how many are picked but doesn't flag a miss.

## How it works

* **`metrics.py`** (stage 1+2) measures brightness, contrast, saturation,
  colourfulness, warm-hue (red/orange/gold/pink) and white (snow) fractions,
  and texture. Each is measured over the whole frame and in fixed regions:
  `sky`, `sky_hi`, `peak`, `cap` (snowcap face), `mid` (valley) and `fg`
  (meadow). It also stores a sky hue histogram, a luminance histogram, a
  cloud fraction and the source resolution.

  Change detection compares each frame's foreground with the median of the
  three frames either side (exposure-normalised, ignoring frames more than 5
  minutes away). It records how strong the change is, where it is, and how
  scattered it is: an animal is one cluster, wind in the trees is everywhere.
  It also measures lens flare and keeps a coarse brightness and colour
  signature of the gravel driveway, and the skyline's height across the
  frame (to spot a camera knocked off aim). See `score.py` for how they are
  used.
  Run `./gallery.py regions IMG out.png` to see the regions, the driveway
  outline and the flare areas.
* **`detect.py`** (stage 3) runs [MegaDetector](https://github.com/agentmorris/MegaDetector),
  a camera-trap model that finds animals, people and vehicles. It runs on two
  kinds of candidate frame:
  - frames with a clustered foreground change. These also get a second,
    zoomed-in pass at full resolution around the change, which is what finds
    distant deer.
  - each day's top 5 aesthetic frames, to catch animals standing still, which
    change detection can't see.

  A box that recurs in the same place in frames an hour or more apart is
  marked `static` and ignored. This is scenery the model mistakes for an
  animal, such as the stump at the left edge.

  `--known labels.txt` also runs every labelled frame. `--all` runs
  every daylight frame, which is slow but calibrates the motion hint.
  `--model` picks another MegaDetector version, e.g. `MDV1000-sorrel` for
  speed.
* **`sun.py`** gives the sun's elevation for each timestamp. This separates
  night, twilight and day without looking at pixels.
* **`score.py`** is the part to iterate on. It combines weighted components:
  `light` (sun near the horizon), `sunset` and `colorful` (sky colour, only
  with the sun below ~10°), `redsky` (true red, orange-red or pink in the
  sky, not pale yellow), `warmcool` (warm-lit or pastel clouds against
  blue, side by side), `pastel` (much of the sky soft pink/peach),
  `verdant` (lush green meadow under a colourful sky), `alpenglow`, `alpensnow` (warm light on a snowy
  peak; full credit only with something in the sky too), `golden` (low warm sun on the land), `sunlit` (crisp daytime
  shadows), `drama` (textured clouds over sunlit land), `stormlight` (the
  same with a low sun), `snowcap`, `snowlight` (snowy peak at dawn/dusk), `snow`, `clouds`,
  `litclouds` (clouds while the sun is low enough to light them),
  `contrast`, `animal` (detector), `herd` (grazing animals, see below)
  and `motion` (an unconfirmed compact change, only a hint). Penalties are `dark`, `fog` (valley detail gone),
  `hidden` (no texture where the mountain should be), `flare` and
  `driveway`. A cloud partly over the peak costs little.

  `driveway` penalises people and vehicles without running the detector:
  - A change centred on the gravel (`metrics.DRIVEWAY`), or in the parking
    corners right under the camera (`score.NEAR_CORNERS`), is someone coming or
    going. It is penalised rather than counted as motion. Changes in the
    meadow around it still count, since that's where deer turn up.
  - A parked vehicle doesn't move, so each frame's driveway signature is
    compared with the median of the other days within two weeks, at the same
    time of day ±15 minutes. Tree shadows fall the same way on those days and
    cancel out; a vehicle shows as several blocks that differ. With fewer
    than 4 such days cached there is no verdict, so extract at least a few
    weeks around the days you care about. A vehicle that is there nearly
    every day becomes part of the reference and isn't penalised. Snow
    melting off the gravel, or falling on it, changes blocks as much as a car
    does, so a changed block doesn't count when it is now bare brown dirt
    (warm and saturated) and was brighter before, or white where the other
    days had dirt. Cars are neutral grey, black or white.
  - If `detect` has run, a detected person or vehicle anywhere counts too.

  Motion that recurs at the same spot and time of day on two or more other
  days is light moving over the scenery (sunrise on a tree), not an animal,
  and is ignored.

  `herd` finds grazing elk or deer from change alone. A herd changes dozens
  of foreground blocks spread over the meadow, in every frame, for an hour
  or more, and it wanders onto the gravel too. So `motion`, which wants one
  compact change, misses it. A frame qualifies when its change is large and
  below the valley band. `herd` needs many qualifying frames within ±10
  minutes, and at least a few centred off the driveway within ±30 minutes.
  People shovelling or moving cars give the first but stay on the gravel.
  People unloading a car just off the gravel can give both, so a vehicle
  parked through the same 20 minutes (the parked check's median, since elk
  on the gravel trip it in odd frames) vetoes a herd.
  Cloud shadows and haze change the valley band, which is left out. While
  `herd` fires, moving change on the driveway isn't penalised, since that is
  the herd. A parked vehicle still is. It works until the IR switch at dusk
  (sun ~-7°), because the elk graze late. It needs every frame of the day
  cached, so it can't fire on a sparse sample.

  `flare` catches the red ghost the sun throws over the land when it is in
  the frame, and the glow up the left edge when it is just outside.

  A camera knocked off aim puts every region in the wrong place, so those
  frames are excluded. Each frame's skyline height across the frame is
  fitted to the median of the other days within two weeks. A clean fit that
  is shifted (2+ of 64 column bands sideways, or 3%+ of the height) means
  the camera moved. July 22-25 2024 was off by 3-18%. Frames where a storm
  hides everything but the near hill can be flagged too; they score low
  anyway.

  Snow on the peak is judged by texture, since snow lies in streaks on dark
  rock. It is taken from the day's midday frames when there are any.
  Frames with the sun below -10°, or in IR night mode, are excluded. `rank` and
  `check` print each frame's components.
* If you change what a metric *means*, bump `METRICS_VERSION` in `metrics.py`.
  Every day is then re-extracted on the next `extract`.

* **Picking: one frame per moment.** Good light usually lasts several
  minutes, so neighbouring frames score alike. `rank`, `report` and `bundle`
  pick by *moment*, not by frame. Each day's score series is first smoothed
  with a 15-minute closing (max then min filter), so brief dips from a cloud
  shadow passing over the meadow don't split one moment in two. Each peak of
  the smoothed series is a candidate moment. Its *prominence* is how far the
  score must drop before reaching a higher peak. Peaks less prominent than
  `--prominence` (default 1.0) merge into their higher neighbour. Each moment
  contributes only its single best raw frame. Moments are then ranked by
  score, limited by `--per-day` (0 = no limit) and `--min-score` (default
  3.0), and kept at least `--gap` minutes apart.
  Gaps of more than 5 minutes in the frames break a day into separate series.
  The same view on different days is fine; each day is picked independently.

`./gallery.py dump ROOT --day D > d.csv` writes every metric, score component
and detector result as CSV. It holds numbers only, no imagery, so it is safe
to share when tuning.

## Status / known gaps

* Weights come from a review of 92 picks from 2025-10-15..11-14. Sky
  colour at dawn/dusk is what made a 4 or 5; midday cloud texture, contrast
  and sunlit shadows, which earlier weights favoured, were mostly 2s, and a
  clear golden hour without clouds is a 2. `check` puts 263/265 of the
  original examples and ~91% of the review pairs in order. The misses:
  2025-07-01 12:43 (towering midday clouds, graded good) scores like the
  fall midday skies rated 2, since texture can't tell them apart; and
  2022-10-16 18:35, a faint pastel dusk.
* Winter review (2024-12-15..2025-01-14): a snowy peak at dawn under a plain
  sky was rated 2, so `snowlight` now needs some warm colour in the sky. The
  parked-vehicle check found real cars in 5 of 7 penalised frames; the other
  2 were patchy melting snow on the gravel, compared with snowier days. An
  elk herd in the meadow and on the driveway (rated 5) scored no motion at
  all, which led to `herd`. In that month's per-minute data, `herd` fires on
  the two elk afternoons (2025-01-07 14:10-17:35 and 2025-01-10 14:15-15:20,
  both checked by eye). On every other day it stays at or below 0.25. The
  winter grade order went from 230 to 249 of 320 pairs. The busiest other
  days (Christmas, 12-30, 01-03) had up to 12 qualifying frames within ±10
  minutes, but at most 2 off the gravel.
* February and July reviews plus the gold examples (labels.txt top): every
  4-5 and every gold sunrise/sunset has true red, orange-red or pink in the
  sky, 1-5% of it; the 2-3s have ~0.2%. The `warm` measure also counts pale
  yellow, which summer evening clouds are full of, so those were scored too
  high (rated 3). `redsky` fixed that. In February the 4-5s were warm light
  on a snowy peak (`alpensnow`); alpenglow on bare summer rock under a clear
  sky stays a 2. Pairs in order across all four reviews went from 86% to 88%.
  Gold frames picked (top section, within 10 minutes): 44/50 -> 47/50. The
  misses: the 2025-01-07 17:22 elk (caught by `herd` once the day is fully
  extracted), 2024-12-28 08:04 (fresh snow on the trees: nothing measures
  that) and 2025-07-01 12:43 (towering midday clouds, which look like the
  midday skies rated 2).
* July 2024: the camera was knocked off aim on 07-22 and 07-23, back by 07-26
  (see the aim check). A car's roof box and people right under the camera
  counted as animal motion; the bottom corners now count as driveway. The
  evening sun lighting the left-edge tree read as edge flare (~1.28, now
  under the 1.3 threshold). The midday red ghost on winter mornings is real
  (most sunny days, 09:00-13:00).
* February 2025: the herd score's one hit (02-18 10:20-10:35) was people
  unloading cars, now vetoed by the parked check; the morning sun on the
  left-edge tree was correctly dropped as recurring. The parked check
  misfires on snow: a driveway whose snow has melted into patches, or fresh
  snow with tyre tracks, differs from the reference days as much as 3-4 cars
  do (10-14 changed blocks), so 2 of 5 penalised February frames had no car.
  Brightness alone can't separate them; per-block colour could (bare dirt is
  brown, cars are grey/black/white).
* Spring 2024 review and the first best-of batch (top 200 of the whole
  collection): nearly every 5 had warm and cool colour side by side in the
  sky. That means orange or pink clouds with blue gaps, or pale pink streaks
  over pale cyan ("love the warm and cool contrasting clouds"). A clear sky's
  smooth orange-to-blue gradient doesn't count. `sky_wc` (metrics v8+)
  measures it as the local range of warmth (R-B)/(R+G+B) over 8 px blocks of
  sky, and feeds `warmcool` (weight 3, as high as `redsky`). Higher weights
  just trade February's order for spring's. In spring every clear dawn lights
  the snowy peak, and those were rated 2-3, so `alpensnow` keeps only a
  quarter of its value unless the sky has warm/cool clouds, lit clouds or
  sunset colour. Pairs in order, measured on metrics computed from the
  review photos themselves: spring 65% -> 74%, July 70% -> 81%, February
  86% -> 80%, fall and winter about the same; all reviews 81% -> 83%. The
  gold examples are unchanged (256/265 pairs, 47/50 picked). A bonus for
  snow or green meadow under a colourful sky made no difference, so there
  isn't one; `fg_green` and the sky's warm/blue/pastel fractions are stored
  for later. A spring 5 with a dark storm deck over a bright band of sky
  still scores low: sky brightness range didn't track ratings overall.
* Second pass on the best-of batch, against a pool of 628 photos: every
  rated photo, every full-frame bundle photo as unrated competition, and the
  23 gold originals. Raising `warmcool` didn't lift the 5s, because the
  colourful skies they compete with have just as much of it (median sky_wc
  0.097 for both). What sets them apart is pastel. A median 24% of their
  sky is soft pink/peach, against 18% for other high scorers, hence
  `pastel` (weight 2). A green meadow can't be judged by hue at dawn/dusk,
  since warm light turns the grass yellow. Green chromaticity G/(R+G+B)
  still works: daylight May ~0.40, July ~0.39, Oct ~0.37, Feb ~0.34, and
  the lush dusks rated 4-5 are 0.38-0.40. `fg_gchrom` (metrics v9), or the
  day's daylight level if higher, feeds `verdant` (weight 2), only under a
  colourful sky: spring's plain dusks are just as green and were rated 2-3.
  Median rank of the best-of 5s in the pool 31 -> 21; the frames noted for a
  green meadow 18/19/34/127 -> 5/6/15/76; review pairs in order about the
  same or slightly better; gold still all picked (23/23).
* Rainbows (one best-of 5): at the 1/8-scale decode a rainbow is a faint
  orange streak, its green and blue blurred away, so it can't be told from
  a lit cloud edge. Detecting one would need a sharper decode of the sky,
  e.g. only for frames that already score well with the sun low behind the
  camera. Not done yet.
* Scale: rated 2 average ~1.8, 3 ~3.7, 4-5 ~5.4. With `--min-score 3`, all
  4-5s and most 3s of the review are kept, and 4 of 66 2s.
* The parked-vehicle check was tuned on only ~100 sample photos; on those it
  caught about half the vehicles, with rare small false hits on frames with
  strong tree shadows. `bundle` includes a few `driveway` and `flare` photos
  so both can be checked on more data.
* A deer standing on the gravel is penalised like a person.
* The motion thresholds (`score.motion`) are uncalibrated. To calibrate, run
  `detect --all` on a few days, then compare `p_motion` against `det_animal`
  in `dump`.
* An animal that stays put for 7+ minutes vanishes from change detection. It
  is still found if its frame is among the day's top aesthetic picks.
* Both cameras seen so far, 2560x1440 and 2688x1520, frame the scene almost
  identically. The 2024 camera is softer, so the texture thresholds sit below
  its range.

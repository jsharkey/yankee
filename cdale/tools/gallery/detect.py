"""Stage 3 (optional): run an animal/person/vehicle detector on candidate frames.

The detector is ~150x slower than metric extraction, so it only sees:
  * frames whose foreground changed compactly vs their neighbours (score.motion),
    with an extra zoomed-in pass centred on the change, and
  * each day's top aesthetic picks, so an animal standing still in a nice frame
    (which change detection can't see) is still found.

Backend: MegaDetector (https://github.com/agentmorris/MegaDetector), trained on
camera-trap images. `pip install megadetector` (pulls in PyTorch); weights
download on first use. Results are cached per day in CACHE/detect/DAY.json,
keyed by model, so re-runs only process new candidates.
"""
import json
import os
import sys
from pathlib import Path

import numpy as np

DEFAULT_MODEL = 'MDV5A'
MIN_CONF = 0.10        # keep detections down to this; scoring decides what counts
CROP_FRAC = 0.40       # zoom window around a change, as a fraction of frame width
LABELS = {'1': 'animal', '2': 'person', '3': 'vehicle'}
# A box seen in the same place in frames this far apart is scenery (a stump
# the model likes), not an animal.
STATIC_IOU = 0.5
STATIC_SPAN_MIN = 60


def det_path(cache, day):
    return Path(cache) / 'detect' / f'{day}.json'


def load_day(cache, day):
    p = det_path(cache, day)
    return json.loads(p.read_text()) if p.exists() else {}


def save_day(cache, day, data):
    p = det_path(cache, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=0, sort_keys=True))
    os.replace(tmp, p)


def _minutes(day, name):
    from datetime import date
    hh, mm = int(name[0:2]), int(name[3:5])
    return date.fromisoformat(day).toordinal() * 1440 + hh * 60 + mm


def mark_static(results):
    """Flag detections that recur in the same place over a long time span.

    results: list of (minutes, [det, ...]). Sets det['static'] = True on any
    detection with a same-label, overlapping box in a frame at least
    STATIC_SPAN_MIN minutes away.
    """
    flat = [(t, d) for t, dets in results for d in dets]
    for t, d in flat:
        d['static'] = any(e is not d and e['label'] == d['label'] and abs(u - t) >= STATIC_SPAN_MIN
                          and _iou(e['bbox'], d['bbox']) >= STATIC_IOU for u, e in flat)


def arrays(cache, days, names, model):
    """Per-row detector results for scoring: checked flag, max conf per label, boxes.

    Static detections (see mark_static) are kept in 'boxes' but don't count.
    All cached results of the loaded days are used to judge what is static.
    """
    n = len(names)
    out = {'checked': np.zeros(n, bool), 'boxes': [[] for _ in range(n)]}
    for lab in LABELS.values():
        out[lab] = np.zeros(n, np.float32)
    loaded = {d: load_day(cache, d) for d in set(days)}
    everything = [(_minutes(d, name), r[model]) for d, data in loaded.items()
                  for name, r in data.items() if model in r]
    mark_static(everything)
    for i, (d, name) in enumerate(zip(days, names)):
        r = loaded[d].get(name, {}).get(model)
        if r is None:
            continue
        out['checked'][i] = True
        out['boxes'][i] = r
        for det in r:
            if not det.get('static'):
                out[det['label']][i] = max(out[det['label']][i], det['conf'])
    return out


def _iou(a, b):
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax1, bx1) - max(a[0], b[0]))
    ih = max(0.0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


class Detector:
    def __init__(self, model=DEFAULT_MODEL, cpu=False):
        try:
            from megadetector.detection.run_detector import load_detector
        except ImportError:
            sys.exit('detect needs MegaDetector: pip install megadetector')
        self.model = model
        self.md = load_detector(model, force_cpu=cpu)

    def _run(self, im):
        r = self.md.generate_detections_one_image(im, 'x', detection_threshold=MIN_CONF)
        if r.get('failure'):
            raise RuntimeError(r['failure'])
        return [{'label': LABELS.get(d['category'], d['category']), 'conf': round(float(d['conf']), 3),
                 'bbox': [round(float(x), 4) for x in d['bbox']]} for d in r['detections']]

    def detect(self, path, focus=None):
        """Detections for one image; bbox is [x, y, w, h] as frame fractions.

        focus=(cx, cy) adds a pass on a full-resolution crop around that point,
        where a distant deer is several times larger relative to the input.
        """
        from PIL import Image
        im = Image.open(path).convert('RGB')
        dets = self._run(im)
        for d in dets:
            d['src'] = 'full'
        if focus is not None:
            w, h = im.size
            cw = int(w * CROP_FRAC)
            ch = min(h, int(cw * 3 / 4))
            x0 = int(min(max(focus[0] * w - cw / 2, 0), w - cw))
            y0 = int(min(max(focus[1] * h - ch / 2, 0), h - ch))
            for d in self._run(im.crop((x0, y0, x0 + cw, y0 + ch))):
                bx, by, bw, bh = d['bbox']
                d['bbox'] = [round((x0 + bx * cw) / w, 4), round((y0 + by * ch) / h, 4),
                             round(bw * cw / w, 4), round(bh * ch / h, 4)]
                d['src'] = 'zoom'
                dup = [e for e in dets if e['label'] == d['label'] and _iou(e['bbox'], d['bbox']) > 0.3]
                if not dup:
                    dets.append(d)
                elif d['conf'] > max(e['conf'] for e in dup):
                    for e in dup:
                        dets.remove(e)
                    dets.append(d)
        return dets

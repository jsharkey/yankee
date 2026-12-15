"""hvac_probes.yaml: the per-zone room temperature, with stale / stuck / outlier sources dropped.

Run:  python3 -I cdale/ha_packages/tests/test_hvac_probes.py
"""
import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Package, World, Checker, truthy  # noqa: E402

c = Checker("hvac_probes")
pkg = Package("hvac_probes.yaml")
TXT = open(pkg.path).read()
NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
ZONES = ["up_loft", "down_kitchen", "up_beds", "down_beds", "aframe", "bsmt"]

# every zone the IR nodes name has a sensor, and nothing else
MIDEA = os.path.join(os.path.dirname(pkg.path), "..", "midea")
ir_zones = sorted(re.search(r"^\s+zone:\s*(\S+)", open(os.path.join(MIDEA, f)).read(), re.M).group(1).replace("-", "_")
                  for f in os.listdir(MIDEA) if f.startswith("midea-ir-") and f.endswith(".yaml"))
c.eq(ir_zones, sorted(ZONES), "one sensor per IR node zone")
c.true("filter_out: nan" not in open(os.path.join(MIDEA, "midea-ir.yaml")).read(),
       "the IR node lets NaN through (Follow Me stops)")

blocks = {}
for z in ZONES:
    b = pkg.block_of(f"temp_{z}")
    ent = pkg.entity(f"temp_{z}")
    blocks[z] = (b, ent)
    v = b["actions"][0]["variables"]
    srcs = v["sources"]
    c.true(isinstance(srcs, list) and len(srcs) >= 1, f"{z}: a list of 1 or more sources")
    st = [t for t in b["triggers"] if t["trigger"] == "state"]
    c.eq(st[0]["entity_id"], srcs, f"{z}: the state trigger watches exactly the sources")
    c.true(any(t["trigger"] == "time_pattern" for t in b["triggers"]), f"{z}: re-evaluated every minute")
    c.eq(ent["unit_of_measurement"], "°F", f"{z} unit")
    c.eq(ent["device_class"], "temperature", f"{z} device_class")
    c.true("age" not in str(ent["attributes"]), f"{z}: no ages in attributes")
PROBE = blocks["up_loft"][0]["actions"][0]["variables"]["probe"]
c.true(all(b["actions"][0]["variables"]["probe"] == PROBE for b, _ in blocks.values()), "one probe template")

# the log automation watches all six
auto = pkg.automation("hvac_probes_log")
c.eq(auto["triggers"][0]["entity_id"], [f"sensor.temp_{z}" for z in ZONES], "log watches every zone")

A, B, C, D = (f"sensor.p{i}" for i in "abcd")


def probe(srcs, states, units=None, reported=None):
    """states: {e: value}; reported: {e: minutes ago} (default 5)."""
    w = World({e: str(v) for e, v in states.items()},
              attrs={(e, "unit_of_measurement"): u for e, u in (units or {}).items()}, now=NOW,
              changed={e: NOW - dt.timedelta(hours=10) for e in states},
              reported={e: NOW - dt.timedelta(minutes=(reported or {}).get(e, 5)) for e in states})
    p = w.value(PROBE, variables={"sources": srcs})
    ent = blocks["up_loft"][1]
    vs = {"probe": p}
    return p, truthy(w.render(ent["availability"], variables=vs)), w.value(ent["state"], variables=vs)


tun = probe([A], {A: 68})[0]["tunables"]
for k, v in re.findall(r"set ([A-Z_]+) = (\d+(?:\.\d+)?)", PROBE):
    c.eq(tun[k], float(v) if "." in v else int(v), f"tunable {k}")
    c.true(k in TXT.split("template:")[0], f"{k} in the header")

# one source
p, av, st = probe([A], {A: 68.04})
c.eq((av, st, p["used"], p["dropped"]), (True, 68.0, [A], {}), "single source")
p, av, _ = probe([A], {A: "unavailable"})
c.eq((av, p["dropped"]), (False, {A: "missing"}), "single unavailable -> unavailable")
p, av, _ = probe([A], {})
c.eq((av, p["dropped"]), (False, {A: "missing"}), "no such entity -> unavailable")
p, av, st = probe([A], {A: 20}, units={A: "°C"})
c.eq((av, st), (True, 68.0), "°C converted")
p, av, _ = probe([A], {A: 68}, reported={A: 239})
c.true(av, "239 min quiet: still used")
p, av, _ = probe([A], {A: 68}, reported={A: 240})
c.eq((av, p["dropped"]), (False, {A: "stale"}), "240 min quiet: stale")
p, av, _ = probe([A], {A: 68}, reported={A: 120})
c.true(av, "a single source can't be judged stuck")
for v, ok in ((19.9, False), (20, True), (110, True), (110.1, False)):
    p, av, _ = probe([A], {A: v})
    c.eq(av, ok, f"plausible {v}")
c.eq(probe([A], {A: 150})[0]["dropped"], {A: "implausible"}, "implausible")

# two sources: the mean, one dropping out
p, av, st = probe([A, B], {A: 67, B: 70})
c.eq((st, p["used"]), (68.5, [A, B]), "mean of two")
p, av, st = probe([A, B], {A: 67, B: "unavailable"})
c.eq((st, p["dropped"]), (67.0, {B: "missing"}), "one missing: the other")
p, av, st = probe([A, B], {A: 67, B: 70}, reported={B: 300})
c.eq((st, p["dropped"]), (67.0, {B: "stale"}), "one stale: the other")
p, av, _ = probe([A, B], {A: 67, B: 70}, reported={A: 300, B: 300})
c.eq((av, p["dropped"]), (False, {A: "stale", B: "stale"}), "both stale: unavailable")
# stuck: quiet 60 min and > 1.5 °F from the fresh one
p, av, st = probe([A, B], {A: 72, B: 70}, reported={A: 60})
c.eq((st, p["dropped"]), (70.0, {A: "stuck"}), "stuck: quiet and off")
p, av, st = probe([A, B], {A: 71.5, B: 70}, reported={A: 60})
c.eq((st, p["dropped"]), (70.8, {}), "quiet but agrees: kept")
p, av, st = probe([A, B], {A: 72, B: 70}, reported={A: 59})
c.eq(p["dropped"], {}, "59 min: not yet stuck")
p, av, st = probe([A, B], {A: 72, B: 70}, reported={A: 90, B: 90})
c.eq((st, p["dropped"]), (71.0, {}), "both quiet: nothing to compare with, both kept")

# three or more: outliers
p, av, st = probe([A, B, C], {A: 68, B: 69, C: 80})
c.eq((st, p["dropped"]), (68.5, {C: "outlier"}), "outlier dropped")
p, av, st = probe([A, B, C], {A: 68, B: 69, C: 73})
c.eq((st, p["dropped"]), (70.0, {}), "5 °F or less: kept")
p, av, st = probe([A, B], {A: 68, B: 80})
c.eq(p["dropped"], {}, "two sources: no outlier test")
p, av, st = probe([A, B, C, D], {A: 68, B: 69, C: 80, D: "unknown"}, reported={B: 300})
c.eq((st, p["dropped"]), (74.0, {B: "stale", D: "missing"}), "outlier test only over good sources")
c.eq(set(p["sources"]), {A, B, C, D}, "every source listed")
c.eq(p["sources"][B], {"f": 69.0, "status": "stale"}, "source row")

# ------------------------------------------------------------ the log automation
v = auto["actions"][0]["variables"]
cond = auto["conditions"][0]["value_template"]


class S:
    def __init__(self, state, attrs=None):
        self.state, self.attributes = state, attrs or {}


def run(tid, frm, to):
    trig = {"id": tid, "entity_id": "sensor.temp_up_loft", "from_state": frm, "to_state": to}
    w = World(now=NOW)
    if not truthy(w.render(cond, variables={"trigger": trig})):
        return None
    vs = {"trigger": trig}
    for k, t in v.items():
        vs[k] = w.value(t, variables=vs)
    branch = next(i for i, ch in enumerate(auto["actions"][1]["choose"])
                  if truthy(w.render(ch["conditions"], variables=vs)))
    data = auto["actions"][1]["choose"][branch]["sequence"][0]["data"]
    return {k: w.value(t, variables=vs) for k, t in data.items()}


r = run("dropped", S("68", {"dropped": {}, "used": [A, B]}), S("68", {"dropped": {B: "stale"}, "used": [A]}))
c.eq((r["rule"], r["zone"]), ("probe_dropped", "up_loft"), "drop logged")
c.true("stale" in r["why"] and B in r["why"], "drop why")
r = run("dropped", S("68", {"dropped": {B: "stale"}, "used": [A]}), S("68", {"dropped": {}, "used": [A, B]}))
c.eq(r["rule"], "probe_restored", "restore logged")
c.eq(run("dropped", S("68", {"dropped": {B: "stale"}}), S("unavailable")), None, "going unavailable: not a restore")
r = run("all_lost", S("68", {"dropped": {B: "stale"}, "used": [A]}), S("unavailable"))
c.eq((r["rule"], r["action"]), ("probe_all_lost", "follow_me_off"), "all lost")
r = run("back", S("unavailable"), S("68", {"used": [A]}))
c.eq(r["rule"], "probe_back", "back")
c.eq(run("all_lost", S("unknown"), S("unavailable")), None, "startup unknown ignored")
c.true("notify.pushover" in str(auto["actions"][1]["choose"][0]["sequence"]), "all lost sends Pushover")
c.done()

"""hvac_probes.yaml: the per-zone room temperature, with stale / stuck / outlier sources dropped.

Run:  python3 -I cdale/ha/packages/tests/test_hvac_probes.py
"""
import datetime as dt
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Package, World, Checker, truthy  # noqa: E402

c = Checker("hvac_probes")
pkg = Package("hvac_probes.yaml")
TXT = open(pkg.path).read()
NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
ZONES = ["up_loft", "down_kitchen", "up_beds", "down_beds", "aframe", "bsmt"]

# every zone the IR nodes name has a sensor, and nothing else
MIDEA = os.path.join(os.path.dirname(pkg.path), "..", "..", "esphome", "midea")
ir_zones = sorted(re.search(r"^\s+zone:\s*(\S+)", open(os.path.join(MIDEA, f)).read(), re.M).group(1).replace("-", "_")
                  for f in os.listdir(MIDEA) if f.startswith("midea-ir-") and f.endswith(".yaml"))
c.eq(ir_zones, sorted(ZONES), "one sensor per IR node zone")
c.true("filter_out: nan" not in open(os.path.join(MIDEA, "midea-ir.yaml")).read(),
       "the IR node lets NaN through (Follow Me stops)")

HALT = "input_boolean.cdale_halt_temperatures_entirely"
blocks = {}
for z in ZONES:
    b = pkg.block_of(f"temp_{z}")
    ent = pkg.entity(f"temp_{z}")
    blocks[z] = (b, ent)
    v = b["actions"][0]["variables"]
    srcs = v["sources"]
    c.true(isinstance(srcs, list) and len(srcs) >= 1, f"{z}: a list of 1 or more sources")
    st = [t for t in b["triggers"] if t["trigger"] == "state"]
    c.eq(st[-1]["entity_id"], srcs, f"{z}: the state trigger watches exactly the sources")
    c.true(any(t.get("entity_id") == HALT for t in st), f"{z}: re-evaluated when the temperature halt changes")
    feed = pkg.entity(f"hvac_temp_{z}")
    c.true(pkg.block_of(f"hvac_temp_{z}") is b, f"{z}: the feed comes from the same calculation")
    c.eq((feed["unit_of_measurement"], feed["device_class"]), ("°F", "temperature"), f"{z} feed unit")
    for halted, f, want in ((False, 68.2, 68.2), (True, 68.2, None), (False, None, None)):
        w = World({HALT: "on" if halted else "off"})
        pv = {"probe": {"f": f}}
        avail = truthy(w.value(feed["availability"], variables=pv))
        val = w.value(feed["state"], variables=pv) if avail else "unavailable"
        c.eq(val, want if f is not None else "unavailable", f"{z} feed: halted={halted}, f={f}")
        c.eq(truthy(w.value(ent["availability"], variables=pv)), f is not None, f"{z} room: never halted")
        if f is not None:
            c.eq(w.value(ent["state"], variables=pv), f, f"{z} room value while halted={halted}")
    c.eq(truthy(World({HALT: "on"}).value(feed["attributes"]["halted"])), True, f"{z} feed: halted attribute")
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


SELF = "sensor.temp_up_loft"
c.true(all(b["actions"][0]["variables"]["zone_sensor"] == f"sensor.temp_{z}" for z, (b, _) in blocks.items()),
       "each zone names itself (for its previous dropped list)")


def probe(srcs, states, units=None, reported=None, was=None, now=NOW):
    """states: {e: value}; reported: {e: minutes ago} (default 5); was: the previous dropped attribute."""
    at = {(e, "unit_of_measurement"): u for e, u in (units or {}).items()}
    at[(SELF, "dropped")] = was
    w = World({e: str(v) for e, v in states.items()}, attrs=at, now=now,
              changed={e: now - dt.timedelta(hours=10) for e in states},
              reported={e: now - dt.timedelta(minutes=(reported or {}).get(e, 5)) for e in states})
    p = w.value(PROBE, variables={"sources": srcs, "zone_sensor": SELF})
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
p, av, _ = probe([A], {A: 68}, reported={A: 119})
c.true(av, "119 min quiet: still used")
p, av, _ = probe([A], {A: 68}, reported={A: 120})
c.eq((av, p["dropped"]), (False, {A: "stale"}), "120 min quiet: stale")
p, av, _ = probe([A], {A: 68}, reported={A: 90})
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
# stuck: quiet 45 min and > 1 °F from the fresh one
p, av, st = probe([A, B], {A: 71.1, B: 70}, reported={A: 45})
c.eq((st, p["dropped"]), (70.0, {A: "stuck"}), "stuck: quiet and off")
p, av, st = probe([A, B], {A: 71, B: 70}, reported={A: 45})
c.eq((st, p["dropped"]), (70.5, {}), "quiet but within 1 °F: kept")
p, av, st = probe([A, B], {A: 72, B: 70}, reported={A: 44})
c.eq(p["dropped"], {}, "44 min: not yet stuck")
p, av, st = probe([A, B], {A: 72, B: 70}, reported={A: 90, B: 90})
c.eq((st, p["dropped"]), (71.0, {}), "both quiet: nothing to compare with, both kept")
# once stuck, it stays stuck while quiet, even when the room comes back past it
p, av, st = probe([A, B], {A: 70.2, B: 70}, reported={A: 70}, was={A: "stuck"})
c.eq((st, p["dropped"]), (70.0, {A: "stuck"}), "stuck holds while quiet")
p, av, st = probe([A, B], {A: 70.2, B: 70}, reported={A: 1}, was={A: "stuck"})
c.eq((st, p["dropped"]), (70.1, {}), "reports again: back in")
p, av, st = probe([A, B], {A: 70.2, B: 70}, reported={A: 70}, was={B: "stuck"})
c.eq(p["dropped"], {}, "another source's old stuck doesn't carry over")

# a synthetic freeze, minute by minute: A reports every 15 min, then freezes at 68.3 for 4 h while
# the room falls 2 °F and comes back; B reports only on 0.36 °F changes. A must leave the mean once
# it's clearly behind (> 1 °F off after 45 min quiet), stay out through the recovery, and come back
# when it reports again.
t0 = NOW - dt.timedelta(hours=5)
room = lambda m: 68.3 - 2.0 * min(m, 120) / 120 + 2.0 * max(0, m - 120) / 120 if m >= 0 else 68.3
was, out, b_val, b_rep = {}, {}, 68.28, t0
for m in range(-30, 250):
    t = NOW - dt.timedelta(hours=5) + dt.timedelta(minutes=m)
    if abs(room(m) - b_val) >= 0.36:
        b_val, b_rep = round(room(m), 2), t
    a_rep = t0 if m >= 0 else t - dt.timedelta(minutes=m % 15)
    a_val = 68.3 if m >= 0 else room(m)
    p, _, st = probe([A, B], {A: a_val, B: b_val}, was=was, now=t,
                     reported={A: (t - a_rep).total_seconds() / 60, B: (t - b_rep).total_seconds() / 60})
    was = p["dropped"]
    out[m] = (st, dict(was))
first = min(m for m, (_, d) in out.items() if A in d)
c.true(45 <= first <= 90, f"frozen A dropped after {first} min")
c.true(all(A in d for m, (_, d) in out.items() if first <= m < 240), "A stays out through the recovery")
c.eq(out[230][1].get(A), "stale", "stale by 2 h")
c.true(all(abs(st - room(m)) <= 0.8 for m, (st, d) in out.items() if m >= 0), "mean stays near the room")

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
# a new majority takes over: A's window open, then B's too (outlier is not sticky)
p, av, st = probe([A, B, C], {A: 60, B: 70, C: 70})
c.eq((st, p["dropped"]), (70.0, {A: "outlier"}), "window open: A dropped")
p, av, st = probe([A, B, C], {A: 60, B: 60, C: 70}, was=p["dropped"])
c.eq((st, p["dropped"]), (60.0, {C: "outlier"}), "A and B agree: C dropped, A back")
# never every source: an even split has no majority, so none is dropped
p, av, st = probe([A, B, C, D], {A: 58, B: 58, C: 70, D: 70})
c.eq((st, p["dropped"]), (64.0, {}), "2 and 2 split: none dropped")
p, av, st = probe([A, B, C, D], {A: 58, B: 58, C: 68, D: 68})
c.eq((st, p["dropped"]), (63.0, {}), "2 and 2 within 2 * OUTLIER_F: none dropped")
p, av, st = probe([A, B, C], {A: 58, B: 64, C: 70})
c.eq((st, p["dropped"]), (64.0, {A: "outlier", C: "outlier"}), "evenly spread: the middle one kept")

# ------------------------------------------------------------ the log automation
v = auto["actions"][0]["variables"]
cond = auto["conditions"][0]["value_template"]


class S:
    def __init__(self, state, attrs=None, at=NOW):
        self.state, self.attributes, self.last_changed = state, attrs or {}, at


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
r = run("back", S("unavailable", at=NOW - dt.timedelta(minutes=11)), S("68", {"used": [A]}))
c.eq(r["rule"], "probe_back", "back")
c.eq(run("back", S("unavailable", at=NOW - dt.timedelta(seconds=15)), S("68", {"used": [A]})), None,
     "back from a 15 s blip: not logged")
TR = {t["id"]: t for t in auto["triggers"]}
c.eq((TR["dropped"].get("for"), TR["all_lost"].get("for")), ("00:02:00", "00:10:00"), "log debounce")
c.eq(run("all_lost", S("unknown"), S("unavailable")), None, "startup unknown ignored")
c.true("notify.pushover" in str(auto["actions"][1]["choose"][0]["sequence"]), "all lost sends Pushover")
# the 2-h repeat while a zone has no good probe
from harness import repeat_hours  # noqa: E402
rp = pkg.automation("hvac_probes_lost_repeat")
due = rp["actions"][0]["variables"]["due"]
start = dt.datetime(2026, 12, 17, 3, 0, 0, tzinfo=dt.timezone.utc)
for z in ("up_loft", "down_kitchen", "up_beds", "down_beds", "aframe", "bsmt"):
    c.eq([round(h) for h in repeat_hours(due, "sensor.temp_" + z, "unavailable", start)], [2, 4, 6, 8], f"{z} repeats")
    c.eq(repeat_hours(due, "sensor.temp_" + z, "68.2", start), [], f"{z} no repeat with a probe")
seq = rp["actions"][1]["repeat"]["sequence"]
w = World({"sensor.temp_bsmt": "unavailable"}, now=start + dt.timedelta(hours=4), changed={"sensor.temp_bsmt": start})
v = {"repeat": {"item": "sensor.temp_bsmt"}}
v.update({k: w.value(t, variables=v) for k, t in seq[0]["variables"].items()})
c.eq((v["zone"], v["hours"]), ("bsmt", 4), "repeat variables")
c.true(w.render(seq[1]["data"]["message"], variables=v).startswith("Still on after 4 h. bsmt:"), "repeat message")
c.eq(seq[2]["data"]["action"], "repeat", "repeat logged")
c.done()

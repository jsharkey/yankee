"""water_heater_control.yaml: the off-grid credit / run signal, the on-grid 4-9 PM peak block, and the
decision precedence and dwell of sensor.water_heater_desired.

Run:  python3 -I cdale/ha/packages/tests/test_water_heater_control.py
"""
import datetime as dt
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Package, World, Checker, This, truthy  # noqa: E402

c = Checker("water_heater_control")
pkg = Package("water_heater_control.yaml")
UTC = dt.timezone.utc
credit_e = pkg.entity("offgrid_water_heater_credit")
run_e = pkg.entity("offgrid_water_heater_run")
pb_e = pkg.entity("ongrid_water_heater_peak_block")
des_e = pkg.entity("water_heater_desired")
SW, EL = "switch.water_heater", "sensor.emporia_monitor_water_heater_power"
START, TICK = {"trigger": {"id": "start"}}, {"trigger": {"id": "tick"}}

# ---------------------------------------------------------------- structure
c.true(all(pkg.unique_ids()), "unique_id / id on everything")
share = pkg.doc["input_number"]["offgrid_hot_water_share"]
c.eq((share["initial"], share["step"], share["min"], share["max"]), (30, 5, 0, 100), "share helper")
c.true((share["initial"] - share["min"]) % share["step"] == 0, "the step lands on the default")
c.eq(credit_e.get("state_class"), "measurement", "credit state_class")
c.true("water_heater_probe_calibrated" not in open(pkg.path).read(), "no calibrated flag")
for key in ("offgrid_water_heater_credit", "offgrid_water_heater_run", "ongrid_water_heater_peak_block",
            "water_heater_desired"):
    trig = pkg.block_of(key)["triggers"]
    c.true(any(t.get("trigger") == "homeassistant" and t.get("id") == "start" for t in trig), f"{key} start")
for aid in ("water_heater_apply", "water_heater_peak_block_log"):
    trig = pkg.automation(aid)["triggers"]
    c.true(all(t["trigger"] in ("state", "event") for t in trig), f"{aid}: state/event triggers only (parent context)")
apply_a = pkg.automation("water_heater_apply")
c.true(any(t.get("attribute") == "sw_prev" for t in apply_a["triggers"]), "apply re-checks on switch moves")


# the repeated core blocks are identical copies
def cores(ent):
    tpls = [ent["state"]] + [v for k, v in ent["attributes"].items() if "{%" in v]
    return {t.strip().rsplit("\n", 1)[0] for t in tpls}


c.eq(len(cores(pb_e)), 1, "peak-block core copies identical")
c.eq(len(cores(des_e)), 1, "desired core copies identical")

# tunables attribute matches the constants in the templates
w0 = World({"input_number.offgrid_hot_water_share": "30"})
tun = w0.value(des_e["attributes"]["tunables"])
src = open(pkg.path).read()


def const(name):
    m = re.search(r"set (?:\w+, )*" + name + r"(?:, \w+)* = ([^%]+?) -?%", src)
    names = re.search(r"set ((?:\w+, )*" + name + r"(?:, \w+)*) =", src).group(1).split(", ")
    vals = [float(v) for v in m.group(1).split(",")]
    return vals[names.index(name)]


c.eq(tun["dwell_min"] * 60, const("DWELL_S"), "dwell")
c.eq(tun["credit_on_kwh"], const("ON_KWH"), "on")
c.eq(tun["credit_off_kwh"], const("OFF_KWH"), "off")
c.eq(tun["credit_min_kwh"], const("CMIN"), "cmin")
c.eq(tun["credit_max_kwh"], const("CMAX"), "cmax")
c.eq(tun["probe_release_f"], const("RELEASE_F"), "release")
c.eq(tun["probe_resume_f"], const("RESUME_F"), "resume")
c.eq(tun["estimate_release_gal"], const("MARGIN_GAL"), "margin")
c.eq(tun["estimate_resume_gal"], const("RESUME_GAL"), "resume gal")
c.eq((tun["peak_start_h"], tun["peak_end_h"]), (const("PEAK_START_H"), const("PEAK_END_H")), "peak hours")
c.eq(tun["share_pct"], 30.0, "share in tunables")


# ---------------------------------------------------------------- helpers
def credit(w, prev, trig=TICK):
    return w.value(credit_e["state"], this=This(str(prev)), variables=trig)


def run(w, prev, trig=TICK):
    return "on" if truthy(w.render(run_e["state"], this=This(prev), variables=trig)) else "off"


def pb(w, this, trig=TICK):
    st = "on" if truthy(w.render(pb_e["state"], this=this, variables=trig)) else "off"
    at = w.attributes(pb_e, this=this, variables=trig)
    return This(st, at, w.now)


def desired(w, this, trig=TICK):
    st = w.render(des_e["state"], this=this, variables=trig)
    at = w.attributes(des_e, this=this, variables=trig)
    return This(st, at, w.now)


def apply(w, d):
    """The automation: apply when the desired state differs from the switch."""
    if d.state in ("on", "off") and w.s.get(SW) in ("on", "off") and d.state != w.s[SW]:
        w.set(SW, d.state)
        return True
    return False


OFFGRID = {"binary_sensor.offgrid_active": "on",
           "input_boolean.house_awake": "on", "binary_sensor.offgrid_solar_window": "on",
           "input_number.offgrid_hot_water_share": "30", "sensor.offgrid_spare_power": "4000",
           "binary_sensor.offgrid_load_shed_water_heater": "off", "sensor.offgrid_load_shed_stage": "0",
           EL: "0", SW: "off", "sensor.hot_water_left": "30"}

# ---------------------------------------------------------------- credit
w = World(OFFGRID, now=dt.datetime(2026, 1, 10, 11, 0, tzinfo=UTC))
c.eq(credit(w, 0.4, START), 0, "credit 0 at start")
c.near(credit(w, 0.0), 0.3 * 4000 / 1000 * 30 / 3600, 1e-4, "credit accrues share x budget")
c.eq(w.value(credit_e["attributes"]["target_w"]), 1200, "target_w")
w.set(EL, "5350")
c.near(credit(w, 0.0), (1200 - 5350) / 1000 * 30 / 3600, 1e-4, "element debits")
w.set(EL, "5.35")
w.a[(EL, "unit_of_measurement")] = "kW"
c.near(credit(w, 0.0), (1200 - 5350) / 1000 * 30 / 3600, 1e-4, "kW element handled")
del w.a[(EL, "unit_of_measurement")]
w.set(EL, "0")
c.eq(credit(w, 0.5), 0.5, "clipped high")
w.set(EL, "5350")
c.eq(credit(w, -0.6), -0.6, "clipped low")
w.set(EL, "0")
w.set("sensor.offgrid_spare_power", "-300")
c.eq(credit(w, 0.1), 0.1, "negative budget counts as 0")
w.set("sensor.offgrid_spare_power", "unavailable")
c.eq(credit(w, 0.1), 0.1, "budget unavailable counts as 0")
w.set("sensor.offgrid_spare_power", "4000")
for k, v in (("input_boolean.house_awake", "off"), ("binary_sensor.offgrid_solar_window", "off"),
             ("binary_sensor.offgrid_active", "off"), ("binary_sensor.offgrid_active", "unavailable")):
    g = World(dict(OFFGRID, **{k: v}))
    c.eq(credit(g, 0.4), 0, f"credit 0 when {k}={v}")
    g.set("sensor.offgrid_water_heater_credit", "0.4")
    c.eq(run(g, "on"), "off", f"run off when {k}={v}")
    c.eq(g.value(credit_e["attributes"]["target_w"]), 0, f"target 0 when {k}={v}")

# ---------------------------------------------------------------- run signal hysteresis
w = World(OFFGRID)
for cr, prev, want in ((0.29, "off", "off"), (0.30, "off", "on"), (0.0, "on", "on"), (-0.09, "on", "on"),
                       (-0.10, "on", "off"), (0.2, "off", "off")):
    w.set("sensor.offgrid_water_heater_credit", str(cr))
    c.eq(run(w, prev), want, f"run {prev} at credit {cr}")
w.set("sensor.offgrid_water_heater_credit", "0.45")
c.eq(run(w, "on", START), "off", "run off at start")
g = World(dict(OFFGRID, **{"input_number.offgrid_hot_water_share": "0", "sensor.offgrid_water_heater_credit": "0.45"}))
c.eq(run(g, "on"), "off", "share 0: never runs")


# ---------------------------------------------------------------- closed loop: credit, run, desired, switch
def closed_loop(spare, hours, share_pct=30):
    w = World(dict(OFFGRID, **{"sensor.offgrid_spare_power": str(spare),
                               "input_number.offgrid_hot_water_share": str(share_pct)}),
              now=dt.datetime(2026, 1, 10, 10, 0, tzinfo=UTC))
    cr, rn = 0.0, "off"
    d = desired(w, This("unknown", {}), START)
    on_ticks = toggles = 0
    times = []
    n = int(hours * 120)
    for _ in range(n):
        w.now += dt.timedelta(seconds=30)
        w.set(EL, "5350" if w.s[SW] == "on" else "0")
        cr = credit(w, cr)
        w.set("sensor.offgrid_water_heater_credit", str(cr))
        rn = run(w, rn)
        w.set("binary_sensor.offgrid_water_heater_run", rn)
        d = desired(w, d)
        if apply(w, d):
            toggles += 1
            times.append(w.now)
            d = desired(w, d)          # the sensor sees the switch move (state trigger)
        on_ticks += w.s[SW] == "on"
    return on_ticks / n, toggles, times


duty, toggles, times = closed_loop(4000, 4)
print(f"  4000 W budget: duty {duty:.3f}, {toggles} toggles in 4 h")
want = 0.3 * 4000 / 5350
c.near(duty, want, 0.03, "element duty follows share x budget")
c.true(toggles <= 6 * 4, f"at most 6 toggles an hour ({toggles} in 4 h)")
gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
c.true(min(gaps) >= 600, f"no two toggles within the 10-min dwell ({min(gaps)} s)")
duty, toggles, times = closed_loop(9000, 3)
c.near(duty, 0.3 * 9000 / 5350, 0.04, "duty with a big budget")
gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
c.true(not gaps or min(gaps) >= 600, "dwell holds with a big budget")
duty, toggles, _ = closed_loop(500, 2)
c.true(toggles <= 2, "small budget: rarely on")

# ---------------------------------------------------------------- peak block
P, E = "sensor.water_heater_tank_top_temperature", "sensor.hot_water_left"
ONGRID = {"binary_sensor.offgrid_active": "off",
          "input_boolean.house_awake": "on", P: "140", E: "40"}
w = World(ONGRID)
for h in (8, 15, 21, 23):
    w.now = dt.datetime(2026, 1, 5, h, 0, tzinfo=UTC)
    r = pb(w, This("unknown", {}))
    c.eq((r.state, r.attributes["rule"]), ("off", "off_peak"), f"not blocked at {h}:00")
w.now = dt.datetime(2026, 1, 5, 16, 0, tzinfo=UTC)
r = pb(w, This("unknown", {}))
c.eq((r.state, r.attributes["rule"]), ("on", "peak_block"), "blocked at 16:00 with a hot tank")
c.true("probe 140" in r.attributes["why"], "why names the probe")
w.now = dt.datetime(2026, 1, 5, 20, 59, tzinfo=UTC)
c.eq(pb(w, This("unknown", {})).state, "on", "blocked at 20:59")

# probe hysteresis 125 / 135
w.now = dt.datetime(2026, 1, 5, 18, 0, tzinfo=UTC)
r = This("off", {})
for temp, want_st in ((130, "on"), (124.9, "off"), (130, "off"), (134.9, "off"), (135, "on"), (126, "on")):
    w.set(P, str(temp))
    r = pb(w, r)
    c.eq(r.state, want_st, f"probe {temp}")
    c.eq(r.attributes["released"], want_st == "off", f"released at probe {temp}")
w.set(P, "120")
r = pb(w, r)
c.eq((r.state, r.attributes["rule"]), ("off", "probe_release"), "probe release rule")
# a start forgets the latch
w.set(P, "130")
c.eq(pb(w, r, START).state, "on", "start: latch clear")
c.eq(pb(w, r).state, "off", "otherwise the latch holds at 130")

# no probe value (not wired, dropped out, implausible): the estimate, never 0 °F
for bad in ("unavailable", "unknown", "0", "-196.6"):
    w = World(dict(ONGRID, **{P: bad}), now=dt.datetime(2026, 1, 5, 19, 0, tzinfo=UTC))
    r = This("off", {})
    for gal, want_st in ((30, "on"), (14.9, "off"), (20, "off"), (25, "on")):
        w.set(E, str(gal))
        r = pb(w, r)
        c.eq(r.state, want_st, f"probe {bad}, estimate {gal}")
    c.eq(r.attributes["rule"], "peak_block", "rule")
    w.set(E, "10")
    r = pb(w, r)
    c.eq(r.attributes["rule"], "estimate_release", f"estimate release with probe {bad}")
w = World(dict(ONGRID, **{P: "unavailable", E: "unavailable"}), now=dt.datetime(2026, 1, 5, 19, 0, tzinfo=UTC))
r = pb(w, This("on", {}))
c.eq((r.state, r.attributes["rule"]), ("off", "no_data_release"), "no data: released")

# vacant or off-grid: never blocked here
for k, v, rule in (("input_boolean.house_awake", "off", "inactive"), ("binary_sensor.offgrid_active", "on", "inactive")):
    w = World(dict(ONGRID, **{k: v}), now=dt.datetime(2026, 1, 5, 18, 0, tzinfo=UTC))
    r = pb(w, This("on", {"released": True}))
    c.eq((r.state, r.attributes["rule"], r.attributes["released"]), ("off", rule, False), f"{k}={v}")
# offgrid_active missing: no stand-in, not blocked here (the desired sensor turns it off: grid_unknown)
w = World(dict(ONGRID, **{"binary_sensor.offgrid_active": "unavailable"}), now=dt.datetime(2026, 1, 5, 18, 0, tzinfo=UTC))
r = pb(w, This("on", {"released": True}))
c.eq((r.state, r.attributes["rule"], r.attributes["why"]), ("off", "inactive", "grid unknown"), "grid unknown")
w.set("binary_sensor.offgrid_active", "on")
c.eq(pb(w, This("off", {})).attributes["why"], "off-grid", "off-grid why")
w = World(dict(ONGRID, **{"input_boolean.house_awake": "off"}), now=dt.datetime(2026, 1, 5, 18, 0, tzinfo=UTC))
c.eq(pb(w, This("off", {})).attributes["why"], "vacant", "vacant why")
c.true("electrical_grid_online" not in src, "no electrical_grid_online left")

# ---------------------------------------------------------------- decision precedence
PB = "binary_sensor.ongrid_water_heater_peak_block"
BASE = {"binary_sensor.offgrid_load_shed_water_heater": "off", "sensor.offgrid_load_shed_stage": "0",
        "input_boolean.house_awake": "on", "binary_sensor.offgrid_active": "off",
        "binary_sensor.offgrid_solar_window": "off",
        "binary_sensor.offgrid_water_heater_run": "off", PB: "off", SW: "on",
        "input_number.offgrid_hot_water_share": "30", "sensor.offgrid_spare_power": "0",
        "sensor.offgrid_water_heater_credit": "0"}
PB_RULE = (PB, "rule")


def decide(over, attrs=None, sw=None):
    w = World(dict(BASE, **over), attrs=attrs or {})
    if sw:
        w.set(SW, sw)
    d = desired(w, This("unknown", {}), START)       # fresh: no dwell
    return d.state, d.attributes["rule"], d.attributes["why"]


c.eq(decide({})[:2], ("on", "ongrid_normal"), "on-grid occupied: on")
c.eq(decide({PB: "on"}, {(PB, "why"): "peak 16:00-21:00, probe 140 °F"})[:2], ("off", "peak_block"), "peak block")
c.eq(decide({PB: "on"}, {(PB, "why"): "x"})[2], "x", "peak-block why passed on")
c.eq(decide({}, {PB_RULE: "probe_release", (PB, "why"): "p"})[:2], ("on", "probe_release"), "probe release")
c.eq(decide({}, {PB_RULE: "estimate_release"})[:2], ("on", "estimate_release"), "estimate release")
c.eq(decide({PB: "unavailable"})[:2], ("on", "ongrid_normal"), "peak block unavailable: on")
c.eq(decide({"binary_sensor.offgrid_active": "on"})[:2], ("off", "offgrid_no_window"), "off-grid, no window")
ow = {"binary_sensor.offgrid_active": "on", "binary_sensor.offgrid_solar_window": "on"}
c.eq(decide(ow)[:2], ("off", "offgrid_share"), "off-grid window, run off")
s, r, why = decide(dict(ow, **{"binary_sensor.offgrid_water_heater_run": "on", "sensor.offgrid_spare_power": "4000",
                               "sensor.offgrid_water_heater_credit": "0.31"}))
c.eq((s, r), ("on", "offgrid_share"), "off-grid window, run on")
c.true("30% of 4000 W" in why and "0.31 kWh" in why, f"why has the numbers: {why}")
# off-grid ignores the peak block; vacant beats everything, then load shed
c.eq(decide(dict(ow, **{PB: "on", "binary_sensor.offgrid_water_heater_run": "on"}))[0], "on", "off-grid ignores peak")
c.eq(decide(dict(ow, **{"input_boolean.house_awake": "off", "binary_sensor.offgrid_water_heater_run": "on"}))[:2],
     ("off", "vacant"), "vacant beats off-grid")
c.eq(decide({"input_boolean.house_awake": "off"})[:2], ("off", "vacant"), "vacant on-grid")
SHED = {"binary_sensor.offgrid_load_shed_water_heater": "on", "sensor.offgrid_load_shed_stage": "1"}
s, r, why = decide(dict(ow, **SHED, **{"binary_sensor.offgrid_water_heater_run": "on"}))
c.eq((s, r), ("off", "load_shed"), "load shed beats the off-grid share")
c.true("stage 1" in why, f"load shed why names the stage: {why}")
c.eq(decide(dict(SHED, **{"input_boolean.house_awake": "off"}))[:2], ("off", "vacant"), "vacant beats load shed")
c.eq(decide(dict(SHED, **{"binary_sensor.offgrid_active": "unavailable"}))[1], "load_shed", "load shed beats grid unknown")
# first minute of an outage: the gate still reads on-grid, the shed already acts
c.eq(decide(dict(SHED, **{"sensor.offgrid_load_shed_stage": "2"}), {PB_RULE: "probe_release"})[:2],
     ("off", "load_shed"), "load shed beats on-grid releases")
c.eq(decide({"binary_sensor.offgrid_load_shed_water_heater": "unavailable"})[:2], ("on", "ongrid_normal"),
     "load shed unavailable: not shedding")
c.eq(decide({"binary_sensor.offgrid_active": "unavailable", "input_boolean.house_awake": "off"})[1], "vacant",
     "vacant beats grid unknown")
# the grid state: offgrid_active only (no stand-in)
for v in ("unavailable", "unknown"):
    c.eq(decide({"binary_sensor.offgrid_active": v, "binary_sensor.offgrid_solar_window": "on",
                 "binary_sensor.offgrid_water_heater_run": "on"})[:2], ("off", "grid_unknown"), f"grid {v}: off")

# ---------------------------------------------------------------- dwell
t0 = dt.datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
w = World(dict(BASE), now=t0)
d = desired(w, This("unknown", {}), START)
c.eq((d.state, d.attributes["held"]), ("on", False), "start: on")
# a person turns it off: the sensor holds off for 10 min, then wants on again
w.now = t0 + dt.timedelta(minutes=1)
w.set(SW, "off")
d = desired(w, d)
c.eq((d.state, d.attributes["held"], d.attributes["rule"]), ("off", True, "ongrid_normal"), "held after a move")
c.true("dwell" in d.attributes["why"], "why says held")
for m in (5, 10):
    w.now = t0 + dt.timedelta(minutes=m)
    d = desired(w, d)
    c.eq(d.state, "off", f"still held at {m - 1} min")
w.now = t0 + dt.timedelta(minutes=11)
d = desired(w, d)
c.eq((d.state, d.attributes["held"]), ("on", False), "released after 10 min")
c.true(apply(w, d), "apply turns it on")
d = desired(w, d)
# the peak block comes on 2 min later: held until 10 min after the last move
w.now += dt.timedelta(minutes=2)
w.set(PB, "on")
d = desired(w, d)
c.eq(d.state, "on", "peak block waits for the dwell")
w.now += dt.timedelta(minutes=8)
d = desired(w, d)
c.eq((d.state, d.attributes["rule"]), ("off", "peak_block"), "peak block after the dwell")
apply(w, d)
d = desired(w, d)
# load shed acts at once, even inside the dwell
w.set(PB, "off")
w.now += dt.timedelta(minutes=1)
d = desired(w, d)
c.eq(d.state, "off", "held off")
w.set(SW, "on")                                   # (a person turned it on)
d = desired(w, d)
c.eq(d.state, "on", "held on after the person")
w.set("binary_sensor.offgrid_load_shed_water_heater", "on")
d = desired(w, d)
c.eq((d.state, d.attributes["rule"], d.attributes["held"]), ("off", "load_shed", False), "load shed at once")
# vacant acts at once too, even inside the dwell
wv = World(dict(BASE), now=t0)
dv = desired(wv, This("unknown", {}), START)
wv.now += dt.timedelta(minutes=1)
wv.set(SW, "off")
dv = desired(wv, dv)
wv.set(SW, "on")                                  # a person, 0 min ago: inside the dwell
dv = desired(wv, dv)
c.eq((dv.state, dv.attributes["held"]), ("on", False), "on, as the person left it")
wv.set("input_boolean.house_awake", "off")
dv = desired(wv, dv)
c.eq((dv.state, dv.attributes["rule"], dv.attributes["held"]), ("off", "vacant", False), "vacant at once")
c.true(apply(wv, dv), "vacant applied at once")
# back to occupied 1 min later: on waits for the dwell (the element only comes on after 10 min)
wv.now += dt.timedelta(minutes=1)
dv = desired(wv, dv)
wv.set("input_boolean.house_awake", "on")
dv = desired(wv, dv)
c.eq((dv.state, dv.attributes["held"], dv.attributes["rule"]), ("off", True, "ongrid_normal"), "occupied again: dwell")
wv.now += dt.timedelta(minutes=10)
dv = desired(wv, dv)
c.eq(dv.state, "on", "on after the dwell")
# off-grid outside the window acts at once
w2 = World(dict(BASE), now=t0)
d2 = desired(w2, This("unknown", {}), START)
w2.now += dt.timedelta(minutes=1)
w2.set(SW, "off")
d2 = desired(w2, d2)
w2.set(SW, "on")
d2 = desired(w2, d2)
w2.set("binary_sensor.offgrid_active", "on")
d2 = desired(w2, d2)
c.eq((d2.state, d2.attributes["rule"]), ("off", "offgrid_no_window"), "off-grid outside the window: at once")
# a restart skips the dwell
w2.set("binary_sensor.offgrid_active", "off")
w2.set(SW, "off")
d2 = desired(w2, d2)
c.eq(d2.state, "off", "held")
c.eq(desired(w2, d2, START).state, "on", "start: no dwell")
# a node reconnecting (unavailable -> off) is not a move: on is re-asserted at once
w3 = World(dict(BASE), now=t0)
d3 = desired(w3, This("unknown", {}), START)
w3.now += dt.timedelta(minutes=30)
w3.set(SW, "unavailable")
d3 = desired(w3, d3)
c.eq((d3.state, d3.attributes["sw_prev"]), ("on", "unavailable"), "switch unavailable: wants on")
w3.now += dt.timedelta(minutes=20)
w3.set(SW, "off")
d3 = desired(w3, d3)
c.eq((d3.state, d3.attributes["held"]), ("on", False), "reconnect: no dwell")
c.true(apply(w3, d3), "re-asserted")
# switch unavailable: no hold, the desired state is still published
w4 = World(dict(BASE, **{SW: "unavailable", PB: "on"}), now=t0)
c.eq(desired(w4, This("on", {"sw_prev": "on", "last_toggle": t0.timestamp()})).state, "off", "unavailable switch")
c.done()

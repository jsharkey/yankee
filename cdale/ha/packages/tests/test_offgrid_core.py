"""Tests for offgrid_core.yaml (gate, spare-solar budget, solar window).  python3 -I test_offgrid_core.py"""
import datetime as dt
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Package, World, Checker, native, truthy  # noqa: E402

UTC = dt.timezone.utc
c = Checker("offgrid_core")
pkg = Package("offgrid_core.yaml")

SPARE = "sensor.offgrid_spare_power"
WIN = "binary_sensor.offgrid_solar_window"
sp_ent, sp_block = pkg.entity("offgrid_spare_power"), pkg.block_of("offgrid_spare_power")
win_ent, win_block = pkg.entity("offgrid_solar_window"), pkg.block_of("offgrid_solar_window")
SP_CALC = sp_block["actions"][0]["variables"]["s"]
WIN_CALC = win_block["actions"][0]["variables"]["win"]

# ---------------------------------------------------------------- structure
ids = pkg.unique_ids()
for k in ("offgrid_active", "offgrid_spare_power", "offgrid_solar_window", "offgrid_spare_log",
          "offgrid_window_log"):
    c.true(k in ids, f"missing {k}")
c.eq(len(ids), len(set(ids)), "unique ids")
c.eq(sorted(t.get("id") for t in sp_block["triggers"]), ["start", "tick"], "spare triggers")
c.true(any(t.get("id") == "start" and t.get("event") == "start" for t in win_block["triggers"]), "window start")
c.eq(sp_ent["state_class"], "measurement", "state_class")
for a in ("pv_clear", "throttled", "v_median", "battery_w", "house_w", "controllable_w", "phase", "tunables"):
    c.true(a in sp_ent["attributes"], f"spare attribute {a}")
c.true("tunables" in win_ent["attributes"], "window tunables")
for a in (pkg.automation("offgrid_spare_log"), pkg.automation("offgrid_window_log")):
    c.true(all(t["trigger"] == "state" for t in a["triggers"]), "log automations are state-triggered")


def base_world(**over):
    s = {
        "binary_sensor.offgrid_active": "on", WIN: "on", "sun.sun": "above_horizon",
        "sensor.18kpv_pv_power": "3000", "sensor.18kpv_eps_power": "3000", "sensor.18kpv_battery_power": "0",
        "sensor.18kpv_battery_soc": "99", "sensor.temp_outdoor": "20",
        "sensor.18kpv_pv1_voltage": "450", "sensor.18kpv_pv2_voltage": "452", "sensor.18kpv_pv3_voltage": "451",
        "sensor.emporia_monitor_heat_pump_living_power": "1000",
        "sensor.emporia_monitor_heat_pump_bedrooms_power": "500",
        "sensor.emporia_monitor_heat_pump_basement_power": "0", "sensor.emporia_monitor_a_frame_power": "0",
        "sensor.emporia_monitor_water_heater_power": "0", "sensor.emporia_monitor_total_power": "0",
    }
    s.update(over)
    return World(s, attrs={("sun.sun", "elevation"): 26.5, ("sun.sun", "azimuth"): 180.0},
                 now=dt.datetime(2026, 12, 15, 19, 0, tzinfo=UTC))


def spare(w, trig="tick", write=True):
    """One run of the spare-power template; writes the result back into the world (this = previous)."""
    s = w.value(SP_CALC, variables={"trigger": {"id": trig}})
    st = w.value(sp_ent["state"], variables={"s": s})
    attrs = {k: w.value(v, variables={"s": s}) for k, v in sp_ent["attributes"].items()}
    if write:
        w.set(SPARE, st)
        for k, v in attrs.items():
            w.a[(SPARE, k)] = v
    return st, attrs


def window(w, trig="change"):
    r = w.value(WIN_CALC, variables={"trigger": {"id": trig}})
    on = truthy(w.render(win_ent["state"], variables={"win": r}))
    w.set(WIN, "on" if on else "off")
    for k, v in win_ent["attributes"].items():
        w.a[(WIN, k)] = w.value(v, variables={"win": r})
    return on


def advance(w, seconds):
    w.now = w.now + dt.timedelta(seconds=seconds)


# ---------------------------------------------------------------- 1. clear-sky ceiling
# Reference values (W) made with spare_sun.py's model_t (numpy, verbatim copy of the function) and the
# ratified parameters S=14.14, tilt 28.9, az 181.5, D=0, horizons 1 east / 3 west, gamma 0.0064:
#   model_t([14.14, 28.9, 181.5, 0, 1, 3, 0.0064], e, az, T_out_F) x 1000
REF = [  # (elevation, azimuth, outdoor °F, PV_clear W)
    (26.5, 180.0, 20.0, 10241.8),
    (26.5, 180.0, 60.0, 8914.1),
    (10.0, 130.0, 15.0, 3817.4),
    (5.0, 230.0, 25.0, 1996.6),
    (2.0, 120.0, 30.0, 589.6),    # above the 1° east horizon
    (2.0, 240.0, 30.0, 0.0),      # below the 3° west horizon
    (0.5, 125.0, 30.0, 0.0),
    (-3.0, 240.0, 30.0, 0.0),
    (45.0, 150.0, 50.0, 11433.5),
    (70.0, 181.5, 85.0, 11259.3),
    (60.0, 250.0, 80.0, 9970.5),
    (15.0, 100.0, -10.0, 3404.0),
    (3.5, 235.0, 20.0, 1290.9),
]
for e, az, tf, want in REF:
    w = base_world(**{"sensor.temp_outdoor": str(tf)})
    w.a[("sun.sun", "elevation")], w.a[("sun.sun", "azimuth")] = e, az
    _, a = spare(w, write=False)
    c.near(a["pv_clear"], want, 1.0, f"pv_clear e={e} az={az} T={tf}")
# °C outdoor sensor accepted
w = base_world(**{"sensor.temp_outdoor": str((60 - 32) / 1.8)})
w.a[("sensor.temp_outdoor", "unit_of_measurement")] = "°C"
c.near(spare(w, write=False)[1]["pv_clear"], 8914.1, 1.0, "pv_clear with °C")

# ---------------------------------------------------------------- 2. V_throttle(d) and the detector
for day, want in ((dt.datetime(2026, 1, 15), 442.0), (dt.datetime(2026, 7, 16), 414.0),
                  (dt.datetime(2026, 12, 15), 428 + 14 * math.cos(2 * math.pi * (349 - 15) / 365.25))):
    w = base_world()
    w.now = day.replace(hour=19, tzinfo=UTC)
    c.near(spare(w, write=False)[1]["v_throttle"], want, 0.11, f"V_throttle {day.date()}")
w = base_world()
_, a = spare(w, write=False)
c.eq(a["v_median"], 451.0, "median of three")
c.eq(a["throttled"], True, "throttled at 451 V in December")
w = base_world(**{"sensor.18kpv_pv1_voltage": "400", "sensor.18kpv_pv3_voltage": "unavailable"})
_, a = spare(w, write=False)
c.eq(a["v_median"], 426.0, "median of two")
c.eq(a["throttled"], False, "426 V is the normal band in December")
w = base_world(**{"sensor.18kpv_pv1_voltage": "unknown", "sensor.18kpv_pv2_voltage": "unknown",
                  "sensor.18kpv_pv3_voltage": "unknown"})
_, a = spare(w, write=False)
c.eq((a["v_median"], a["throttled"]), (None, False), "no voltages")
w = base_world()
w.a[("sun.sun", "elevation")], w.a[("sun.sun", "azimuth")] = 9.0, 225.0   # within 8° of the west horizon
c.eq(spare(w, write=False)[1]["throttled"], False, "dusk: high voltage is not throttling")
w = base_world()
w.a[("sun.sun", "elevation")], w.a[("sun.sun", "azimuth")] = 2.0, 120.0   # weak morning sun
c.eq(spare(w, write=False)[1]["throttled"], False, "pv_clear under GOOD_SUN_W")

# ---------------------------------------------------------------- 3. loads, units, battery sign
w = base_world(**{"sensor.emporia_monitor_water_heater_power": "5.35", "sensor.18kpv_eps_power": "9.0",
                  "sensor.18kpv_battery_power": "-0.8", "sensor.emporia_monitor_a_frame_power": "200"})
for e in ("sensor.emporia_monitor_water_heater_power", "sensor.18kpv_eps_power", "sensor.18kpv_battery_power"):
    w.a[(e, "unit_of_measurement")] = "kW"
_, a = spare(w, write=False)
c.eq(a["controllable_w"], 1000 + 500 + 200 + 5350, "controllable = heat pumps + element")
c.eq(a["house_w"], 9000 - 7050, "house = EPS - controllable")
c.eq(a["battery_w"], -800, "battery: + = discharging (charging reads -)")
w = base_world(**{"sensor.18kpv_battery_power": "unavailable"})
c.eq(spare(w, write=False)[1]["battery_w"], None, "battery missing")

# ---------------------------------------------------------------- 4. raise / hold / lower
# off-grid, window open, December noon (pv_clear 10242 W at 20 °F), house 3000 - 1500 = 1500 W
w = base_world()
w.s[SPARE] = "0"
st, a = spare(w)
ceiling = a["ceiling_w"]
c.eq(a["house_w"], 1500, "house")
c.near(ceiling, 10241.8 - 1500, 1, "ceiling")
step1 = max(500, 0.2 * (a["pv_clear"] - 3000))
c.eq((a["phase"], a["rule"]), ("raise", "raise"), "first tick raises")
c.near(st, step1, 1, "raise step size = max(500, 20% of clear - PV)")
t_step = a["step_at"]
advance(w, 30)
st2, a = spare(w)
c.eq(st2, st, "no raise step within 3 min")
c.eq(a["step_at"], t_step, "no log between raise steps")
advance(w, 150)
st3, a = spare(w)
c.near(st3, st + step1, 1, "second raise step after 180 s")
c.true(a["step_at"] != t_step, "raise step is logged")
# PV follows the load (throttled): small gap -> the 500 W minimum
w.s["sensor.18kpv_pv_power"] = "9500"
advance(w, 180)
st4, a = spare(w)
c.near(st4, st3 + 500, 1, "minimum step 500 W")
# never above the ceiling
for _ in range(20):
    advance(w, 180)
    st5, a = spare(w)
c.near(st5, ceiling, 1, "capped at pv_clear - house")
# not throttled, no discharge: hold
w.s["sensor.18kpv_pv2_voltage"] = "400"
w.s["sensor.18kpv_pv1_voltage"] = "400"
advance(w, 180)
st6, a = spare(w)
c.eq((st6, a["phase"], a["rule"]), (st5, "hold", "hold"), "hold when not throttled")

# cloud: 1.0 kW discharge tolerated for 10 min, then back off to PV - house - 300
w.s["sensor.18kpv_pv1_voltage"] = "450"
w.s["sensor.18kpv_pv2_voltage"] = "452"
w.s["sensor.18kpv_pv_power"] = "6000"
w.s["sensor.18kpv_battery_power"] = "1000"
advance(w, 30)
st7, a = spare(w)
c.eq((st7, a["phase"], a["rule"]), (st5, "lower", "cloud_ride"), "cloud ride holds the budget")
since = a["discharge_since"]
for _ in range(19):   # 9.5 min
    advance(w, 30)
    st8, a = spare(w)
c.eq((st8, a["rule"]), (st5, "cloud_ride"), "still riding at 9.5 min")
c.eq(a["discharge_since"], since, "ride timer kept")
advance(w, 30)
st9, a = spare(w)
c.eq(a["rule"], "lower", "lower at 10 min")
c.eq(st9, 6000 - 1500 - 300, "backed off to PV - house - 300")
# discharge ends: timer cleared, throttling resumes
w.s["sensor.18kpv_battery_power"] = "-200"
advance(w, 30)
st10, a = spare(w)
c.eq((a["rule"], a["discharge_since"]), ("raise", None), "discharge over")
c.true(st10 > st9, "raises again")

# more than 1.5 kW: back off at once
w.s["sensor.18kpv_battery_power"] = "2000"
w.s["sensor.18kpv_pv_power"] = "5000"
advance(w, 30)
st11, a = spare(w)
c.eq((a["rule"], a["phase"], st11), ("lower", "lower", 5000 - 1500 - 300), "> 1.5 kW backs off at once")
# the lower step never raises the budget
w.s["sensor.18kpv_pv_power"] = "9000"
advance(w, 30)
st12, a = spare(w)
c.eq(st12, st11, "lower doesn't raise")
# lowered to zero: lowered_to_zero sticks until the budget rises again
w.s["sensor.18kpv_pv_power"] = "1500"
advance(w, 30)
st13, a = spare(w)
c.eq((st13, a["lowered_to_zero"]), (0, True), "lowered to zero")
w.s["sensor.18kpv_battery_power"] = "0"
w.s["sensor.18kpv_pv1_voltage"] = w.s["sensor.18kpv_pv2_voltage"] = "400"
advance(w, 30)
st14, a = spare(w)
c.eq((st14, a["rule"], a["lowered_to_zero"]), (0, "hold", True), "zero flag sticks while held")
# battery sensor missing: no raise step
w = base_world(**{"sensor.18kpv_battery_power": "unavailable"})
w.s[SPARE] = "1000"
st, a = spare(w)
c.eq((st, a["rule"]), (1000, "hold"), "no battery reading: hold")

# window closed off-grid: 0
w = base_world(**{WIN: "off"})
w.s[SPARE] = "4000"
st, a = spare(w)
c.eq((st, a["phase"]), (0, "hold"), "window closed: budget 0")

# on-grid what-if: measured surplus, not throttled at the normal voltage, pv_clear above PV
w = base_world(**{"binary_sensor.offgrid_active": "off", WIN: "off", "sensor.18kpv_eps_power": "0",
                  "sensor.18kpv_pv_power": "9800", "sensor.emporia_monitor_total_power": "-6000",
                  "sensor.18kpv_battery_power": "-1000", "sensor.18kpv_pv1_voltage": "395",
                  "sensor.18kpv_pv2_voltage": "398", "sensor.18kpv_pv3_voltage": "401"})
w.s[SPARE] = "0"
st, a = spare(w)
c.eq(a["house_w"], 9800 - 6000 - 1000 - 1500, "on-grid house = PV + grid + battery - controllable")
c.eq(a["throttled"], False, "on-grid: not throttled")
c.true(a["pv_clear"] > 9800, "pv_clear above measured PV on a clear day")
c.eq((st, a["phase"]), (9800 - 1300 - 300, "hold"), "on-grid what-if budget")

# start fresh: restored state ignored
w = base_world()
w.s[SPARE] = "6500"
for k, v in {"rule": "raise", "last_raise": w.now.timestamp(), "discharge_since": w.now.timestamp() - 500,
             "lowered_to_zero": True, "step_at": "x"}.items():
    w.a[(SPARE, k)] = v
st, a = spare(w, trig="start")
c.eq((st, a["phase"], a["last_raise"], a["discharge_since"], a["lowered_to_zero"]), (0, "hold", None, None, False),
     "start: fresh budget and timers")
c.true(a["step_at"] != "x", "start record")
advance(w, 30)
st, a = spare(w)
c.eq(a["rule"], "raise", "raises right after the start")
w = base_world(**{"binary_sensor.offgrid_active": "off"})
w.s[SPARE] = "6500"
st, a = spare(w, trig="start")
c.eq(st, 3000 - 1500 - 300, "start on-grid: the what-if")

# ---------------------------------------------------------------- 5. the window latch
def wworld(**over):
    w = base_world(**over)
    w.s[WIN] = over.get(WIN, "off")
    w.s[SPARE] = "0"
    for k, v in {"pv_clear": 8000, "house_w": 1500, "throttled": False, "lowered_to_zero": False}.items():
        w.a[(SPARE, k)] = v
    return w


w = wworld(**{"sensor.18kpv_battery_soc": "97.5"})
c.eq(window(w), False, "97.5 %: closed")
w.s["sensor.18kpv_battery_soc"] = "98"
c.eq(window(w), True, "98 % + clear - house > 290 W: opens")
c.eq(w.a[(WIN, "rule")], "window_open", "open rule")
w.s["sensor.18kpv_battery_soc"] = "90.5"
c.eq(window(w), True, "latched above 90 %")
w.s["sensor.18kpv_battery_soc"] = "89.9"
c.eq(window(w), False, "< 90 %: closes at once")
c.true("90" in w.a[(WIN, "why")], "why names the SOC")
w.s["sensor.18kpv_battery_soc"] = "95"
c.eq(window(w), False, "doesn't reopen at 95 %")
# opening needs spare solar: room under 290 W and not throttled
w = wworld()
w.a[(SPARE, "pv_clear")] = 1700
c.eq(window(w), False, "no spare: stays closed at 99 %")
w.a[(SPARE, "throttled")] = True
c.eq(window(w), True, "throttled counts as spare")
# spare ends: 10-min off-delay
w = wworld()
c.eq(window(w), True, "open")
w.a[(SPARE, "pv_clear")] = 1400               # clear-sky PV fell to the house load
c.eq(window(w), True, "spare ended: still open")
t0 = w.a[(WIN, "ended_since")]
c.true(t0 is not None, "end timer started")
advance(w, 540)
c.eq(window(w), True, "9 min: open")
w.a[(SPARE, "pv_clear")] = 3000               # recovers: timer reset
c.eq((window(w), w.a[(WIN, "ended_since")]), (True, None), "spare back: timer cleared")
w.s[SPARE] = "0"
w.a[(SPARE, "lowered_to_zero")] = True         # the lower step backed the budget to zero
c.eq(window(w), True, "lowered to zero: still open")
advance(w, 599)
c.eq(window(w), True, "9:59: open")
advance(w, 1)
c.eq(window(w), False, "10 min: closed")
c.true("lower" in w.a[(WIN, "why")], "why names the lower step")
# budget 0 right after opening (not lowered) doesn't count as ended
w = wworld()
window(w)
advance(w, 900)
c.eq((window(w), w.a[(WIN, "ended_since")]), (True, None), "fresh 0 budget isn't the end")
# on-grid: off
w = wworld(**{"binary_sensor.offgrid_active": "off"})
c.eq(window(w), False, "on-grid: off")
w = wworld(**{WIN: "on"})
w.s["binary_sensor.offgrid_active"] = "off"
c.eq(window(w), False, "grid returns: closes at once")
# start fresh: a restored 'on' at 95 % is not kept
w = wworld(**{WIN: "on", "sensor.18kpv_battery_soc": "95"})
c.eq(window(w, trig="start"), False, "start at 95 %: closed")
w = wworld(**{WIN: "off", "sensor.18kpv_battery_soc": "99"})
c.eq(window(w, trig="start"), True, "start at 99 % with spare: open")
c.true(w.a[(WIN, "why")].startswith("HA start"), "start why")
c.eq(w.a[(WIN, "tunables")]["OPEN_SOC"], 98, "window tunables")

# ---------------------------------------------------------------- 6. the gate
gate = pkg.entity("offgrid_active")
c.eq((gate["delay_on"], gate["delay_off"]), ("00:01:00", "00:05:00"), "gate debounce")
# trigger-based, so HA restores its last value across a restart; it re-renders on any source change
gblock = pkg.block_of("offgrid_active")
gtr = gblock.get("triggers") or []
c.eq(sorted(gtr[0]["entity_id"]), sorted(["sensor.18kpv_grid_frequency", "sensor.18kpv_eps_power",
                                          "sensor.emporia_monitor_phase_a_power", "sensor.emporia_monitor_phase_b_power"]),
     "gate triggers on every source")
c.true(any(t.get("trigger") == "homeassistant" and t.get("event") == "start" for t in gtr), "gate renders at start")
c.true("emporia_v" not in gate["attributes"], "the Emporia leg voltages aren't the grid's")
HZ, EPS = "sensor.18kpv_grid_frequency", "sensor.18kpv_eps_power"
for hz, eps, want in (("60.0", "0", False), ("60.02", "-150", False), ("50", "0", False),
                      ("60.0", "3200", True), ("0", "3200", True), ("0", "0", True), ("49.9", "0", True)):
    w = World({HZ: hz, EPS: eps})
    c.eq(truthy(w.render(gate["state"])), want, f"gate at {hz} Hz, EPS {eps} W")
    c.eq(native(w.render(gate["availability"])), True, "available")
for missing in (HZ, EPS):
    w = World({HZ: "60", EPS: "0"})
    w.s[missing] = "unavailable"
    c.eq(native(w.render(gate["availability"])), False, f"unavailable without {missing}")
# the Emporia grid CTs: the fallback only while the inverter doesn't report
PA, PB = "sensor.emporia_monitor_phase_a_power", "sensor.emporia_monitor_phase_b_power"
c.true("set EMPORIA_GRID_MIN_W = 0.3" in gate["state"], "fallback threshold")
c.eq(World().value(gate["attributes"]["tunables"]), {"EMPORIA_GRID_MIN_W": 0.3}, "gate tunables")
for a, b, want in (("0.6", "0.4", False), ("1.1", "0", False), ("-0.8", "0", False), ("0", "0", True),
                   ("0.1", "0.1", True), ("0.2", "-0.15", False), ("0.0012", "unavailable", False)):
    w = World({HZ: "unavailable", EPS: "unavailable", PA: a, PB: b},
              attrs={(PA, "unit_of_measurement"): "kW"} if a == "0.0012" else {})
    c.eq(native(w.render(gate["availability"])), True, f"available on the Emporia ({a}, {b})")
    c.eq(truthy(w.render(gate["state"])), want, f"Emporia fallback at {a} + {b} W")
    c.eq(w.render(gate["attributes"]["source"]), "emporia", "source emporia")
w = World({HZ: "60", EPS: "3000", PA: "1.0", PB: "0.5"})
c.eq((truthy(w.render(gate["state"])), w.render(gate["attributes"]["source"])), (True, "inverter"),
     "the inverter is trusted over the CTs when it reports")
c.eq(w.value(gate["attributes"]["emporia_w"]), 1.5, "emporia_w")
w = World({HZ: "unavailable", EPS: "0", PA: "unavailable", PB: "unknown"})
c.eq((native(w.render(gate["availability"])), w.render(gate["attributes"]["source"])), (False, "none"),
     "unavailable without the inverter or the Emporia")
c.eq(w.value(gate["attributes"]["emporia_w"]), None, "no emporia_w")
w = World({HZ: "59.98", EPS: "0", "sensor.18kpv_grid_l1_voltage": "241.5"})
c.eq((w.value(gate["attributes"]["grid_hz"]), w.value(gate["attributes"]["grid_v"])), (59.98, 241.5), "grid_hz, grid_v")
c.true("electrical_grid_online" not in open(pkg.path).read().split("template:", 1)[1], "no electrical_grid_online")

# ---------------------------------------------------------------- 6b. the load shed
stage_e = pkg.entity("offgrid_load_shed_stage")
shed_wh, shed_aux = pkg.entity("offgrid_load_shed_water_heater"), pkg.entity("offgrid_load_shed_aux_heat_pumps")
WH, AF, BS = ("sensor.emporia_monitor_water_heater_power", "sensor.emporia_monitor_a_frame_power",
              "sensor.emporia_monitor_heat_pump_basement_power")


def shed_world(eps, hz="0", wh="0", af="0", bs="0"):
    return World({HZ: hz, EPS: str(eps), WH: str(wh), AF: str(af), BS: str(bs)})


def stage(w, prev="0", age_s=600):
    this = w.this(state=str(prev), last_changed=w.now - dt.timedelta(seconds=age_s))
    return w.value(stage_e["state"], this=this)


# 0 on-grid, at once, whatever the previous stage and the hold
c.eq(stage(shed_world(0, hz="60")), 0, "on-grid: 0")
c.eq(stage(shed_world(0, hz="60"), prev=2, age_s=5), 0, "on-grid: 0 at once, no hold")
c.eq(stage(shed_world(12000, hz="60")), 2, "EPS > 0 with grid frequency: not on-grid by the test, shed")
c.eq(stage(shed_world(0, hz="0"), prev=0), 0, "off-grid, EPS 0: nothing to shed")
# the shedding order: the water heater first (projected at its 5.7 kW worst case), then the aux heat pumps
c.eq(stage(shed_world(4000)), 0, "4 kW house: 4 + 5.7 <= 10 kW -> 0")
c.eq(stage(shed_world(4400)), 1, "4.4 kW house: 4.4 + 5.7 > 10 kW -> stage 1 (the water heater)")
c.eq(stage(shed_world(5900)), 1, "5.9 kW house: 5.9 + 4 <= 10 with the water heater shed -> stage 1")
c.eq(stage(shed_world(7000)), 2, "7 kW house: 7 + 4 > 10 -> stage 2 (the aux heat pumps too)")
# live draws: the element running, the aux heat pumps running
c.eq(stage(shed_world(9000, wh=5350, af=600, bs=400)), 0, "9 kW EPS with the element on: 2.65 + 5.7 + 1 -> 0")
c.eq(stage(shed_world(11000, wh=5350, af=600, bs=400)), 1, "11 kW EPS: the water heater sheds first")
c.eq(stage(shed_world(13000, wh=5350, af=600, bs=400)), 2, "13 kW EPS: then the aux heat pumps")
c.eq(stage(shed_world(9000, af=4500)), 1, "an aux draw above its worst case counts as is")
# the restore band: a shed load comes back only below LIMIT - BAND (9.5 kW projected)
c.eq(stage(shed_world(4100), prev=1), 1, "stage 1 at 4.1 kW: 9.8 kW projected, inside the band: stays 1")
c.eq(stage(shed_world(3700), prev=1), 0, "stage 1 at 3.7 kW: 9.4 kW projected, below the band: 0")
c.eq(stage(shed_world(6000), prev=2), 2, "stage 2 at 6 kW: 10 kW projected, inside the band: stays 2")
c.eq(stage(shed_world(5400), prev=2), 1, "stage 2 at 5.4 kW: 9.4 kW projected: down to 1")
c.eq(stage(shed_world(4100), prev=0), 0, "not shed at 4.1 kW: 9.8 kW projected <= 10 kW: 0")
# the 120 s hold: stepping down waits until the stage has been unchanged 120 s; stepping up doesn't
for age, want in ((0, 1), (60, 1), (119, 1), (120, 0), (600, 0)):
    c.eq(stage(shed_world(3000), prev=1, age_s=age), want, f"step down after {age} s unchanged -> {want}")
c.eq(stage(shed_world(3000), prev=2, age_s=30), 2, "stage 2, held")
c.eq(stage(shed_world(7000), prev=1, age_s=0), 2, "stepping up is at once")
c.eq(stage(shed_world(3000), prev="unknown", age_s=0), 0, "restart: no previous stage")
# availability: EPS only (the frequency missing still sheds off EPS)
w = shed_world(7000)
c.eq(native(w.render(stage_e["availability"])), True, "available")
w.s[HZ] = "unavailable"
c.eq(stage(w), 2, "no frequency: shed off EPS")
w.s[EPS] = "unavailable"
c.eq(native(w.render(stage_e["availability"])), False, "unavailable without EPS")
# tunables attribute matches the template's constants
tun = World().value(stage_e["attributes"]["tunables"])
src = stage_e["state"]
for k in ("LIMIT_W", "BAND_W", "HOLD_S"):
    c.true(f"set {k} = {tun[k]} " in src, f"tunable {k}")
c.eq([l["worst_w"] for l in tun["loads"]], [5700, 4000], "worst cases")
c.true("'worst': 5700" in src and "'worst': 4000" in src, "worst cases in the template")
# the gates
for st, want_wh, want_aux in (("0", False, False), ("1", True, False), ("2", True, True)):
    w = World({"sensor.offgrid_load_shed_stage": st})
    c.eq((truthy(w.render(shed_wh["state"])), truthy(w.render(shed_aux["state"]))), (want_wh, want_aux), f"gates at {st}")
    c.eq(native(w.render(shed_wh["availability"])), True, "gate available")
w = World({"sensor.offgrid_load_shed_stage": "unavailable"})
c.eq((native(w.render(shed_wh["availability"])), native(w.render(shed_aux["availability"]))), (False, False),
     "gates unavailable without the stage")
# the inverter test is the same everywhere it is repeated
core_txt = open(pkg.path).read()
log_txt = open(os.path.join(os.path.dirname(pkg.path), "cdale_log.yaml")).read()
c.true("states('sensor.18kpv_grid_frequency') | float(0) >= 50" in gate["state"]
       and "states('sensor.18kpv_eps_power') | float(0) <= 0" in gate["state"], "gate test")
c.true("states('sensor.18kpv_grid_frequency') | float(0) >= 50 and eps <= 0" in src, "shed test")
c.true("states(HZ) | float(0) >= 50 and states(EPS) | float(0) <= 0" in log_txt, "log raw test")
for k in ("offgrid_load_shed_stage", "offgrid_load_shed_water_heater", "offgrid_load_shed_aux_heat_pumps"):
    c.true(k in pkg.unique_ids(), f"missing {k}")

# ---------------------------------------------------------------- 7. log automation templates render
w = base_world()
w.s[SPARE] = "0"
st, a = spare(w)


class S:
    def __init__(self, state, attributes):
        self.state, self.attributes = state, attributes


trig = {"to_state": S(str(st), a), "from_state": S("0", {}), "id": "open"}
data = pkg.automation("offgrid_spare_log")["actions"][0]["data"]
c.eq(w.value(data["rule"], variables={"trigger": trig}), "raise", "log rule")
c.eq(w.value(data["action"], variables={"trigger": trig}), "raise_budget", "log action")
ex = w.value(data["extra"], variables={"trigger": trig})
c.eq(sorted(ex), sorted(["budget", "controllable_w", "pv_clear", "pv", "battery_w", "v_median", "house_w",
                         "phase", "throttled"]), "log extra")
wdata = pkg.automation("offgrid_window_log")["actions"][0]["data"]
c.eq(w.value(wdata["rule"], variables={"trigger": trig}), "window_open", "window log rule")
c.true(isinstance(w.value(wdata["extra"], variables={"trigger": trig}), dict), "window log extra")
c.eq(a["tunables"]["DIS_TOL_W"], 1500, "spare tunables")


# the element's on-pulse is excused: 5.35 kW element on, battery covering 5 kW of it -> no lower step
w = base_world(**{"sensor.18kpv_eps_power": "8350", "sensor.emporia_monitor_water_heater_power": "5350",
                  "sensor.18kpv_battery_power": "5000"})
spare(w, trig="start"); advance(w, 30)
w.s["sensor.18kpv_pv1_voltage"] = w.s["sensor.18kpv_pv2_voltage"] = w.s["sensor.18kpv_pv3_voltage"] = "400"
w.a[(SPARE, "rule")] = "hold"; w.set(SPARE, "3000")
st, a = spare(w)
c.true(a["phase"] != "lower" and st == 3000, f"element pulse doesn't trip the lower step ({a['phase']}, {st})")
w.s["sensor.18kpv_battery_power"] = "7000"     # 1.65 kW beyond the element: lower at once
advance(w, 30)
st, a = spare(w)
c.eq((a["rule"], a["phase"]), ("lower", "lower"), "discharge beyond the element still lowers")
c.done()

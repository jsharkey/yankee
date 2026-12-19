"""water_heater_model.yaml: the 4-layer tank estimate, checked tick by tick against tests/tank4.py.

Run:  python3 -I cdale/ha/packages/tests/test_water_heater_model.py
"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Package, World, Checker, This  # noqa: E402
from tank4 import Tank4  # noqa: E402

c = Checker("water_heater_model")
pkg = Package("water_heater_model.yaml")
ent = pkg.entity("hot_water_left")
WE, HE = "sensor.emporia_monitor_well_daily_energy", "sensor.emporia_monitor_water_heater_daily_energy"
PWR, SW = "sensor.emporia_monitor_water_heater_power", "switch.water_heater"
SPRINKLER = "valve.sprinkler_main_valve"
UTC = dt.timezone.utc


def tick(w, th):
    at = w.attributes(ent, this=th)
    st = w.value(ent["state"], this=th)
    return This(st, at, w.now)


# no ids in the package collide, everything has one
c.true(all(pkg.unique_ids()), "unique_id on everything")
c.eq(ent.get("state_class"), "measurement", "state_class")
c.true("display" not in ent["attributes"], "no display attribute")

w = World({WE: "1.000", HE: "0", PWR: "0", SW: "on"},
          attrs={(WE, "unit_of_measurement"): "kWh", (HE, "unit_of_measurement"): "Wh"},
          now=dt.datetime(2026, 1, 10, 12, 0, tzinfo=UTC))
th = tick(w, This("unknown", {}))
c.eq(th.attributes["layers_next"], [140.0] * 4, "fresh tank is full")
c.eq(th.state, 44.0, "first state: default full")
c.eq(th.attributes["showers"], round(44 / 11.5, 1), "showers attribute is a number")
c.true(isinstance(th.attributes["showers"], float), "showers is a float")

# a morning: two draws, one element burn, standby; compare every tick (morning: hot share 24%)
ref = Tank4(t0=140.0, t_in=45.0)
wcum, hcum = 1.0, 0.0
for minute in range(1, 240):
    well = 0.02 if 30 <= minute < 40 else (0.03 if 100 <= minute < 115 else 0.0)
    wh = 5.35 / 60 if 150 <= minute < 190 else 0.0
    w.now += dt.timedelta(minutes=1)
    wcum += well
    hcum += wh
    w.set(WE, f"{wcum:.6f}")
    w.set(HE, f"{hcum * 1000:.4f}")
    w.set(PWR, "5350" if wh > 0 else "0")
    w.set(SW, "off")                               # keep the re-anchor out of this comparison
    th = tick(w, th)
    ref.tick(wh, well * 264 * 0.24, 1 / 60)
    got = th.attributes["layers_next"]
    assert all(abs(a - b) < 0.05 for a, b in zip(got, ref.T)), (minute, got, ref.T)
    c.n += 1
c.true(min(ref.T) < 130, "the draws cooled the tank")

# usable_next one tick later equals 0.75 x the reference's usable gallons; state and showers a tick after
w.now += dt.timedelta(minutes=1)
th2 = tick(w, th)
r2 = Tank4()
r2.T = list(th.attributes["layers_next"])
c.near(th2.attributes["usable_next"], 0.75 * r2.usable(), 0.06, "usable_next")
w.now += dt.timedelta(minutes=1)
th3 = tick(w, th2)
c.eq(th3.state, th2.attributes["usable_next"], "state shows usable_next")
c.near(th3.attributes["showers"], th2.attributes["usable_next"] / 11.5, 0.051, "showers = gal / 11.5")

# evening: the hot share is 40%
w2 = World({WE: "1.000", HE: "0", PWR: "0", SW: "off"},
           attrs={(WE, "unit_of_measurement"): "kWh", (HE, "unit_of_measurement"): "Wh"},
           now=dt.datetime(2026, 1, 10, 18, 0, tzinfo=UTC))
t = tick(w2, This("unknown", {}))
w2.now += dt.timedelta(minutes=1)
w2.set(WE, "1.050")
t = tick(w2, t)
r = Tank4()
r.tick(0, 0.05 * 264 * 0.40, 1 / 60)
c.true(all(abs(a - b) < 0.05 for a, b in zip(t.attributes["layers_next"], r.T)), "40% evening hot share")

# re-anchor: heating, then satisfied with the switch on -> all layers 140 °F
w.set(PWR, "5350")
w.set(SW, "on")
w.now += dt.timedelta(minutes=1)
th = tick(w, th3)
c.eq(th.attributes["was_heating"], True, "was heating")
w.set(PWR, "0")
w.now += dt.timedelta(minutes=1)
th = tick(w, th)
c.eq(th.attributes["layers_next"], [140.0] * 4, "re-anchored")
# ... and a kW-unit power sensor is handled
w.set(PWR, "5.35")
w.a[(PWR, "unit_of_measurement")] = "kW"
w.now += dt.timedelta(minutes=1)
c.eq(tick(w, th).attributes["was_heating"], True, "kW power handled")
w.set(PWR, "0")
del w.a[(PWR, "unit_of_measurement")]

# sprinklers: well use ignored
before = list(th.attributes["layers_next"])
w.set(SPRINKLER, "open")
w.set(WE, f"{wcum + 1:.6f}")
w.set(SW, "off")
w.now += dt.timedelta(minutes=1)
th = tick(w, th)
c.near(th.attributes["layers_next"][0], before[0], 0.05, "sprinkler draw ignored")
w.set(SPRINKLER, "closed")

# daily counter reset at midnight: the new value counts from zero, not negative
w.set(WE, "0.010")
w.now += dt.timedelta(minutes=1)
th = tick(w, th)
c.true(th.attributes["layers_next"][0] <= before[0], "counter reset handled")

# missing meters: the model holds (no draw, no heat), and remembers the last good counter
w.set(WE, "unavailable")
w.set(HE, "unavailable")
w.now += dt.timedelta(minutes=1)
th4 = tick(w, th)
c.eq(th4.attributes["well_kwh"], th.attributes["well_kwh"], "last good well counter kept")
c.near(th4.attributes["layers_next"][0], th.attributes["layers_next"][0], 0.05, "holds while unavailable")

# the ambient around the tank: the sensor when it reads (°F or °C), else 55 °F; a warmer room loses less
AMB = "sensor.temp_bsmt"


def idle(amb_state=None, unit="°F", hours=6):
    w2 = World({WE: "1.000", HE: "0", PWR: "0", SW: "off"},
               attrs={(WE, "unit_of_measurement"): "kWh", (HE, "unit_of_measurement"): "Wh"},
               now=dt.datetime(2026, 1, 10, 0, 0, tzinfo=UTC))
    if amb_state is not None:
        w2.set(AMB, amb_state, unit_of_measurement=unit)
    t2 = tick(w2, This("unknown", {}))
    for _ in range(hours * 60):
        w2.now += dt.timedelta(minutes=1)
        t2 = tick(w2, t2)
    return t2.attributes["layers_next"][0]


base = idle()
c.near(idle("55"), base, 1e-6, "no sensor = 55 °F")
c.near(idle("unavailable"), base, 1e-6, "unavailable = 55 °F")
c.near(idle("12.7778", "°C"), base, 1e-3, "°C converted")
c.true(idle("75") > base, "warmer room, less standby loss")
c.near(idle("-40"), base, 1e-6, "implausible reading ignored")
c.done()

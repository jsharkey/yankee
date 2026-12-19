"""Tests for hvac_cop.yaml's heating flags (from the requested mode) and the COP gates.  python3 -I test_hvac_cop.py"""
import os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Checker, Package, World, truthy  # noqa: E402

pkg = Package("hvac_cop.yaml")
c = Checker("hvac_cop")
AREA = {"living": "family", "bedrooms": "bedrooms", "basement": "basement"}


def flag(key, states):
    e = pkg.entity(key)
    w = World(states)
    avail = truthy(w.value(e["availability"]))
    return (truthy(w.value(e["state"])) if avail else None), e


for unit, area in AREA.items():
    d = f"sensor.hvac_{area}_desired"
    for want, exp in (("heat", True), ("cool", False), ("off", False), ("unavailable", None)):
        got, e = flag(f"heat_pump_{unit}_heating", {d: want})
        c.eq(got, exp, f"{unit}: requested {want}")
    c.true("delay_on" not in e and "delay_off" not in e, f"{unit}: no debounce")

all_d = [f"sensor.hvac_{a}_desired" for a in AREA.values()]
c.eq(flag("heat_pump_heating_mode", {all_d[0]: "cool", all_d[1]: "heat", all_d[2]: "off"})[0], True, "any heat -> on")
c.eq(flag("heat_pump_heating_mode", {all_d[0]: "cool", all_d[1]: "off", all_d[2]: "off"})[0], False, "no heat -> off")
c.eq(flag("heat_pump_heating_mode", {all_d[0]: "heat"})[0], True, "one known is enough")
c.eq(flag("heat_pump_heating_mode", {})[0], None, "none known -> unavailable")
c.true("delay_on" not in pkg.entity("heat_pump_heating_mode"), "global: no debounce")

# Each COP / BTU / heating-power sensor is gated on its own unit's flag only.
n = 0
for _k, _b, e in pkg.template_entities():
    m = re.fullmatch(r"heat_pump_(bedrooms|living|basement)_(cop|btus|heating_power)", e.get("name", ""))
    if not m:
        continue
    n += 1
    av = e["availability"]
    c.true(f"binary_sensor.heat_pump_{m.group(1)}_heating" in av, e["name"] + ": own unit's flag")
    c.true("heat_pump_heating_mode" not in av, e["name"] + ": not the global flag")
    unit = m.group(1)
    pw = f"sensor.emporia_monitor_heat_pump_{unit}_power"
    base = {pw: "1.0", "sensor.temp_outdoor": "30"}
    w = World(dict(base, **{f"binary_sensor.heat_pump_{unit}_heating": "on"}))
    c.eq(truthy(w.value(av)), True, e["name"] + ": available while heating")
    w = World(dict(base, **{f"binary_sensor.heat_pump_{unit}_heating": "off"}))
    c.eq(truthy(w.value(av)), False, e["name"] + ": unavailable while not heating")
c.eq(n, 9, "nine gated sensors")
c.done()

"""Tests for hvac_settings.yaml (helpers, the reset script's choices).  python3 -I test_hvac_settings.py"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Checker, Package, World  # noqa: E402

pkg = Package("hvac_settings.yaml")
c = Checker("hvac_settings")
ZONES = ["upstairs_loft", "downstairs_kitchen", "upstairs_bedrooms", "downstairs_bedrooms", "a_frame", "basement"]
for z in ZONES:
    n = pkg.doc["input_number"][f"hvac_target_{z}"]
    c.eq((n["min"], n["max"], n["step"], n["initial"], n["unit_of_measurement"]), (60, 80, 1, 70, "°F"), z)
    c.eq(pkg.doc["input_boolean"][f"hvac_power_{z}"]["initial"], True, z + " switch on")

scr = pkg.script("hvac_targets_reset")


def vars_for(offgrid, reason):
    w = World({"binary_sensor.offgrid_active": "on" if offgrid else "off"})
    v = {"reason": reason}
    for k, t in scr["variables"].items():
        v[k] = w.value(t, variables=v) if isinstance(t, str) else t
    return w, v


w, v = vars_for(False, "occupied")
c.eq(len(v["switches_on"]), 6, "on-grid: all six on")
c.eq(v["switches_off"], [], "on-grid: none off")
log = scr["sequence"][-1]["data"]
c.eq(w.render(log["rule"], variables=v), "reset_occupied", "rule slug")
w, v = vars_for(True, "startup")
c.eq(len(v["switches_on"]), 4, "off-grid: house zones on")
c.eq(v["switches_off"], ["input_boolean.hvac_power_a_frame", "input_boolean.hvac_power_basement"], "aux off")
c.eq(w.render(log["rule"], variables=v), "reset_startup", "startup slug")
c.true("off-grid" in w.render(log["why"], variables=v), "why mentions off-grid")

a = pkg.automation("hvac_targets_reset_on_occupied")
c.eq((a["triggers"][0]["from"], a["triggers"][0]["to"]), ("off", "on"), "vacant -> occupied only")
g = pkg.automation("hvac_targets_grid_return")
c.eq((g["triggers"][0]["from"], g["triggers"][0]["to"]), ("on", "off"), "grid return trigger")
c.eq(g["conditions"][0]["entity_id"], "input_boolean.house_awake", "while occupied")
c.done()

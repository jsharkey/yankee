"""hvac_watchdog.yaml: mode mapping and availability.  python3 -I test_hvac_watchdog.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Package, World, Checker, This, native, truthy  # noqa: E402

c = Checker("hvac_watchdog")
pkg = Package("hvac_watchdog.yaml")
zones = ["upstairs_loft", "downstairs_kitchen", "a_frame", "basement"]
for z in zones:
    e = pkg.entity(f"hvac_watchdog_{z}_mismatch")
    c.eq(e["delay_on"], "00:05:00", "5 min")
    this = This(entity_id=f"binary_sensor.hvac_watchdog_{z}_mismatch")
    for ir, uart, want in (("heat", "heat", False), ("heat", "cool", True), ("heat_cool", "auto", False),
                           ("off", "off", False), ("off", "heat", True), ("fan_only", "dry", True)):
        w = World({f"climate.{z}_heat_pump_ir": ir, f"climate.{z}_heat_pump_uart": uart})
        c.eq(truthy(w.render(e["state"], this=this)), want, f"{z} {ir}/{uart}")
        c.eq(native(w.render(e["availability"], this=this)), True)
    w = World({f"climate.{z}_heat_pump_ir": "heat", f"climate.{z}_heat_pump_uart": "unavailable"})
    c.eq(native(w.render(e["availability"], this=this)), False, "skip while unavailable")
    w = World({f"climate.{z}_heat_pump_ir": "heat_cool", f"climate.{z}_heat_pump_uart": "heat"})
    c.eq(w.attributes(e, this=this), {"ir": "auto", "uart": "heat"})
# read only: nothing in the package writes to a UART entity
txt = open(pkg.path).read()
for line in txt.splitlines():
    if "_uart" in line and ("entity_id:" in line and "climate." in line):
        raise AssertionError("UART entity used as a target: " + line)
c.true("climate.set" not in txt, "never commands a unit")
c.done()

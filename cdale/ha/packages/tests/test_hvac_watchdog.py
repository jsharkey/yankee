"""hvac_watchdog.yaml: mode mapping and availability.  python3 -I test_hvac_watchdog.py"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
import datetime as dt
from harness import Package, World, Checker, This, native, truthy, repeat_hours  # noqa: E402

c = Checker("hvac_watchdog")
pkg = Package("hvac_watchdog.yaml")
zones = ["upstairs_loft", "downstairs_kitchen", "a_frame", "basement"]
xye_zones = ["upstairs_bedrooms", "downstairs_bedrooms"]
PAIRS = (("heat", "heat", False), ("heat", "cool", True), ("heat_cool", "auto", False),
         ("off", "off", False), ("off", "heat", True), ("fan_only", "dry", True))
for z in zones:
    e = pkg.entity(f"hvac_watchdog_{z}_mismatch")
    c.eq(e["delay_on"], "00:05:00", "5 min")
    this = This(entity_id=f"binary_sensor.hvac_watchdog_{z}_mismatch")
    for ir, uart, want in PAIRS:
        w = World({f"climate.{z}_heat_pump_ir": ir, f"climate.{z}_heat_pump_uart": uart})
        c.eq(truthy(w.render(e["state"], this=this)), want, f"{z} {ir}/{uart}")
        c.eq(native(w.render(e["availability"], this=this)), True)
    w = World({f"climate.{z}_heat_pump_ir": "heat", f"climate.{z}_heat_pump_uart": "unavailable"})
    c.eq(native(w.render(e["availability"], this=this)), False, "skip while unavailable")
    w = World({f"climate.{z}_heat_pump_ir": "heat_cool", f"climate.{z}_heat_pump_uart": "heat"})
    c.eq(w.attributes(e, this=this), {"ir": "auto", "unit": "heat", "via": "uart"})
    # an XYE sensor of the same name must not matter for a UART zone
    w = World({f"climate.{z}_heat_pump_ir": "heat", f"climate.{z}_heat_pump_uart": "heat",
               f"sensor.{z}_heat_pump_xye_mode": "cool"})
    c.eq(truthy(w.render(e["state"], this=this)), False, f"{z}: UART only")
for z in xye_zones:
    e = pkg.entity(f"hvac_watchdog_{z}_mismatch")
    c.eq(e["delay_on"], "00:05:00", z + " 5 min")
    this = This(entity_id=f"binary_sensor.hvac_watchdog_{z}_mismatch")
    ir_e, mode_e, on_e = (f"climate.{z}_heat_pump_ir", f"sensor.{z}_heat_pump_xye_mode",
                          f"binary_sensor.{z}_heat_pump_xye_online")
    for ir, xye, want in PAIRS:
        w = World({ir_e: ir, mode_e: xye, on_e: "on"})
        c.eq(truthy(w.render(e["state"], this=this)), want, f"{z} {ir}/{xye} (XYE)")
        c.eq(native(w.render(e["availability"], this=this)), True, z + " available")
    w = World({ir_e: "heat", mode_e: "unknown 0x91", on_e: "on"})
    c.eq(truthy(w.render(e["state"], this=this)), True, z + ": an unknown XYE mode counts as a mismatch")
    for online, mode, ir in (("off", "cool", "heat"), ("unavailable", "cool", "heat"),
                             ("on", "unavailable", "heat"), ("on", "cool", "unavailable")):
        w = World({ir_e: ir, mode_e: mode, on_e: online})
        c.eq(native(w.render(e["availability"], this=this)), False, f"{z}: skip (online {online}, {mode}, {ir})")
    w = World({ir_e: "heat", mode_e: "cool", on_e: "on", f"climate.{z}_heat_pump_uart": "heat"})
    c.eq(w.attributes(e, this=this), {"ir": "heat", "unit": "cool", "via": "xye"}, z + " attrs")
zones = zones + xye_zones
# read only: nothing in the package writes to a UART entity
txt = open(pkg.path).read()
for line in txt.splitlines():
    if "_uart" in line and ("entity_id:" in line and "climate." in line):
        raise AssertionError("UART entity used as a target: " + line)
c.true("climate.set" not in txt, "never commands a unit")
# the alert, and its 2-h repeat
al = pkg.automation("hvac_watchdog_alert")
due = al["actions"][0]["variables"]["due"]
c.eq([t.get("id") for t in al["triggers"]], ["alert", "repeat"], "alert + repeat triggers")
c.eq(World().value(due, variables={"trigger": {"id": "alert", "entity_id": "binary_sensor.x"}}), ["binary_sensor.x"],
     "due: the one that turned on")
start = dt.datetime(2026, 12, 17, 3, 7, 41, tzinfo=dt.timezone.utc)
for z in zones:
    e = f"binary_sensor.hvac_watchdog_{z}_mismatch"
    c.eq([round(h) for h in repeat_hours(due, e, "on", start, {"trigger": {"id": "repeat"}})], [2, 4, 6, 8],
         f"{z} repeats every 2 h")
    c.eq(repeat_hours(due, e, "off", start, {"trigger": {"id": "repeat"}}), [], f"{z} no repeat once agreed")
seq = al["actions"][1]["repeat"]["sequence"]
e = "binary_sensor.hvac_watchdog_basement_mismatch"
w = World({e: "on"}, attrs={(e, "ir"): "heat", (e, "unit"): "off", (e, "via"): "uart"}, now=start + dt.timedelta(hours=2),
          changed={e: start})
v = {"repeat": {"item": e}, "trigger": {"id": "repeat"}}
v.update({k: w.value(t, variables=v) for k, t in seq[0]["variables"].items()})
c.eq((v["zone"], v["again"], v["hours"]), ("basement", True, 2), "repeat variables")
msg = " ".join(w.render(seq[1]["data"]["message"], variables=v).split())
c.eq(msg, "Still on after 2 h. basement: HA sent heat over IR, the unit reports off via UART (for 5 min or more).", "repeat msg")
c.eq(w.render(seq[2]["data"]["action"], variables=v), "repeat", "repeat logged")
v["again"] = False
c.true(w.render(seq[1]["data"]["message"], variables=v).startswith("basement:"), "first message")
c.eq(w.render(seq[2]["data"]["rule"], variables=v), "ir_uart_mismatch", "uart rule slug")
e = "binary_sensor.hvac_watchdog_upstairs_bedrooms_mismatch"
w = World({e: "on"}, attrs={(e, "ir"): "heat", (e, "unit"): "cool", (e, "via"): "xye"}, now=start, changed={e: start})
v = {"repeat": {"item": e}, "trigger": {"id": "alert"}}
v.update({k: w.value(t, variables=v) for k, t in seq[0]["variables"].items()})
msg = " ".join(w.render(seq[1]["data"]["message"], variables=v).split())
c.eq(msg, "upstairs bedrooms: HA sent heat over IR, the unit reports cool via XYE (for 5 min or more).", "xye msg")
c.eq(w.render(seq[2]["data"]["rule"], variables=v), "ir_xye_mismatch", "xye rule slug")
c.true("XYE mode cool" in w.render(seq[2]["data"]["why"], variables=v), "xye why")
cl = pkg.automation("hvac_watchdog_cleared")
c.eq(cl["triggers"][0]["entity_id"], al["triggers"][0]["entity_id"], "cleared watches the same six")
c.eq(len(al["triggers"][0]["entity_id"]), 6, "six zones watched")
tv = {"trigger": {"entity_id": e, "to_state": {"attributes": {"via": "xye"}}}}
c.eq(World().render(cl["actions"][0]["data"]["rule"], variables=tv), "ir_xye_agree", "xye agree slug")
c.true("XYE" in World().render(cl["actions"][0]["data"]["why"], variables=tv), "xye agree why")
c.done()

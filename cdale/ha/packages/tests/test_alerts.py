"""alerts.yaml: thresholds, availability, room naming, W/kW, the tunables and the automation templates.
python3 -I test_alerts.py"""
import datetime as dt
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Package, World, Checker, This, native, truthy  # noqa: E402

c = Checker("alerts")
pkg = Package("alerts.yaml")
TXT = open(pkg.path).read()
NAMES = ["boiler_firing", "house_cold", "battery_low", "battery_heating", "water_leak", "node_offline",
         "grid_unknown", "grid_disagree"]
ROOMS = {"sensor.temp_up_loft": "upstairs loft", "sensor.temp_down_kitchen": "kitchen",
         "sensor.temp_up_beds": "upstairs bedrooms", "sensor.temp_down_beds": "downstairs bedrooms",
         "sensor.temp_aframe": "A-frame", "sensor.temp_bsmt": "basement"}
HP = ["sensor.emporia_monitor_heat_pump_living_power", "sensor.emporia_monitor_heat_pump_bedrooms_power",
      "sensor.emporia_monitor_heat_pump_basement_power", "sensor.emporia_monitor_a_frame_power"]
EL = "sensor.emporia_monitor_water_heater_power"
BOILER, WELL, VALVE = "sensor.emporia_monitor_boiler_power", "sensor.emporia_monitor_well_power", "valve.sprinkler_main_valve"


def ent(name):
    return pkg.entity("alert_" + name)


def this(name, state="off", attributes=None):
    return This(state=state, attributes=attributes or {}, entity_id="binary_sensor.alert_" + name)


def state(w, name, th=None, trigger=None):
    e = ent(name)
    return truthy(w.render(e["state"], this=th or this(name), variables={"trigger": trigger} if trigger else None))


def avail(w, name):
    return native(w.render(ent(name)["availability"], this=this(name)))


def attrs(w, name, th=None, trigger=None):
    return w.attributes(ent(name), this=th or this(name), variables={"trigger": trigger} if trigger else None)


def rooms(temps, unit=None):
    s = dict(zip(ROOMS, [str(t) for t in temps]))
    a = {(e, "unit_of_measurement"): unit for e in ROOMS} if unit else {}
    return s, a


# ---------------------------------------------------------------- structure and tunables
for n in NAMES:
    c.true("alert_" + n in pkg.unique_ids(), f"missing alert_{n}")
for a in ("alerts_notify", "alerts_cleared", "alerts_more", "alerts_grid_change"):
    c.true(a in pkg.unique_ids(), f"missing automation {a}")
tun = World().value(pkg.entity("alert_tunables")["attributes"]["tunables"])
# every `set NAME = number` in the file agrees with the tunables attribute
consts = re.findall(r"set ([A-Z][A-Z_]+) = (\d+(?:\.\d+)?)", TXT)
c.true("ALERT_REPEAT_MIN" in dict(consts), "repeat period is a named constant")
c.true(len(consts) > 15, "constants found")
for k, v in consts:
    c.eq(tun.get(k), float(v) if "." in v else int(v), f"tunable {k}")
for k in tun:
    if k not in ("COLD_ROOMS",):
        c.true(k in TXT.split("template:")[0], f"{k} listed in the header")


def minutes(hms):
    h, m, s = (int(x) for x in hms.split(":"))
    return h * 60 + m + s / 60


DELAYS = {("boiler_firing", "delay_on"): "BOILER_FIRING_MIN", ("boiler_firing", "delay_off"): "BOILER_CLEAR_MIN",
          ("house_cold", "delay_on"): "COLD_MIN", ("house_cold", "delay_off"): "COLD_CLEAR_MIN",
          ("battery_low", "delay_on"): "SOC_LOW_MIN", ("battery_low", "delay_off"): "SOC_CLEAR_MIN",
          ("node_offline", "delay_off"): "NODE_CLEAR_MIN",
          ("grid_unknown", "delay_on"): "GRID_UNKNOWN_MIN", ("grid_unknown", "delay_off"): "GRID_UNKNOWN_CLEAR_MIN",
          ("grid_disagree", "delay_on"): "GRID_DISAGREE_MIN", ("grid_disagree", "delay_off"): "GRID_DISAGREE_CLEAR_MIN"}
for (n, k), t in DELAYS.items():
    c.eq(minutes(ent(n)[k]), tun[t], f"{n} {k}")
bh_block = pkg.block_of("alert_battery_heating")
TRIG = {t["id"]: t for t in bh_block["triggers"]}
for tid, t in (("hp", "HP_BATTERY_MIN"), ("element", "ELEMENT_BATTERY_MIN"), ("clear", "BATTERY_HEATING_CLEAR_MIN")):
    c.eq(minutes(TRIG[tid]["for"]), tun[t], f"battery_heating {tid} for")
c.eq(tun["COLD_ROOMS"], [v for v in ROOMS.values() if v != "A-frame"], "COLD_ROOMS: not the A-frame (not on the boiler)")
c.eq(World({"binary_sensor.alert_house_cold": "on", "binary_sensor.alert_node_offline": "on"})
     .value(pkg.entity("alert_tunables")["state"]), 2, "count of alerts on")
c.true("climate.set" not in TXT and "switch.turn" not in TXT and "valve." not in TXT.split("automation:")[1],
       "read only")

# ---------------------------------------------------------------- boiler_firing
for v, unit, want in (("135", None, True), ("135", "W", True), ("50", "W", False), ("60", "W", False),
                      ("0.135", "kW", True), ("0.05", "kW", False)):
    w = World({BOILER: v}, attrs={(BOILER, "unit_of_measurement"): unit} if unit else {})
    c.eq(state(w, "boiler_firing"), want, f"boiler {v} {unit}")
    c.true(avail(w, "boiler_firing"), "boiler available")
c.eq(avail(World({BOILER: "unavailable"}), "boiler_firing"), False, "boiler unavailable")
c.eq(avail(World({}), "boiler_firing"), False, "boiler missing")
s, a = rooms([45, 41.04, 44, 46, 39.5, 48])
s[BOILER] = "0.14"
a[(BOILER, "unit_of_measurement")] = "kW"
s["binary_sensor.offgrid_active"] = "on"
s["binary_sensor.offgrid_solar_window"] = "off"
w = World(s, attrs=a)
at = attrs(w, "boiler_firing")
c.eq(at["boiler_w"], 140, "boiler_w in W")
c.eq(at["coldest_room"], "kitchen", "coldest room (the A-frame at 39.5 isn't on the boiler)")
c.eq(at["coldest_f"], 41.0, "coldest °F")
c.eq(at["temps"]["kitchen"], 41.0, "temps")
c.eq(len(at["temps"]), 6, "all rooms")
w.s["sensor.temp_bsmt"] = "unavailable"
c.eq(len(attrs(w, "boiler_firing")["temps"]), 5, "unavailable room left out")
s, a = rooms([5, 5, 5, 5, 1, 3], unit="°C")
at = attrs(World(s, attrs=a), "boiler_firing")
c.eq((at["coldest_room"], at["coldest_f"]), ("basement", 37.4), "°C converted, A-frame left out")
c.eq(at["temps"]["A-frame"], 33.8, "temps still shows the A-frame")
c.eq(attrs(World({BOILER: "100"}), "boiler_firing")["coldest_f"], None, "no rooms")

# ---------------------------------------------------------------- house_cold
s, _ = rooms([45, 37.5, 44, 46, 36, 48])
w = World(s)
c.true(avail(w, "house_cold"), "rooms available")
c.true(state(w, "house_cold"), "cold")
c.eq(attrs(w, "house_cold")["names"], ["kitchen"], "names the cold rooms (not the A-frame)")
c.eq(attrs(w, "house_cold")["coldest_f"], 37.5, "coldest of the boiler rooms")
s, _ = rooms([45, 45, 44, 46, 20, 48])
c.eq(state(World(s), "house_cold"), False, "A-frame alone at 20 °F: no alert")
s, _ = rooms([45, 38, 44, 46, 38.5, 48])
c.eq(state(World(s), "house_cold"), False, "38 is not below 38")
# hysteresis: a room already cold stays cold until 39
th = this("house_cold", "on", {"names": ["kitchen"]})
c.eq(state(World(s), "house_cold", th), True, "kitchen at 38 still cold (was cold)")
c.eq(attrs(World(s), "house_cold", th)["names"], ["kitchen"], "A-frame 38.5 not newly cold")
s2, _ = rooms([45, 39, 44, 46, 38.5, 48])
c.eq(state(World(s2), "house_cold", th), False, "kitchen back to 39")
s, a = rooms([7, 3, 7, 7, 7, 7], unit="°C")   # 3 °C = 37.4 °F
c.eq(attrs(World(s, attrs=a), "house_cold")["names"], ["kitchen"], "°C rooms")
c.eq(avail(World({e: "unavailable" for e in ROOMS}), "house_cold"), False, "no room reading")
c.eq(avail(World({"sensor.temp_bsmt": "50"}), "house_cold"), True, "one room is enough")
c.eq(state(World({"sensor.temp_bsmt": "50", "sensor.temp_aframe": "unknown"}), "house_cold"), False, "unknown ignored")

# ---------------------------------------------------------------- battery_low
for off, soc, prev, want in (("on", "20", "off", True), ("on", "25", "off", False), ("on", "24.9", "off", True),
                             ("off", "10", "off", False), ("on", "28", "on", True), ("on", "30", "on", False),
                             ("off", "20", "on", False)):
    w = World({"binary_sensor.offgrid_active": off, "sensor.18kpv_battery_soc": soc})
    c.eq(state(w, "battery_low", this("battery_low", prev)), want, f"battery {off} {soc} {prev}")
    c.true(avail(w, "battery_low"), "battery available")
c.eq(avail(World({"binary_sensor.offgrid_active": "unavailable", "sensor.18kpv_battery_soc": "20"}), "battery_low"),
     False, "grid unknown")
c.eq(avail(World({"binary_sensor.offgrid_active": "on", "sensor.18kpv_battery_soc": "unknown"}), "battery_low"),
     False, "soc unknown")
c.eq(attrs(World({"binary_sensor.offgrid_active": "on", "sensor.18kpv_battery_soc": "21"}), "battery_low"),
     {"soc": 21.0, "offgrid": "on"}, "battery attributes")

# ---------------------------------------------------------------- battery_heating
def bh_world(off="on", win="off", hp=(0, 0, 0, 0), el=0, unit=None):
    s = {"binary_sensor.offgrid_active": off, "binary_sensor.offgrid_solar_window": win, EL: str(el),
         "sensor.18kpv_battery_soc": "60"}
    s.update({e: str(v) for e, v in zip(HP, hp)})
    a = {(e, "unit_of_measurement"): unit for e in HP + [EL]} if unit else {}
    return World(s, attrs=a)


def trig(w, tid):
    return truthy(w.render(TRIG[tid]["value_template"]))


for kw, label in ((None, "W"), ("kW", "kW")):
    k = 1000 if kw else 1
    w = bh_world(hp=(300 / k, 250 / k, 0, 0), unit=kw)
    c.eq((trig(w, "hp"), trig(w, "element"), trig(w, "clear")), (True, False, False), f"hp 550 W ({label})")
    w = bh_world(hp=(300 / k, 150 / k, 0, 0), unit=kw)
    c.eq((trig(w, "hp"), trig(w, "clear")), (False, True), f"hp 450 W ({label})")
    w = bh_world(el=5350 / k, unit=kw)
    c.eq((trig(w, "hp"), trig(w, "element"), trig(w, "clear")), (False, True, False), f"element ({label})")
    w = bh_world(el=900 / k, unit=kw)
    c.eq((trig(w, "element"), trig(w, "clear")), (False, True), f"element 900 W ({label})")
for off, win in (("off", "off"), ("on", "on"), ("unavailable", "off")):
    w = bh_world(off, win, hp=(2000, 0, 0, 0), el=5000)
    c.eq((trig(w, "hp"), trig(w, "element"), trig(w, "clear")), (False, False, True), f"not applicable {off}/{win}")
w = bh_world(hp=(2000, 0, 0, 0))
c.eq(state(w, "battery_heating", trigger={"id": "hp"}), True, "on by hp")
c.eq(state(w, "battery_heating", trigger={"id": "clear"}), False, "off by clear")
c.eq(state(w, "battery_heating", this("battery_heating", "on"), {"id": "start"}), True, "start: kept on")
c.eq(state(w, "battery_heating", this("battery_heating", "off"), {"id": "start"}), False, "start: not turned on")
c.eq(state(bh_world(), "battery_heating", this("battery_heating", "on"), {"id": "start"}), False, "start: cleared")
at = attrs(bh_world(hp=(0.3, 0.25, 0, 0.1), el=0, unit="kW"), "battery_heating", trigger={"id": "hp"})
c.eq((at["hp_w"], at["element_w"], at["cause"], at["soc"]), (650, 0, "hp", 60.0), "battery_heating attributes")

# ---------------------------------------------------------------- water_leak
BUSY = "binary_sensor.well_pump_busy"
busy = pkg.entity("well_pump_busy")
c.eq(minutes(busy["delay_off"]), tun["LEAK_REST_MIN"], "well_pump_busy delay_off")
LT = {t["id"]: t for t in pkg.block_of("alert_water_leak")["triggers"]}
c.eq((minutes(LT["cycling"]["for"]), minutes(LT["nonstop"]["for"])), (tun["LEAK_MIN"], tun["WELL_NONSTOP_MIN"]), "leak delays")
c.eq([(LT[k]["entity_id"], LT[k]["to"]) for k in ("cycling", "clear")], [(BUSY, "on"), (BUSY, "off")], "on and off by busy")
c.eq(LT["nonstop"]["value_template"], busy["state"], "nonstop: the same pump test as busy")
c.eq(ent("water_leak")["device_class"], "problem", "a problem sensor")
for v, unit, valve, want in (("2500", None, "closed", True), ("0", None, "closed", False), ("2500", None, "open", False),
                             ("2500", None, "opening", False), ("2.5", "kW", "closed", True), ("2500", None, "unavailable", True)):
    w = World({WELL: v, VALVE: valve}, attrs={(WELL, "unit_of_measurement"): unit} if unit else {})
    c.eq(truthy(w.render(busy["state"])), want, f"busy {v}{unit or ''} valve {valve}")
for v, want in (("0", True), ("unavailable", False)):
    c.eq(native(World({WELL: v}).render(busy["availability"])), want, f"busy availability {v}")
t0 = dt.datetime(2026, 12, 15, 9, 0, tzinfo=dt.timezone.utc)
w = World({WELL: "2500", BUSY: "on", VALVE: "closed"}, changed={BUSY: t0}, now=t0 + dt.timedelta(hours=3))
for tid, on, since in (("cycling", True, t0.isoformat()), ("nonstop", True, (t0 + dt.timedelta(hours=2.5)).isoformat()),
                       ("clear", False, None)):
    c.eq(state(w, "water_leak", trigger={"id": tid}), on, f"leak on {tid}")
    c.eq(attrs(w, "water_leak", trigger={"id": tid}), {"cause": tid, "since": since, "well_w": 2500, "valve": "closed", "own_alert": True},
         f"leak attributes {tid}")


def leak_on_after(rests, run_s=60, valve="closed"):
    """Replay pump runs of run_s seconds, separated by `rests` (min), through the two templates and their
    delays, in 5-s steps. Returns the minutes until alert_water_leak turns on, or None."""
    rest_s, leak_s = minutes(busy["delay_off"]) * 60, minutes(LT["cycling"]["for"]) * 60
    stop_s = minutes(LT["nonstop"]["for"]) * 60
    power = []
    for r in list(rests) + [60]:
        power += [2500] * (run_s // 5) + [0] * round(r * 12)
    raw = {p: truthy(World({WELL: str(p), VALVE: valve}).render(busy["state"])) for p in (0, 2500)}
    since = last = run = None
    for i, p in enumerate(power):
        t = i * 5
        run = (t if run is None else run) if raw[p] else None
        if raw[p]:
            last, since = t, t if since is None else since
        elif since is not None and t - last >= rest_s:
            since = None
        if (since is not None and t - since >= leak_s) or (run is not None and t - run >= stop_s):
            return t / 60
    return None


# a real toilet leak: the pump's rests (min) between its ~1 min runs
LEAK = [5.4, 1.8, 1.9, 2.6, 4.4, 3.2, 3.9, 3.3, 2.9, 4.4, 5.3, 2.5, 5.8, 6.0, 5.9, 5.7, 4.7, 5.3, 3.6, 5.1, 4.8, 4.3,
        5.8, 2.9, 5.0, 5.9, 6.0, 5.9, 4.6, 4.6, 6.0, 6.0, 6.0, 4.7, 2.5, 4.3, 6.0, 3.1, 2.5, 2.5, 5.6, 6.0, 3.6, 2.2]
c.eq(leak_on_after(LEAK), 180, "the leak alerts at 3 h")
c.eq(leak_on_after(LEAK, valve="open"), None, "not while the sprinklers run")
c.eq(leak_on_after(LEAK[:20]), None, "a leak fixed after ~1.5 h: no alert")
c.eq(leak_on_after(LEAK[:22] + [11] + LEAK[22:]), None, "one 11-min rest starts the count again")
c.eq(leak_on_after([8] * 9), None, "busy use, 80 min without a 10-min rest")
c.eq(leak_on_after([4, 3, 19, 6, 28, 9, 12, 5, 36] * 6), None, "a busy day, with longer rests")
c.eq(leak_on_after([9] * 30), 180, "a slower leak, every 10 min")
c.eq(leak_on_after([], run_s=4 * 3600), 30, "a pump that never stops")
c.eq(leak_on_after([], run_s=25 * 60), None, "one 25-min run")
c.eq(leak_on_after([30] * 30), None, "pump every half hour")

# the panels and the Andon
pn = pkg.automation("alerts_water_leak_panel")
act, LEAK_E = pn["actions"][0], "binary_sensor.alert_water_leak"
c.eq((act["action"], act["data"]["data"]["tag"]), ("script.panel_notify", "alert_water_leak"), "panel, one tag")
c.eq(sorted(t["id"] for t in pn["triggers"]), ["awake", "clear", "leak"], "panel triggers")
for tid, leak, awake, cause, sent, frag, col in (
        ("leak", "on", "on", "nonstop", True, "30 min without stopping", "red"), ("leak", "on", "on", "cycling", True, "toilet", "red"),
        ("leak", "on", None, "cycling", True, "toilet", "red"), ("leak", "on", "off", "cycling", False, None, None),
        ("awake", "on", "on", "cycling", True, "toilet", "red"), ("awake", "off", "on", "clear", False, None, None),
        ("clear", "off", "off", "clear", True, "clear_notification", "")):
    w = World({LEAK_E: leak, **({"input_boolean.house_awake": awake} if awake else {})}, attrs={(LEAK_E, "cause"): cause})
    v = {"trigger": {"id": tid}}
    c.eq(truthy(w.render(pn["conditions"][0]["value_template"], variables=v)), sent, f"panel {tid} leak {leak} awake {awake}")
    if sent:
        m = w.render(act["data"]["message"], variables=v)
        c.true(m == frag if tid == "clear" else frag in m, f"panel message {m!r}")
        c.eq(w.render(act["data"]["andon"], variables=v), col, "andon")

# ---------------------------------------------------------------- node_offline
now = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)
NODES = ["climate.upstairs_loft_heat_pump_ir", "climate.downstairs_kitchen_heat_pump_ir",
         "climate.upstairs_bedrooms_heat_pump_ir", "climate.downstairs_bedrooms_heat_pump_ir",
         "climate.a_frame_heat_pump_ir", "climate.basement_heat_pump_ir", "switch.water_heater",
         "sensor.18kpv_battery_soc", BOILER]
s = {e: "heat" for e in NODES[:6]}
s.update({"switch.water_heater": "on", "sensor.18kpv_battery_soc": "80", BOILER: "0"})
ch = {e: now - dt.timedelta(hours=5) for e in NODES}
w = World(s, now=now, changed=ch)
c.eq(state(w, "node_offline"), False, "all online")
w.s["climate.a_frame_heat_pump_ir"] = "unavailable"
w.changed["climate.a_frame_heat_pump_ir"] = now - dt.timedelta(minutes=29)
c.eq(state(w, "node_offline"), False, "29 min is not 30")
w.changed["climate.a_frame_heat_pump_ir"] = now - dt.timedelta(minutes=30)
c.eq(state(w, "node_offline"), True, "30 min")
w.s["switch.water_heater"] = "unavailable"
w.s[BOILER] = "unknown"
at = attrs(w, "node_offline")
c.eq(at["names"], ["A-frame heat pump", "water heater switch", "Emporia monitor (boiler circuit)"], "names them")
c.eq(at["entities"], ["climate.a_frame_heat_pump_ir", "switch.water_heater", BOILER], "entities")
w.s["climate.a_frame_heat_pump_ir"] = "off"
w.changed["climate.a_frame_heat_pump_ir"] = now
c.eq(attrs(w, "node_offline")["names"], ["water heater switch", "Emporia monitor (boiler circuit)"], "back online")

# ---------------------------------------------------------------- the automations render
notify = pkg.automation("alerts_notify")
DUE = notify["actions"][0]["variables"]["due"]
SEQ = notify["actions"][1]["repeat"]["sequence"]
nv = SEQ[0]["variables"]
c.eq(sorted(notify["triggers"][0]["entity_id"]), sorted("binary_sensor.alert_" + n for n in NAMES), "notify triggers")
c.eq((notify["triggers"][1]["trigger"], notify["triggers"][1]["minutes"]), ("time_pattern", "/10"), "repeat tick")
for n in NAMES:
    c.true("binary_sensor.alert_" + n in DUE, f"{n} repeats")
c.eq(sorted(pkg.automation("alerts_cleared")["triggers"][0]["entity_id"]), sorted(notify["triggers"][0]["entity_id"]),
     "cleared triggers")
EX = {
    "boiler_firing": {"boiler_w": 135, "coldest_room": "kitchen", "coldest_f": 40.2, "temps": {"kitchen": 40.2}},
    "house_cold": {"names": ["kitchen", "A-frame"], "temps": {"kitchen": 37.5, "A-frame": 36.0, "basement": 45.0},
                   "coldest_f": 36.0},
    "battery_low": {"soc": 22.0, "offgrid": "on"},
    "battery_heating": {"hp_w": 900, "element_w": 0, "cause": "hp", "soc": 55.0},
    "water_leak": {"cause": "cycling", "since": "2026-12-15T08:54:00+00:00", "well_w": 0, "valve": "closed"},
    "node_offline": {"names": ["A-frame heat pump", "water heater switch"]},
    "grid_unknown": {"missing": ["the 18kPV inverter", "the Emporia grid CTs"]},
    "grid_disagree": {"grid_hz": 0.0, "eps_w": 2400.0, "emporia_w": 1.2},
}
WANT = {"boiler_firing": ["135 W", "kitchen 40.2 °F", "off-grid, solar window closed"],
        "house_cold": ["kitchen 37.5 °F, A-frame 36.0 °F.", "propane"],
        "battery_low": ["22.0 %", "15 %"], "battery_heating": ["heat pumps draw 900 W", "SOC 55.0 %"],
        "water_leak": ["cycling for 3 h without", "valve closed", "toilet"],
        "node_offline": ["A-frame heat pump, water heater switch"],
        "grid_unknown": ["the 18kPV inverter or the Emporia grid CTs", "water heater is off"],
        "grid_disagree": ["0.0 Hz, EPS 2400.0 W", "1.2 W on the mains", "fuse or breaker"]}
for n, at in EX.items():
    eid = "binary_sensor.alert_" + n
    w = World({eid: "on", "binary_sensor.offgrid_active": "on", "binary_sensor.offgrid_solar_window": "off"},
              attrs={(eid, k): v for k, v in at.items()})
    tr = {"entity_id": eid, "id": "alert"}
    c.eq(w.value(DUE, variables={"trigger": tr}), [eid], "due: the alert that turned on")
    name = w.render(nv["name"], variables={"alert": eid})
    c.eq(name, n, "name")
    v = {"trigger": tr, "alert": eid, "name": name, "again": False, "hours": 0}
    title, msg, extra = (w.render(nv[k], variables=v) for k in ("title", "message", "extra"))
    c.true(title and title != n, f"{n} title")
    for frag in WANT[n]:
        c.true(frag in msg, f"{n} message has {frag!r}: {msg!r}")
    c.true("{" not in msg and "None" not in msg, f"{n} message clean: {msg!r}")
    c.true(isinstance(native(extra), dict), f"{n} extra is a dict")
    log = SEQ[2]["data"]
    c.eq(w.render(log["rule"], variables=v), "alert_" + n, "log rule")
    c.eq(w.render(log["action"], variables=v), "alert", "log action")
    c.eq(log["controller"], "alert", "controller")
    w.render(log["to"], variables=v)
    for out in (SEQ[1]["data"]["message"], log["why"]):
        one = w.render(out, variables=dict(v, message=msg))
        c.true("\n" not in one and "  " not in one, f"{n}: one line: {one!r}")
    c.eq(SEQ[1]["action"], "notify.pushover", "pushover")
    # the repeat says so
    v2 = dict(v, again=True, hours=4, message=msg)
    c.true(w.render(SEQ[1]["data"]["message"], variables=v2).startswith("Still on after 4 h. "), f"{n} repeat message")
    c.true(w.render(SEQ[1]["data"]["title"], variables=v2).endswith("(still on)"), f"{n} repeat title")
    c.eq(w.render(log["action"], variables=v2), "repeat", "repeat log action")
w = World({"binary_sensor.alert_battery_heating": "on"},
          attrs={("binary_sensor.alert_battery_heating", k): v for k, v in
                 {"hp_w": 0, "element_w": 5300, "cause": "element", "soc": 40.0}.items()})
msg = w.render(nv["message"], variables={"alert": "binary_sensor.alert_battery_heating", "name": "battery_heating"})

LE = "binary_sensor.alert_water_leak"
leak = " ".join(World({LE: "on"}, attrs={(LE, "cause"): "nonstop", (LE, "valve"): "closed"})
                .render(nv["message"], variables={"alert": LE, "name": "water_leak"}).split())
c.eq(leak, "The well pump ran 30 min without stopping, with the sprinkler valve closed. Check for a burst pipe, "
           "a hose or a tap left on.", "nonstop message")

# the 2-h repeat: due at each whole 2 h on, in exactly one 10-min tick, from any start minute
t0 = dt.datetime(2026, 12, 17, 3, 7, 41, tzinfo=dt.timezone.utc)   # the alert turned on
for start in (t0, t0.replace(minute=0, second=0), t0.replace(minute=9, second=59)):
    hits = []
    tick = start.replace(minute=start.minute - start.minute % 10, second=0) + dt.timedelta(minutes=10)
    while tick < start + dt.timedelta(hours=9):
        for jitter in (dt.timedelta(milliseconds=3),):   # time_pattern fires just after the mark
            w = World({"binary_sensor.alert_house_cold": "on", "binary_sensor.alert_water_leak": "off"},
                      now=tick + jitter, changed={"binary_sensor.alert_house_cold": start,
                                                  "binary_sensor.alert_water_leak": start})
            if w.value(DUE, variables={"trigger": {"id": "repeat"}}):
                hits.append((tick - start).total_seconds() / 3600)
        tick += dt.timedelta(minutes=10)
    c.eq([round(h) for h in hits], [2, 4, 6, 8], f"repeats at 2, 4, 6, 8 h (start {start.time()})")
    c.true(all(2 * round(h) <= 2 * h < 2 * round(h) + 1 / 3 for h in hits), f"within 10 min of each mark: {hits}")
w = World({"binary_sensor.alert_house_cold": "on"}, now=t0 + dt.timedelta(hours=4),
          changed={"binary_sensor.alert_house_cold": t0})
c.eq(w.value(nv["hours"], variables={"alert": "binary_sensor.alert_house_cold"}), 4, "hours on")

# grid_unknown: neither the inverter nor the Emporia
HZ, EPS = "sensor.18kpv_grid_frequency", "sensor.18kpv_eps_power"
PA, PB = "sensor.emporia_monitor_phase_a_power", "sensor.emporia_monitor_phase_b_power"
for st, want, missing in (({HZ: "60", EPS: "0", PA: "1", PB: "0"}, False, []),
                          ({HZ: "unavailable", EPS: "0", PA: "1", PB: "0"}, False, ["the 18kPV inverter"]),
                          ({HZ: "60", EPS: "0"}, False, ["the Emporia grid CTs"]),
                          ({HZ: "60", EPS: "unknown", PA: "unavailable", PB: "unavailable"}, True,
                           ["the 18kPV inverter", "the Emporia grid CTs"]),
                          ({}, True, ["the 18kPV inverter", "the Emporia grid CTs"])):
    w = World(st)
    c.eq(state(w, "grid_unknown"), want, f"grid_unknown {st}")
    c.eq(attrs(w, "grid_unknown")["missing"], missing, f"missing {st}")
# grid_disagree: the inverter off-grid while the mains carry current
for hz, eps, a, b, unit, want in (("0", "2400", "1.1", "0", None, True),       # fuse tripped: EV display on the mains
                                  ("60", "2400", "0.4", "0", None, True),
                                  ("0", "2400", "0", "0", None, False),       # a real outage
                                  ("0", "2400", "0.1", "0.15", None, False),  # noise
                                  ("0", "2400", "0.0011", "0", "kW", True),
                                  ("60", "0", "800", "-200", None, False)):   # on-grid, both agree
    w = World({HZ: hz, EPS: eps, PA: a, PB: b}, attrs={(PA, "unit_of_measurement"): unit} if unit else {})
    c.true(avail(w, "grid_disagree"), "grid_disagree available")
    c.eq(state(w, "grid_disagree"), want, f"grid_disagree at {hz} Hz, EPS {eps}, CTs {a} + {b} {unit or 'W'}")
w = World({HZ: "0", EPS: "2400", PA: "1.1", PB: "-0.2"})
c.eq(attrs(w, "grid_disagree")["emporia_w"], 1.3, "emporia_w")
for st in ({HZ: "0", EPS: "2400"}, {HZ: "unavailable", EPS: "2400", PA: "1"}):
    c.eq(avail(World(st), "grid_disagree"), False, f"grid_disagree needs both: {st}")
core = open(os.path.join(os.path.dirname(pkg.path), "offgrid_core.yaml")).read()
c.true("set EMPORIA_GRID_MIN_W = 0.3" in core and tun["EMPORIA_GRID_MIN_W"] == 0.3, "same threshold as the gate")
c.true("element draws 5300 W" in msg, msg)

# cleared
cl = pkg.automation("alerts_cleared")["actions"][0]["data"]
tr = {"entity_id": "binary_sensor.alert_water_leak",
      "from_state": This("on", last_changed=now - dt.timedelta(minutes=42)), "to_state": This("off", last_changed=now)}
c.eq(World().render(cl["rule"], variables={"trigger": tr}), "alert_water_leak", "cleared rule")
c.eq(cl["action"], "cleared", "cleared action")
c.true("ended after 42 min" in World().render(cl["why"], variables={"trigger": tr}), "cleared why")

# a room joins an episode
more = pkg.automation("alerts_more")
tr = {"entity_id": "binary_sensor.alert_house_cold",
      "from_state": This("on", {"names": ["kitchen"]}), "to_state": This("on", {"names": ["kitchen", "basement"]})}
c.eq(truthy(World().render(more["conditions"][0]["value_template"], variables={"trigger": tr})), True, "room added")
mv = more["actions"][0]["variables"]
v = {"trigger": tr, "name": World().render(mv["name"], variables={"trigger": tr})}
v["added"] = World().value(mv["added"], variables=v)
c.eq(v["added"], ["basement"], "added")
c.eq(World().render(mv["message"], variables=v),
     "Now also below 38 °F: basement (all: kitchen, basement).", "more message")
for f, t in ((["kitchen", "basement"], ["kitchen"]), (["kitchen"], ["kitchen"])):
    tr2 = dict(tr, from_state=This("on", {"names": f}), to_state=This("on", {"names": t}))
    c.eq(truthy(World().render(more["conditions"][0]["value_template"], variables={"trigger": tr2})), False,
         "no follow-up when a room leaves")
tr2 = dict(tr, from_state=This("off", {"names": []}))
c.eq(truthy(World().render(more["conditions"][0]["value_template"], variables={"trigger": tr2})), False,
     "no follow-up when the episode starts (alerts_notify does that)")

# grid change
g = pkg.automation("alerts_grid_change")
c.eq(sorted((t["from"], t["to"]) for t in g["triggers"]), [("off", "on"), ("on", "off")], "grid triggers")
gv = g["actions"][0]["variables"]
for tid, soc, frag in (("grid_lost", "87.0", "Grid lost"), ("grid_back", "unavailable", "Grid back")):
    tr = {"id": tid, "from_state": This("off"), "to_state": This("on")}
    G = "binary_sensor.offgrid_active"
    ga = {"source": "inverter", "grid_hz": 0.0, "grid_v": 0.4, "emporia_w": 0.0}
    if tid == "grid_back":
        ga = {"source": "emporia", "grid_hz": None, "grid_v": None, "emporia_w": 812.4}
    w = World({"sensor.18kpv_battery_soc": soc, G: "on"}, attrs={(G, k): x for k, x in ga.items()})
    sv = w.value(gv["soc"], variables={"trigger": tr})
    grid = w.value(gv["grid"], variables={"trigger": tr})
    c.eq(grid, ga, "grid readings from the gate's attributes")
    msg = w.render(gv["message"], variables={"trigger": tr, "soc": sv, "grid": grid})
    c.true(msg.startswith(frag), msg)
    c.true(("87.0 %" in msg) if soc != "unavailable" else ("battery unknown" in msg), msg)
    want = (["Inverter grid 0.0 Hz, 0.4 V", "Emporia grid CTs 0.0 W (gate from inverter)"]
            if tid == "grid_lost" else ["Inverter grid n/a, n/a", "Emporia grid CTs 812.4 W (gate from emporia)"])
    one = " ".join(msg.split())
    for f in want:
        c.true(f in one, f"grid message has {f!r}: {one!r}")
    c.true("None" not in msg, msg)
c.eq(g["actions"][2]["data"]["rule"], "alert_grid_change", "grid rule")
c.done()

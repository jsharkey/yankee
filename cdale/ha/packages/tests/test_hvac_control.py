"""Tests for hvac_control.yaml: walk the per-area desired-state sensors through time.

python3 -I cdale/ha/packages/tests/test_hvac_control.py
"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Checker, Package, World, native  # noqa: E402

UTC = dt.timezone.utc
pkg = Package("hvac_control.yaml")
c = Checker("hvac_control")

ROOMS = {"upstairs_loft": "sensor.temp_up_loft", "downstairs_kitchen": "sensor.temp_down_kitchen",
         "upstairs_bedrooms": "sensor.temp_up_beds", "downstairs_bedrooms": "sensor.temp_down_beds",
         "a_frame": "sensor.temp_aframe", "basement": "sensor.temp_bsmt"}
LIVING = "sensor.emporia_monitor_heat_pump_living_power"
BEDS = "sensor.emporia_monitor_heat_pump_bedrooms_power"


def blocks():
    out = {}
    for block in pkg.doc["template"]:
        for e in block.get("sensor", []):
            out[e["unique_id"]] = (block, e)
    return out


B = blocks()


class Sim:
    """A world plus the four desired sensors, ticked like HA would."""

    def __init__(self, offgrid=False, occ=True, window=False, temp=70.0, t0=None):
        self.w = World()
        self.w.now = t0 or dt.datetime(2026, 12, 15, 12, 0, tzinfo=UTC)  # slot index even
        s = self.w.set
        s("binary_sensor.offgrid_active", "on" if offgrid else "off")
        s("input_boolean.house_awake", "on" if occ else "off")
        s("binary_sensor.offgrid_solar_window", "on" if window else "off")
        s("binary_sensor.offgrid_load_shed_aux_heat_pumps", "off")
        s("input_number.offgrid_hot_water_share", "30")
        s("sensor.offgrid_spare_power", "0", unit_of_measurement="W")
        s(LIVING, "0", unit_of_measurement="W")
        s(BEDS, "0", unit_of_measurement="W")
        s("binary_sensor.heat_pump_living_defrost", "off")
        s("binary_sensor.heat_pump_bedrooms_defrost", "off")
        for z, r in ROOMS.items():
            s(r, str(temp), unit_of_measurement="°F")
            s(f"input_number.hvac_target_{z}", "70")
            s(f"input_boolean.hvac_power_{z}", "on")

    def tick(self, area, trig="tick"):
        block, ent = B[f"hvac_{area}_desired"]
        acts = block["action"]
        v = {"trigger": {"id": trig}}
        for step in acts:
            for name, tpl in step["variables"].items():
                v[name] = self.w.value(tpl, variables=v) if isinstance(tpl, str) else tpl
        d = v["d"]
        assert isinstance(d, dict), d
        state = self.w.value(ent["state"], variables=v)
        attrs = self.w.attributes(ent, variables=v)
        eid = f"sensor.hvac_{area}_desired"
        self.w.set(eid, state)
        for k in list(self.w.a):
            if k[0] == eid:
                del self.w.a[k]
        for k, val in attrs.items():
            self.w.a[(eid, k)] = val
        return state, attrs

    def run(self, area, minutes, step=1):
        out = None
        for _ in range(int(minutes / step)):
            self.w.now += dt.timedelta(minutes=step)
            out = self.tick(area)
        return out

    def rooms(self, area_zones, temp):
        for z in area_zones:
            self.w.set(ROOMS[z], str(temp))


FAM = ["upstairs_loft", "downstairs_kitchen"]
BED = ["upstairs_bedrooms", "downstairs_bedrooms"]

# ---------------------------------------------------------------- tunables
blk, ent = B["hvac_tunables"]
tun = World().value(ent["attributes"]["tunables"], variables={"k": blk["action"][0]["variables"]["k"]})
c.eq(tun["ladder_up_margin_w"], 700, "tunables dict")
c.eq(tun["switch_gap_min"], 120, "tunables gap")
c.eq(len(tun), 33, "tunables count")
c.eq(tun["ladder_rungs"][4], [3, 1], "rung table is data")

# ---------------------------------------------------------------- on-grid occupied
sim = Sim(temp=67.0)  # mean room-T = -3 < -2 -> heat
st, a = sim.tick("family", "start")
c.eq(st, "heat", "og occ cold -> heat")
c.eq(a["rule"], "ongrid_occupied_heat", "rule")
c.eq(a["zones"]["upstairs_loft"], {"hvac_mode": "heat", "setpoint": 68.0, "cap": None, "rule": "ongrid_occupied_heat", "lift": None}, "loft T-2")
c.eq(a["since"], sim.w.now.isoformat(), "since = start")
c.eq(a["rung"], 0, "rung 0 on-grid")
# per-zone T
sim.w.set("input_number.hvac_target_downstairs_kitchen", "72")
st, a = sim.tick("family", "input")
c.eq(a["zones"]["downstairs_kitchen"]["setpoint"], 70.0, "kitchen T=72 -> 70")
c.eq(a["zones"]["upstairs_loft"]["setpoint"], 68.0, "loft unchanged")
# mean of room - T: kitchen 67-72=-5, loft 67-70=-3 -> -4
c.near(a["mean"], -4.0, 0.01, "mean room-T")
sim.w.set("input_number.hvac_target_downstairs_kitchen", "70")

# Dead band keeps heat
sim.rooms(FAM, 72.0)
st, a = sim.run("family", 5)
c.eq(st, "heat", "dead band stays heat")
c.eq(a["pending"], None, "no pending in dead band")

# Cool trigger (room-T > 4): needs 30 min held AND 2 h since start
sim.rooms(FAM, 74.5)
st, a = sim.run("family", 1)
c.eq(a["pending"]["to"], "cool", "cool pending")
st, a = sim.run("family", 40)
c.eq(st, "heat", "held 41 min but only ~47 min since start: still heat")
sim.rooms(FAM, 72.0)  # trigger released: pending clears
st, a = sim.run("family", 1)
c.eq(a["pending"], None, "pending cleared when trigger releases")
sim.run("family", 80)  # now > 2 h since start
sim.rooms(FAM, 74.5)
st, a = sim.run("family", 30)
c.eq(st, "heat", "29 min held (first tick starts the hold): heat")
st, a = sim.run("family", 1)
c.eq(st, "cool", "30 min held + 2 h: cool")
c.eq(a["zones"]["upstairs_loft"]["setpoint"], 74.0, "cool T+4")
c.eq(a["since"], sim.w.now.isoformat(), "since updated at the switch")
switched = sim.w.now
# Immediately back: heat trigger held 30 min but < 2 h since switch
sim.rooms(FAM, 67.0)
st, a = sim.run("family", 60)
c.eq(st, "cool", "2 h gap holds cool")
st, a = sim.run("family", 61)
c.eq(st, "heat", "after 2 h (and held 30 min) back to heat")

# Zone switch off: excluded from the mean and sent off
sim = Sim(temp=69.0)
sim.w.set(ROOMS["upstairs_loft"], "60")  # would drag the mean below the trigger
sim.w.set("input_boolean.hvac_power_upstairs_loft", "off")
sim.w.set("sensor.temp_outdoor", "80")  # outdoors warmer -> starting cool
sim.w.set("sensor.temp_avg", "70")
st, a = sim.tick("family", "start")
c.eq(a["zones"]["upstairs_loft"], {"hvac_mode": "off", "setpoint": None, "cap": None, "rule": "zone_off", "lift": None}, "zone off")
c.near(a["mean"], -1.0, 0.01, "mean excludes the off zone")
c.eq(a["mode"], "cool", "starting mode from outdoor > indoor -> cool")
c.eq(a["rule"], "starting_mode", "starting_mode rule")
c.eq(a["zones"]["downstairs_kitchen"]["hvac_mode"], "cool", "kitchen cool")
st, a = sim.run("family", 1)
c.eq(a["rule"], "ongrid_occupied_cool", "steady rule after the start")
# Both zones off -> area off
sim.w.set("input_boolean.hvac_power_downstairs_kitchen", "off")
st, a = sim.tick("family", "input")
c.eq(st, "off", "both zones off -> area off")
c.eq(a["mode"], "cool", "mode remembered")

# Starting mode fallbacks
sim = Sim(temp=70.0)
sim.w.set("sensor.temp_outdoor", "80")
sim.w.set("sensor.temp_avg", "70")
st, a = sim.tick("bedrooms", "start")
c.eq(a["mode"], "cool", "compare outdoor > indoor -> cool")
sim.w.set("sensor.temp_outdoor", "unknown")
st, a = sim.tick("bedrooms", "start")
c.eq(a["mode"], "heat", "no readings -> heat")
# Outside the dead band, the trigger wins over the starting rule
sim = Sim(temp=75.0)
st, a = sim.tick("bedrooms", "start")
c.eq(a["mode"], "cool", "fresh + above T+4 -> cool despite no readings (heat)")
c.eq(a["rule"], "ongrid_occupied_cool", "entered by trigger")

# Start fresh: ignore the previous state
sim = Sim(temp=72.0)
st, a = sim.tick("family", "start")
sim.w.a[("sensor.hvac_family_desired", "mode")] = "cool"
sim.w.a[("sensor.hvac_family_desired", "rung")] = 5
sim.w.a[("sensor.hvac_family_desired", "since")] = "2020-01-01T00:00:00+00:00"
sim.w.now += dt.timedelta(minutes=3)
st, a = sim.tick("family", "start")
c.eq(a["mode"], "heat", "start: starting mode, not the restored cool")
c.eq(a["since"], sim.w.now.isoformat(), "start: since = now")
c.eq(a["rung"], 0, "start: rung 0")
# ...but a normal tick does use it
sim.w.a[("sensor.hvac_family_desired", "mode")] = "cool"
st, a = sim.tick("family")
c.eq(a["mode"], "cool", "tick keeps the remembered mode")

# Inputs missing: hold, send nothing new
sim = Sim(temp=70.0)
sim.w.set("binary_sensor.offgrid_active", "unavailable")
st, a = sim.tick("family", "start")
c.eq(a["zones"], {}, "fresh + unknown grid: no zones")
c.eq(a["rule"], "inputs_missing", "inputs_missing")

# ---------------------------------------------------------------- on-grid vacant
sim = Sim(occ=False, temp=75.0)
sim.w.set("sensor.temp_outdoor", "80")
sim.w.set("sensor.temp_avg", "70")
st, a = sim.tick("family", "start")
c.eq(st, "heat", "vacant: always heat, even warm and outdoors warmer")
c.eq(a["zones"]["upstairs_loft"]["setpoint"], 55, "vacant 55")
c.eq(a["rule"], "vacant_heat", "vacant_heat")
# remembered cool -> heat at once when going vacant
sim = Sim(temp=75.0)
st, a = sim.tick("family", "start")
c.eq(a["mode"], "cool", "occupied warm -> cool")
sim.w.now += dt.timedelta(minutes=1)
sim.w.set("input_boolean.house_awake", "off")
st, a = sim.tick("family", "input")
c.eq(a["mode"], "heat", "vacant never cools")

# ---------------------------------------------------------------- A-frame and basement
sim = Sim(temp=67.0)
st, a = sim.tick("a_frame", "start")
c.eq(st, "heat", "a_frame on-grid occupied heat")
c.eq(a["zones"]["a_frame"]["setpoint"], 68.0, "a_frame T-2")
sim.w.set("binary_sensor.offgrid_load_shed_aux_heat_pumps", "on")
st, a = sim.tick("a_frame", "input")
c.eq(st, "off", "load shed -> off")
c.eq(a["zones"]["a_frame"]["rule"], "load_shed", "load_shed rule")
c.eq(a["mode"], "heat", "mode remembered through shed")
sim.w.set("binary_sensor.offgrid_load_shed_aux_heat_pumps", "off")
sim.w.set("input_boolean.house_awake", "off")
st, a = sim.tick("basement", "start")
c.eq(st, "off", "basement vacant -> off")
c.eq(a["rule"], "aux_off", "aux_off")
sim.w.set("input_boolean.house_awake", "on")
sim.w.set("binary_sensor.offgrid_active", "on")
sim.w.set("binary_sensor.offgrid_solar_window", "on")
st, a = sim.tick("basement", "input")
c.eq(st, "off", "basement off-grid -> off even in the window")
# the shed wins even with the grid unknown (the gate unavailable): aux off, not held
sim = Sim(temp=67.0)
st, a = sim.tick("a_frame", "start")
c.eq(st, "heat", "a_frame running")
sim.w.set("binary_sensor.offgrid_active", "unavailable")
st, a = sim.tick("a_frame", "input")
c.eq(a["rule"], "inputs_missing", "grid unknown, no shed: held")
c.eq(a["zones"]["a_frame"]["hvac_mode"], "heat", "held zones kept")
sim.w.set("binary_sensor.offgrid_load_shed_aux_heat_pumps", "on")
st, a = sim.tick("a_frame", "input")
c.eq((st, a["rule"], a["zones"]["a_frame"]["rule"]), ("off", "load_shed", "load_shed"), "shed beats unknown grid")
# the shed never touches the house areas
st, a = sim.tick("family", "start")
c.true(a["rule"] != "load_shed", "family ignores the aux shed")

# ---------------------------------------------------------------- off-grid occupied
sim = Sim(offgrid=True, window=False, temp=69.0)
st, a = sim.tick("family", "start")
c.eq(st, "off", "off-grid window closed -> off")
c.eq(a["mode"], "heat", "mode picked (69 < 70 -> heat)")
c.eq(a["rule"], "offgrid_window_closed", "window closed rule")
c.eq(a["zones"]["downstairs_kitchen"]["rule"], "offgrid_window_closed", "zone rule")
# off-grid triggers: 72 is between 70 and 74 -> stays heat
sim.rooms(FAM, 72.0)
st, a = sim.run("family", 3)
c.eq(a["mode"], "heat", "off-grid dead band stays heat")
sim.rooms(FAM, 74.5)
st, a = sim.run("family", 1)
c.eq(a["pending"]["to"], "cool", "off-grid cool trigger above 74")
sim.rooms(FAM, 69.0)

# Window opens: ladder at rung 0, climbs after 10 min of >= 700 W under, in its slot
sim.w.set("binary_sensor.offgrid_solar_window", "on")
sim.w.set("sensor.offgrid_spare_power", "4000")   # budget (1-0.3)*4000 = 2800
sim.w.set(BEDS, "300")                            # allowance 2500
sim.w.set(LIVING, "30")
st, a = sim.tick("family", "input")
c.eq(a["rung"], 0, "window open: rung 0")
c.eq(st, "off", "rung 0 is off")
c.eq(a["allowance"], 2500, "allowance = (1-share)*spare - other")
c.eq(a["ladder_active"], True, "ladder active")
c.eq(a["rule"], "offgrid_window_heat", "steady rule")
opened = sim.w.now
moves = []
for i in range(60):
    sim.w.now += dt.timedelta(minutes=1)
    st, a = sim.tick("family")
    if a["rule"] == "ladder_up":
        moves.append(((sim.w.now - opened).total_seconds() / 60, a["rung"], sim.w.now))
c.true(len(moves) >= 2, f"climbs: {moves}")
c.true(moves[0][0] >= 10, "first up after 10 min under")
for _, _, t in moves:
    c.eq(int(t.timestamp() // 300) % 2, 0, "family moves only in even slots")
for a1, a2 in zip(moves, moves[1:]):
    c.true(a2[0] - a1[0] >= 10, "10 min between moves")
c.eq(moves[0][1], 1, "first rung 1")

# Rung -> zone (mode, setpoint, cap) (heat, S=72): kitchen is the first head
def at_rung(sim, area, r, on=None):
    eid = f"sensor.hvac_{area}_desired"
    sim.w.a[(eid, "rung")] = r
    sim.w.a[(eid, "under_since")] = None
    sim.w.a[(eid, "over_since")] = None
    sim.w.a[(eid, "last_move")] = sim.w.now.isoformat()
    mine, theirs = (LIVING, BEDS) if area == "family" else (BEDS, LIVING)
    sim.w.set(mine, "1000")
    sim.w.set(theirs, "0")
    sim.w.set("sensor.offgrid_spare_power", str(1500 / 0.7))  # allowance 1500: inside the band
    st, a = sim.tick(area)
    return a["rung"], {z: (v["hvac_mode"], v["setpoint"], v["cap"]) for z, v in a["zones"].items()}


def lvl(mode, S, caps, n):
    return ("off", None, None) if n == 0 else (mode, S, caps[n - 1] if n <= len(caps) else None)


RUNGS = tun["ladder_rungs"]
c.eq(len(RUNGS), 11, "11 rungs, 0-10")
c.eq(RUNGS[0], [0, 0], "rung 0 all off")
c.eq(RUNGS[-1], [5, 5], "top rung both uncapped")
for r0, r1 in zip(RUNGS, RUNGS[1:]):
    c.eq(sum(r1) - sum(r0), 1, f"one head moves one level per rung: {r0} -> {r1}")
for r, (k_, l_) in enumerate(RUNGS):
    rr, zs = at_rung(sim, "family", r)
    c.eq(rr, r, f"rung {r} held")
    c.eq(zs["downstairs_kitchen"], lvl("heat", 72, [3, 2, 1, 0], k_), f"rung {r} kitchen")
    c.eq(zs["upstairs_loft"], lvl("heat", 72, [3, 2, 1, 0], l_), f"rung {r} loft")
rr, zs = at_rung(sim, "family", 1)
c.eq(zs["downstairs_kitchen"], ("heat", 72, 3), "rung 1: kitchen at S, capped Ts+3")

# Kitchen switched off: the loft becomes the only head, its level is the rung (0-5), clamp
sim.w.set("input_boolean.hvac_power_downstairs_kitchen", "off")
rr, zs = at_rung(sim, "family", 10)
c.eq(rr, 5, "clamped to 5 with one head")
c.eq(zs["upstairs_loft"], ("heat", 72, None), "loft uncapped at S")
c.eq(zs["downstairs_kitchen"], ("off", None, None), "kitchen off")
rr, zs = at_rung(sim, "family", 1)
c.eq(zs["upstairs_loft"], ("heat", 72, 3), "loft is the first head now")
rr, zs = at_rung(sim, "family", 4)
c.eq(zs["upstairs_loft"], ("heat", 72, 0), "single head level 4: cap 0")
sim.w.set("input_boolean.hvac_power_downstairs_kitchen", "on")

# Cool caps are the cool list: S=71
sim2 = Sim(offgrid=True, window=True, temp=75.0)
sim2.tick("bedrooms", "start")
rr, zs = at_rung(sim2, "bedrooms", 4)
c.eq(zs["downstairs_bedrooms"], ("cool", 71, 2), "cool rung 4 first head level 3: cap 2")
c.eq(zs["upstairs_bedrooms"], ("cool", 71, 0), "cool rung 4 second head level 1: cap 0")
rr, zs = at_rung(sim2, "bedrooms", 10)
c.eq(zs["downstairs_bedrooms"], ("cool", 71, None), "cool top rung uncapped")


def prime(sim, rung, last_move_ago, draw, allowance, other=0, area="family"):
    eid = f"sensor.hvac_{area}_desired"
    sim.w.a[(eid, "rung")] = rung
    sim.w.a[(eid, "under_since")] = None
    sim.w.a[(eid, "over_since")] = None
    sim.w.a[(eid, "last_move")] = (sim.w.now - dt.timedelta(minutes=last_move_ago)).isoformat()
    mine, theirs = (LIVING, BEDS) if area == "family" else (BEDS, LIVING)
    sim.w.set(mine, str(draw))
    sim.w.set(theirs, str(other))
    sim.w.set("sensor.offgrid_spare_power", str((allowance + other) / 0.7))


# Down: 300 W over for 5 min (no slot or gap needed)
prime(sim, 4, 1, draw=2000, allowance=1650)
rungs = [sim.run("family", 1)[1]["rung"] for _ in range(6)]
c.eq(rungs, [4, 4, 4, 4, 4, 3], "down once over for 5 min (first seen at tick 1)")
# Not over enough: 250 W over -> no move
prime(sim, 4, 1, draw=2000, allowance=1750)
c.eq(sim.run("family", 10)[1]["rung"], 4, "250 W over: hold")
# Fast down: >1.5 kW over, at once, one rung per tick
prime(sim, 4, 1, draw=3200, allowance=1600)
st, a = sim.run("family", 1)
c.eq(a["rung"], 3, "fast down at once")
c.eq(a["rule"], "ladder_down", "ladder_down rule")
c.true("draw 3200" in a["why"] and "allowance 1600" in a["why"], f"why has numbers: {a['why']}")
# Rung 1 -> 0 waits the 10-min gap
prime(sim, 1, 2, draw=3200, allowance=1600)
st, a = sim.run("family", 1)
c.eq(a["rung"], 1, "1 -> 0 waits for the gap")
prime(sim, 1, 11, draw=3200, allowance=1600)
st, a = sim.run("family", 1)
c.eq(a["rung"], 0, "1 -> 0 after the gap")
# Floor: allowance < 600 -> rung 0 at once (gap passed), else via rung 1
prime(sim, 5, 15, draw=100, allowance=500)
st, a = sim.run("family", 1)
c.eq((a["rung"], a["rule"]), (0, "ladder_floor"), "floor to 0")
prime(sim, 5, 2, draw=100, allowance=500)
st, a = sim.run("family", 1)
c.eq(a["rung"], 1, "floor via rung 1 inside the gap")
st, a = sim.run("family", 9)
c.eq(a["rung"], 1, "rung 1 for 10 min after that move")
st, a = sim.run("family", 1)
c.eq((a["rung"], a["rule"]), (0, "ladder_floor"), "then 0 once the gap passes")
# No climbing below the floor even if 'under'
prime(sim, 0, 30, draw=0, allowance=550)
c.eq(sim.run("family", 30)[1]["rung"], 0, "no up while allowance < floor")
# Defrost: over-budget ignored
sim.w.set("binary_sensor.heat_pump_living_defrost", "on")
prime(sim, 4, 1, draw=3500, allowance=1600)
c.eq(sim.run("family", 10)[1]["rung"], 4, "defrost: over ignored")
sim.w.set("binary_sensor.heat_pump_living_defrost", "off")
# Up needs >= 700 W under: 650 under -> no up
prime(sim, 2, 30, draw=1000, allowance=1650)
c.eq(sim.run("family", 30)[1]["rung"], 2, "650 W under: hold")
# Other unit's draw cuts this allowance
prime(sim, 2, 30, draw=1000, allowance=1650, other=500)
st, a = sim.run("family", 1)
c.eq(a["allowance"], 1650, "allowance excludes the other unit")
# Bedrooms moves up only in odd slots
prime(sim2, 0, 30, draw=0, allowance=3000, area="bedrooms")
ups = []
for _ in range(40):
    sim2.w.now += dt.timedelta(minutes=1)
    st, a = sim2.tick("bedrooms")
    if a["rule"] == "ladder_up":
        ups.append(sim2.w.now)
c.true(len(ups) >= 2, "bedrooms climbs")
for t in ups:
    c.eq(int(t.timestamp() // 300) % 2, 1, "bedrooms moves only in odd slots")
# Vacant: share 0
sim3 = Sim(offgrid=True, occ=False, window=True, temp=69.0)
sim3.w.set("sensor.offgrid_spare_power", "2000")
st, a = sim3.tick("family", "start")
c.eq(a["allowance"], 2000, "vacant: share 0")
c.eq(a["mode"], "heat", "off-grid vacant heat")
c.eq(a["rule"], "offgrid_vacant_heat", "offgrid vacant rule")
rr, zs = at_rung(sim3, "family", 3)
c.eq(zs["downstairs_kitchen"], ("heat", 72, 1), "off-grid vacant S=72, level 3 cap 1")
# Window closes -> rung 0 and off, mode remembered; reopening starts at 0
sim.w.set("binary_sensor.offgrid_solar_window", "off")
prime(sim, 5, 30, draw=1000, allowance=3000)
st, a = sim.tick("family", "input")
c.eq((st, a["rung"], a["ladder_active"], a["rule"]), ("off", 0, False, "offgrid_window_closed"), "window close")
c.true(a["mode"] in ("heat", "cool"), "mode remembered")
sim.w.a[("sensor.hvac_family_desired", "rung")] = 4  # stale rung must not survive reopening
sim.w.set("binary_sensor.offgrid_solar_window", "on")
st, a = sim.tick("family", "input")
c.eq(a["rung"], 0, "reopen at rung 0")
# Grid returns: ladder off, on-grid setpoints
sim.w.set("binary_sensor.offgrid_active", "off")
st, a = sim.tick("family", "input")
c.eq((a["rung"], a["ladder_active"]), (0, False), "on-grid: no ladder")
c.eq(a["row"], "og_occ", "on-grid occupied row")

# ---------------------------------------------------------------- demand lift
def lifts(a):
    return {z: v["lift"] for z, v in a["zones"].items()}


TWEAKS = "input_boolean.cdale_halt_temperature_tweaks"


def stalled(area="bedrooms", on=True, temp=65.0, **kw):
    sim = Sim(temp=temp, **kw)
    if not on:
        sim.w.set(TWEAKS, "on")
    sim.tick(area, "start")
    return sim


UP, DN = "upstairs_bedrooms", "downstairs_bedrooms"
_, a = stalled(on=False).run("bedrooms", 200, 5)
c.eq(lifts(a), {DN: None, UP: None}, "tweaks halted: no lift")
c.eq(a["lift"], {}, "nothing tracked")

sim = stalled()  # 65 against 68
_, a = sim.run("bedrooms", 29)
c.eq(lifts(a)[UP], None, "29 min stalled: not yet")
_, a = sim.run("bedrooms", 1)
c.eq(lifts(a), {DN: 1, UP: 1}, "30 min stalled: +1")
c.true("lift 1" in a["why"], "why names the lift")
_, a = sim.run("bedrooms", 29)
c.eq(lifts(a)[UP], 1, "the wait restarts after a step")
_, a = sim.run("bedrooms", 1)
c.eq(lifts(a)[UP], 2, "another 30 min: +2")
_, a = sim.run("bedrooms", 300, 5)
c.eq(lifts(a)[UP], 4, "never past 4")
c.true("can't reach its setpoint" in a["why"], "full lift and still stalled: said so")

# One zone recovers, the other doesn't: per zone
sim.w.set(ROOMS[UP], "67.5")
_, a = sim.run("bedrooms", 1)
c.eq(lifts(a), {DN: 4, UP: 3}, "within 0.5 of setpoint: one down")
_, a = sim.run("bedrooms", 9)
c.eq(lifts(a)[UP], 3, "10 min between downs")
_, a = sim.run("bedrooms", 1)
c.eq(lifts(a)[UP], 2, "next down")
sim.w.set(ROOMS[UP], "67.2")
_, a = sim.run("bedrooms", 120, 10)
c.eq(lifts(a)[UP], 2, "between 0.5 and 1 short: held")
sim.w.set(ROOMS[UP], "69.0")
_, a = sim.run("bedrooms", 1)
c.eq(lifts(a)[UP], None, "1 over: none at once")

# A room that's warming isn't stalled
sim = stalled(temp=58.0)
for i in range(24):
    sim.rooms(BED, 58.0 + i * 5 * 1.5 / 60)
    _, a = sim.run("bedrooms", 5, 5)
c.eq(lifts(a)[UP], None, "gaining 1.5 F/h: no lift")

# Defrost holds it and restarts the wait
sim = stalled()
sim.run("bedrooms", 25)
sim.w.set("binary_sensor.heat_pump_bedrooms_defrost", "on")
_, a = sim.run("bedrooms", 10)
c.eq(lifts(a)[UP], None, "defrost: no step")
sim.w.set("binary_sensor.heat_pump_bedrooms_defrost", "off")
_, a = sim.run("bedrooms", 29)
c.eq(lifts(a)[UP], None, "the wait restarts after a defrost")
_, a = sim.run("bedrooms", 1)
c.eq(lifts(a)[UP], 1, "then steps")

# Everything that ends it, at once
for what, ent_id, val in (("off-grid", "binary_sensor.offgrid_active", "on"),
                          ("grid unknown", "binary_sensor.offgrid_active", "unknown"),
                          ("tweaks halted", TWEAKS, "on"),
                          ("halted", "input_boolean.cdale_halt_controls", "on"),
                          ("zone off", f"input_boolean.hvac_power_{UP}", "off"),
                          ("probe lost", ROOMS[UP], "unavailable")):
    sim = stalled(window=True)
    _, a = sim.run("bedrooms", 30, 10)
    c.eq(lifts(a)[UP], 1, f"{what}: lifted before")
    sim.w.set(ent_id, val)
    _, a = sim.tick("bedrooms", "input")
    c.eq(lifts(a)[UP], None, f"{what}: no lift")
    c.true(UP not in a["lift"], f"{what}: forgotten")
sim = stalled(window=True, offgrid=True)
sim.w.set("sensor.offgrid_spare_power", "8000")
_, a = sim.run("bedrooms", 120, 5)
c.eq(lifts(a), {DN: None, UP: None}, "never off-grid, only the ladder's caps")
sim = stalled()
sim.run("bedrooms", 30)
_, a = sim.tick("bedrooms", "start")
c.eq(lifts(a)[UP], None, "a restart starts over")

# Vacant holds 55 the same way; COOL never lifts
sim = stalled(occ=False, temp=52.0)
_, a = sim.run("bedrooms", 30)
c.eq((a["zones"][UP]["setpoint"], lifts(a)[UP]), (55, 1), "vacant: a stalled 55 F hold lifts too")
sim = stalled(temp=80.0)
_, a = sim.run("bedrooms", 200, 5)
c.eq((a["mode"], lifts(a)[UP]), ("cool", None), "cooling: no lift")
sim = Sim(temp=60.0)
for z in ("a_frame", "basement"):
    sim.tick(z, "start")
    _, a = sim.run(z, 60, 5)
    c.eq(lifts(a)[z], None, f"{z}: never lifts")


# Follow Me tweaks halted off-grid: no caps, so whole heads only, each needing a full head's room
sim = Sim(offgrid=True, window=True, temp=65.0)
sim.w.set("sensor.offgrid_spare_power", str(8000 / 0.7))
sim.tick("family", "start")
_, a = sim.run("family", 60)
c.true(a["rung"] >= 3 and any(z["cap"] is not None for z in a["zones"].values()), "climbing with caps first")
sim.w.set(TWEAKS, "on")
_, a = sim.tick("family", "input")
c.eq((a["rung"], {z["hvac_mode"] for z in a["zones"].values()}), (0, {"off"}), "halting restarts at rung 0")
seen = set()
for _ in range(90):
    _, a = sim.run("family", 1)
    seen.add((a["rung"],) + tuple((a["zones"][z]["hvac_mode"], a["zones"][z]["cap"]) for z in ("downstairs_kitchen", "upstairs_loft")))
c.eq(sorted(seen), [(0, ("off", None), ("off", None)), (1, ("heat", None), ("off", None)), (2, ("heat", None), ("heat", None))],
     "whole heads, never a cap")
c.true("caps halted" in a["why"], "why says so")
sim.w.set(TWEAKS, "off")
_, a = sim.tick("family", "input")
c.eq(a["rung"], 0, "releasing restarts at rung 0 too")
# Halted while the grid state is unknown: the restart waits for it, it isn't skipped
sim.w.set("sensor.offgrid_spare_power", str(8000 / 0.7))
_, a = sim.run("family", 60)
c.true(a["rung"] >= 3, "climbed with caps again")
sim.w.set("binary_sensor.offgrid_active", "unknown")
sim.w.set(TWEAKS, "on")
sim.run("family", 2)
sim.w.set("binary_sensor.offgrid_active", "on")
_, a = sim.tick("family", "input")
c.eq(a["rung"], 0, "grid known again: restarts at rung 0")
sim = Sim(offgrid=True, window=True, temp=65.0)
sim.w.set(TWEAKS, "on")
sim.w.set("sensor.offgrid_spare_power", str(1500 / 0.7))
sim.tick("family", "start")
_, a = sim.run("family", 90)
c.eq(a["rung"], 0, "1.5 kW spare isn't enough for an uncapped head")
sim.w.set("sensor.offgrid_spare_power", str(2500 / 0.7))
sim.w.set("input_boolean.hvac_power_upstairs_loft", "off")
_, a = sim.run("family", 60)
c.eq((a["rung"], a["zones"]["downstairs_kitchen"]["hvac_mode"], a["zones"]["downstairs_kitchen"]["cap"]), (1, "heat", None),
     "one head switched on: on at full")
sim.w.set(LIVING, "3000")
_, a = sim.run("family", 6)
c.eq(a["rung"], 0, "over the allowance: off again")

# Closed loop: a room whose head tapers 3 C below setpoint, at 20 F and at 45 F outside
def plant(on, out, start, hours=24):
    sim = stalled(on=on, temp=start)
    t, hist, moves, last = start, [], 0, 0
    for _ in range(hours * 12):
        _, a = sim.run("bedrooms", 5, 5)
        n = lifts(a)[UP] or 0
        moves += n != last
        last = n
        gap = round((t - 32) / 1.8) - n - 20  # reported T1 - Ts, Ts = 20 C (68 F)
        code = 3 if gap <= -3 else 2 if gap == -2 else 1.5 if gap == -1 else 1 if gap == 0 else 0
        t += (code * 9000 - 380 * (t - out)) / 11000 / 12  # half the house on one unit
        sim.rooms(BED, round(t, 1))
        hist.append(t)
    return hist, moves


plain, _ = plant(False, 20, 62.0)
lifted, moves = plant(True, 20, 62.0)
c.true(plain[-1] < 66.5, f"without the lift it stalls short ({plain[-1]:.1f})")
c.true(min(lifted[-72:]) > 66.4 and max(lifted) < 69.5, f"with it, near 68 ({min(lifted[-72:]):.1f}-{max(lifted):.1f})")
c.true(moves <= 30, f"it doesn't hunt ({moves} moves in 24 h)")
mild, _ = plant(True, 45, 62.0)
c.true(max(mild) < 70.5, f"mild day: no real overshoot ({max(mild):.1f})")

# ---------------------------------------------------------------- the apply script's comparisons
scr = pkg.script("hvac_apply_zone")


def apply_vars(w, area, zone, reason="change", prev_cap=None, prev_lift=None):
    v = {"area": area, "zone": zone, "reason": reason, "prev_cap": prev_cap, "prev_lift": prev_lift}
    for name, tpl in scr["variables"].items():
        v[name] = w.value(tpl, variables=v)
    return v


w = World()
w.set("sensor.hvac_tunables", "23")
w.a[("sensor.hvac_tunables", "tunables")] = {"setpoint_tolerance_f": 1.0}
w.set("sensor.hvac_family_desired", "heat")
w.a[("sensor.hvac_family_desired", "zones")] = {
    "upstairs_loft": {"hvac_mode": "heat", "setpoint": 68.0, "rule": "ongrid_occupied_heat"},
    "downstairs_kitchen": {"hvac_mode": "off", "setpoint": None, "rule": "zone_off"}}
w.set("climate.upstairs_loft_heat_pump_ir", "heat", temperature=68.4)
v = apply_vars(w, "family", "upstairs_loft")
c.eq((v["mode_differs"], v["sp_differs"]), (False, False), "rounding within tolerance: nothing sent")
w.a[("climate.upstairs_loft_heat_pump_ir", "temperature")] = 66.2
v = apply_vars(w, "family", "upstairs_loft")
c.eq((v["mode_differs"], v["sp_differs"]), (False, True), "setpoint differs")
w.set("climate.upstairs_loft_heat_pump_ir", "heat_cool")
v = apply_vars(w, "family", "upstairs_loft", "reassert")
c.eq((v["mode_differs"], v["rule"]), (True, "reassert"), "reconnect: reassert")
w.set("climate.downstairs_kitchen_heat_pump_ir", "off", temperature=70)
v = apply_vars(w, "family", "downstairs_kitchen")
c.eq((v["mode_differs"], v["sp_differs"], v["rule"]), (False, False, "zone_off"), "off matches: nothing")
w.set("climate.downstairs_kitchen_heat_pump_ir", "cool")
v = apply_vars(w, "family", "downstairs_kitchen")
c.eq((v["mode_differs"], v["sp_differs"]), (True, False), "send off only")
c.eq(v["cap_differs"], False, "no cap, none before: no cap change")
# A cap move alone: logged as set_cap, nothing sent to the climate
w.a[("sensor.hvac_family_desired", "zones")]["upstairs_loft"]["cap"] = 2
w.set("climate.upstairs_loft_heat_pump_ir", "heat", temperature=68.0)
v = apply_vars(w, "family", "upstairs_loft", prev_cap=3)
c.eq((v["mode_differs"], v["sp_differs"], v["cap_differs"]), (False, False, True), "cap 3 -> 2 only")
v = apply_vars(w, "family", "upstairs_loft", prev_cap=2)
c.eq(v["cap_differs"], False, "same cap: nothing")
v = apply_vars(w, "family", "upstairs_loft", "reassert", prev_cap=None)
c.eq(v["cap_differs"], False, "reassert never logs a cap change")
# A lift move alone, likewise
z = w.a[("sensor.hvac_family_desired", "zones")]["upstairs_loft"]
z["cap"], z["lift"] = None, 2
v = apply_vars(w, "family", "upstairs_loft", prev_lift=1)
c.eq((v["mode_differs"], v["sp_differs"], v["cap_differs"], v["lift_differs"], v["rule"]),
     (False, False, False, True, "lift_up"), "lift 1 -> 2 only")
c.eq(apply_vars(w, "family", "upstairs_loft", prev_lift=3)["rule"], "lift_down", "lift 3 -> 2")
c.eq(apply_vars(w, "family", "upstairs_loft", prev_lift=2)["lift_differs"], False, "same lift: nothing")
seq = scr["sequence"]
c.true("lift_differs" in seq[1]["value_template"], "the gate includes lift changes")
c.true("cdale_halt_controls" in seq[0]["value_template"], "the halt gate first")
c.true("cap_differs" in seq[1]["value_template"], "the gate includes cap changes")
c.eq(seq[2]["if"][0]["value_template"], "{{ mode_differs or sp_differs }}", "the climate is touched only for mode/setpoint")

# ---------------------------------------------------------------- the demand-cap sensors
caps = {}
for block in pkg.doc["template"]:
    for e in block.get("sensor", []):
        if e["unique_id"].startswith("hvac_cap_"):
            caps[e["unique_id"]] = e
c.eq(sorted(caps), sorted("hvac_cap_" + z for z in ["up_loft", "down_kitchen", "up_beds", "down_beds", "aframe", "bsmt"]),
     "one cap sensor per IR node, named like sensor.hvac_temp_<zone>")
cw = World()
cw.set("sensor.hvac_family_desired", "heat")
cw.a[("sensor.hvac_family_desired", "zones")] = {
    "downstairs_kitchen": {"hvac_mode": "heat", "setpoint": 72, "cap": 1, "rule": "ladder_up"},
    "upstairs_loft": {"hvac_mode": "heat", "setpoint": 72, "cap": None, "rule": "ladder_up"}}
cw.set("sensor.hvac_bedrooms_desired", "off")
cw.a[("sensor.hvac_bedrooms_desired", "zones")] = {
    "downstairs_bedrooms": {"hvac_mode": "off", "setpoint": None, "cap": 2, "rule": "x"},
    "upstairs_bedrooms": {"hvac_mode": "cool", "setpoint": 71, "cap": 0, "rule": "x"}}
cw.set("sensor.hvac_a_frame_desired", "heat")
cw.a[("sensor.hvac_a_frame_desired", "zones")] = {"a_frame": {"hvac_mode": "heat", "setpoint": 68, "rule": "old"}}
want = {"down_kitchen": 1, "up_loft": None, "down_beds": None, "up_beds": 0, "aframe": None, "bsmt": None}
for z, exp in want.items():
    e = caps["hvac_cap_" + z]
    got = native(cw.render(e["state"], variables={"this": {"entity_id": "sensor.hvac_cap_" + z}}))
    c.eq(got, exp, f"cap sensor {z}")

# ---------------------------------------------------------------- the demand-lift sensors
lift_s = {e["unique_id"][len("hvac_lift_"):]: e for block in pkg.doc["template"] for e in block.get("sensor", [])
          if e["unique_id"].startswith("hvac_lift_")}
c.eq(sorted(lift_s), sorted(want), "one lift sensor per IR node")
cw.a[("sensor.hvac_family_desired", "zones")] = {
    "downstairs_kitchen": {"hvac_mode": "heat", "setpoint": 68, "cap": None, "lift": 2, "rule": "x"},
    "upstairs_loft": {"hvac_mode": "cool", "setpoint": 74, "cap": None, "lift": 2, "rule": "x"}}


def lift_state(z):
    return native(cw.render(lift_s[z]["state"], variables={"this": {"entity_id": "sensor.hvac_lift_" + z}}))


for z in want:
    c.eq(lift_state(z), 2 if z == "down_kitchen" else None, f"lift sensor {z}")
for h in ("input_boolean.cdale_halt_controls", TWEAKS):
    cw.set(h, "on")
    c.eq(lift_state("down_kitchen"), None, f"{h}: no lift")
    cw.set(h, "off")

# No time_pattern triggers in any automation (context parent_id rule)
for aut in pkg.doc["automation"]:
    for t in aut["triggers"]:
        c.true(t.get("trigger") != "time_pattern", f"{aut['id']}: no time_pattern")
ids = pkg.unique_ids()
c.eq(len(ids), len(set(ids)), "unique ids")

c.done()

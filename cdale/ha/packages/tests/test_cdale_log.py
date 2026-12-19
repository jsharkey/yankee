"""Render cdale_log.yaml's record template and the human-input filters.  python3 -I test_cdale_log.py"""
import datetime as dt
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Package, World, Checker, native  # noqa: E402

c = Checker("cdale_log")
pkg = Package("cdale_log.yaml")
rec_tpl = pkg.script("cdale_log")["sequence"][0]["variables"]["record"]
c.eq(pkg.script("cdale_log")["mode"], "queued")
c.true(pkg.script("cdale_log")["max"] >= 50, "queue max")

w = World({
    "sensor.cdale_policy_version": "2026.12.16-1", "binary_sensor.offgrid_active": "off",
    "input_boolean.house_awake": "on", "sensor.offgrid_load_shed_stage": "0",
    "sensor.18kpv_grid_frequency": "60.0", "sensor.18kpv_eps_power": "0",
    "sensor.18kpv_battery_soc": "97.0", "sensor.18kpv_pv_power": "3210", "sensor.18kpv_pv1_voltage": "441.2",
    "sensor.offgrid_spare_power": "1500", "sensor.temp_outdoor": "28.4",
    "sensor.emporia_monitor_heat_pump_living_power": "850", "sensor.temp_up_loft": "68.26",
    "input_number.hvac_target_upstairs_loft": "70.0", "input_boolean.hvac_power_upstairs_loft": "on",
    "climate.upstairs_loft_heat_pump_ir": "heat", "sensor.hvac_family_desired": "heat",
    "sensor.hot_water_left": "31.2", "input_number.offgrid_hot_water_share": "30.0",
    "sensor.water_heater_tank_top_temperature": "unavailable",
}, attrs={("sensor.offgrid_spare_power", "pv_clear"): 4100, ("sensor.offgrid_spare_power", "phase"): "hold",
          ("sensor.emporia_monitor_heat_pump_living_power", "unit_of_measurement"): "W",
          ("climate.upstairs_loft_heat_pump_ir", "temperature"): 68, ("sensor.hot_water_left", "showers"): 2.7,
          ("sensor.hvac_family_desired", "mode"): "heat", ("sensor.hvac_family_desired", "rung"): 0})

v = {"controller": "hvac", "rule": "ongrid_occupied_heat", "action": "set_mode", "area": "family",
     "zone": "upstairs_loft", "from": "cool", "to": "heat", "why": "mean room-T -2.4", "extra": {"draw": 850}}
line = w.render(rec_tpl, variables=v)
r = json.loads(line)
c.eq(r["schema"], 1); c.eq(r["ver"], "2026.12.16-1"); c.eq(r["controller"], "hvac")
c.eq(r["from"], "cool"); c.eq(r["to"], "heat"); c.eq(r["extra"], {"draw": 850})
s = r["snap"]
c.eq(s["bat"]["soc"], 97.0); c.eq(s["pv"]["w"], 3210.0); c.eq(s["pv"]["v"][0], 441.2); c.eq(s["pv"]["v"][1], None)
c.eq(s["areas"]["family"]["kw"], 0.85); c.eq(s["areas"]["family"]["mem"], "heat")
c.eq(s["zones"]["upstairs_loft"]["room"], 68.3); c.eq(s["zones"]["upstairs_loft"]["sp"], 68)
c.eq(s["zones"]["basement"]["room"], None)
c.eq(s["wh"]["probe"], None, "a missing probe is null, never 0")
c.eq((s["grid"]["off"], s["grid"]["raw"], s["grid"]["shed"]), ("off", "off", 0.0), "grid: gate, raw test, shed")
c.true("online" not in s["grid"], "no electrical_grid_online field")
w.s["sensor.18kpv_eps_power"] = "2500"
c.eq(json.loads(w.render(rec_tpl, variables=v))["snap"]["grid"]["raw"], "on", "raw: EPS carrying the house = off-grid")
w.s["sensor.18kpv_grid_frequency"] = "unavailable"
c.eq(json.loads(w.render(rec_tpl, variables=v))["snap"]["grid"]["raw"], "unknown", "raw: no frequency")
w.s["sensor.18kpv_grid_frequency"], w.s["sensor.18kpv_eps_power"] = "60.0", "0"
c.eq(s["wh"]["showers"], 2.7); c.eq(s["tun"]["share"], 30.0); c.eq(s["spare"]["pv_clear"], 4100)
c.true("\n" not in line, "one line per record")
c.true(len(line) < 4000, f"record size {len(line)}")

# optional fields are left out, not written empty
r = json.loads(w.render(rec_tpl, variables={"controller": "snapshot", "rule": "snapshot"}))
for k in ("action", "area", "zone", "from", "to", "why", "extra"):
    c.true(k not in r, f"{k} absent")
r = json.loads(w.render(rec_tpl, variables={"controller": "human", "rule": "human_target", "zone": "", "extra": {}}))
c.true("zone" not in r and "extra" not in r, "empty zone/extra dropped")

# human filter: own writes (parent_id) are ignored, people's are kept, reconnects are ignored
cond = pkg.automation("cdale_log_human_helpers")["conditions"][0]["value_template"]


class St:
    def __init__(self, state, parent=None, user=None, temp=None):
        self.state = state
        self.context = type("C", (), {"parent_id": parent, "user_id": user})()
        self.attributes = {"temperature": temp}


def trig(f, t):
    return {"trigger": {"from_state": f, "to_state": t}}


c.eq(native(w.render(cond, variables=trig(St("70"), St("71", user="u1")))), True)
c.eq(native(w.render(cond, variables=trig(St("70"), St("71")))), True, "CYD write (no parent, no user)")
c.eq(native(w.render(cond, variables=trig(St("71"), St("70", parent="ctx")))), False, "controller write")
c.eq(native(w.render(cond, variables=trig(St("unavailable"), St("70")))), False)
ccond = pkg.automation("cdale_log_human_climate")["conditions"][0]["value_template"]
c.eq(native(w.render(ccond, variables=trig(St("unavailable"), St("heat_cool", temp=20)))), False, "reconnect")
c.eq(native(w.render(ccond, variables=trig(St("heat", temp=68), St("heat", temp=72)))), True, "manual setpoint")
c.eq(native(w.render(ccond, variables=trig(St("heat", temp=68), St("heat", temp=68)))), False, "no change")
c.eq(native(w.render(ccond, variables=trig(St("heat", temp=68), St("cool", parent="x", temp=74)))), False)

# the startup pass: boot record, wait for the grid state, then reset and the sweep
st = pkg.automation("cdale_startup")
acts = st["actions"]
kinds = [next(k for k in a if k in ("delay", "action", "wait_template", "variables", "if")) for a in acts]
iw = kinds.index("wait_template")
c.eq(acts[iw]["timeout"], "00:15:00", "waits up to 15 min for the grid")
c.eq(acts[iw]["continue_on_timeout"], True, "sweeps anyway after the wait")
c.true("binary_sensor.offgrid_active" in acts[iw]["wait_template"], "waits for the gate")
order = [a.get("action") for a in acts]
c.true(order.index("script.hvac_targets_reset") > iw, "targets reset after the grid is known")
c.true(order.index("script.cdale_apply_all") > order.index("script.hvac_targets_reset"), "apply after the reset")
boot = acts[2]["then"][0]
c.true(boot["data"]["rule"] == "boot" and iw > 2, "boot record first")
c.true("startup" in acts[2]["if"][0]["value_template"], "boot record only on an HA start, not a resume")
vv = acts[iw + 1]["variables"]
t0 = w.now
for gate, known in (("on", True), ("off", True), ("unknown", False), ("unavailable", False)):
    w.s["binary_sensor.offgrid_active"] = gate
    c.eq(native(w.render(vv["grid_known"])), known, f"grid known: {gate}")
w2 = World({"binary_sensor.offgrid_active": "off", "input_boolean.house_awake": "on"}, now=t0)
c.eq(w2.value(vv["waited_s"], variables={"wait_from": (t0 - dt.timedelta(seconds=312)).isoformat()}), 312, "waited_s")
rec = next(a for a in acts if a.get("action") == "script.cdale_log" and "pass_reason" in a["data"]["rule"])
c.eq(w2.render(rec["data"]["rule"], variables={"pass_reason": "startup"}), "startup", "startup rule")
why = " ".join(w2.render(rec["data"]["why"], variables={"waited_s": 312, "pass_reason": "startup"}).split())
c.true(why.startswith("fresh start (on-grid, occupied; grid state after 312 s)"), why)
w2.s["binary_sensor.offgrid_active"], w2.s["input_boolean.house_awake"] = "on", "off"
why = " ".join(w2.render(rec["data"]["why"], variables={"waited_s": 70, "pass_reason": "startup"}).split())
wr = " ".join(w2.render(rec["data"]["why"], variables={"waited_s": 70, "pass_reason": "resume"}).split())
c.true(wr.startswith("halt released, fresh start"), wr)
c.true("(off-grid, vacant;" in why and "A-frame and basement off" in why, why)
late = acts[-1]
c.true("not grid_known" in late["if"][0]["value_template"], "late grid: a second sweep")
c.eq([a.get("action") for a in late["then"] if "action" in a], ["script.cdale_apply_all", "script.cdale_log"],
     "late sweep")
c.eq(late["then"][-1]["data"]["rule"], "startup_grid_known", "late sweep logged")
unk = next(a for a in acts if "if" in a and a["then"][0].get("data", {}).get("rule") == "startup_grid_unknown")
c.true(unk["if"][0]["value_template"].strip() == "{{ not grid_known }}", "logs a grid that never came")
# the sweep script: every zone, then the water heater
aa = pkg.script("cdale_apply_all")["sequence"]
zs = aa[0]["repeat"]["for_each"]
c.eq(sorted(z["zone"] for z in zs), sorted(["upstairs_loft", "downstairs_kitchen", "upstairs_bedrooms",
                                            "downstairs_bedrooms", "a_frame", "basement"]), "every zone")
c.eq(aa[0]["repeat"]["sequence"][0]["action"], "script.hvac_apply_zone", "via hvac_apply_zone")
c.eq(aa[1]["event"], "cdale_startup_apply", "then the water heater")
c.true("cdale_startup_apply" in open(os.path.join(os.path.dirname(pkg.path), "water_heater_control.yaml")).read(),
       "the water heater listens for it")

# unique ids
ids = pkg.unique_ids()
c.true(all(ids) and len(ids) == len(set(ids)), "unique ids")
c.done()

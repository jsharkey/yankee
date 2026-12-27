"""cdale_halt.yaml and the halt gates in the other packages.  python3 -I test_cdale_halt.py"""
import glob, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import Checker, Package, World, truthy  # noqa: E402

PKG_DIR = os.path.dirname(HERE)
c = Checker("cdale_halt")
halt = Package("cdale_halt.yaml")
H = "input_boolean.cdale_halt_controls"
T = "input_boolean.cdale_halt_temperatures_entirely"
X = "input_boolean.cdale_halt_experiments"
F = "input_boolean.cdale_halt_temperature_tweaks"
ib = halt.doc["input_boolean"]
c.eq(sorted(ib), ["cdale_halt_controls", "cdale_halt_experiments", "cdale_halt_temperature_tweaks", "cdale_halt_temperatures_entirely"],
     "four switches")
for k, v in ib.items():
    c.true("initial" not in v, k + ": no initial, so HA restores it (never reset)")
c.eq([ib[k]["name"] for k in ("cdale_halt_controls", "cdale_halt_temperatures_entirely", "cdale_halt_temperature_tweaks",
                                "cdale_halt_experiments")],
     ["Halt automated controls", "Halt automated temperatures entirely", "Halt automated temperature tweaks", "Halt automated experiments"], "names")

# Nothing but a person changes them: no package writes to a halt switch.
for f in glob.glob(os.path.join(PKG_DIR, "*.yaml")):
    txt = open(f).read()
    for line in txt.splitlines():
        if "cdale_halt_" in line and ("turn_on" in line or "turn_off" in line or "toggle" in line):
            raise AssertionError(f"{os.path.basename(f)} writes a halt switch: {line}")
# HA only: no ESPHome node reads a halt.
ESPHOME = os.path.join(PKG_DIR, "..", "..", "esphome")
nodes = glob.glob(os.path.join(ESPHOME, "*.yaml")) + glob.glob(os.path.join(ESPHOME, "*", "*.yaml"))
c.true(len(nodes) > 10, "found the ESPHome nodes")
for f in nodes:
    c.true("cdale_halt" not in open(f).read(), os.path.relpath(f, ESPHOME) + ": no ESPHome node reads the halts")
# The temperature halt is the IR feed going unknown; the room sensors HA reads are never halted.
probes = open(os.path.join(PKG_DIR, "hvac_probes.yaml")).read()
c.eq(probes.count("cdale_halt_temperatures_entirely', 'on') else probe.f"), 1, "the feed state (shared anchor)")
for f in ("hvac_control.yaml", "alerts.yaml", "water_heater_model.yaml", "cdale_log.yaml"):
    txt = open(os.path.join(PKG_DIR, f)).read()
    c.true("sensor.hvac_temp_up_loft" not in txt and "sensor.hvac_temp_bsmt" not in txt and "'sensor.hvac_temp_' ~" not in txt,
           f + ": reads the room sensors, not the Follow Me feeds")
# Alerts never halt.
for f in ("alerts.yaml", "hvac_watchdog.yaml", "hvac_probes.yaml"):
    txt = open(os.path.join(PKG_DIR, f)).read()
    txt = txt[txt.index("\nautomation:"):] if f == "hvac_probes.yaml" else txt  # its feed does; its alerts don't
    c.true("cdale_halt" not in txt, f + ": alerts don't read the halts")

# the log
lg = halt.automation("cdale_halt_log")
c.eq(lg["triggers"][0]["entity_id"], [H, T, F, X], "logs all four")
d = lg["actions"][1]["data"]
for eid, to, act in ((H, "on", "halt"), (H, "off", "release"), (T, "on", "halt"), (F, "on", "halt")):
    st = {"state": to, "name": "x", "context": {"user_id": "u"}}
    v = {"trigger": {"entity_id": eid, "from_state": {"state": "off" if to == "on" else "on"}, "to_state": st}}
    w = World()
    v.update({k: w.value(t, variables=v) for k, t in lg["actions"][0]["variables"].items()})
    c.eq((w.render(d["rule"], variables=v), w.render(d["action"], variables=v)),
         ("halt_" + eid.split("cdale_halt_")[1], act), f"log {eid} {to}")
    c.eq(v["source"], "ui", "source ui")
    if to == "on":
        c.true({H: "controls left", T: "stop Follow Me", F: "no demand lift"}[eid] in w.render(d["why"], variables=v), f"why {eid}")

# ---------------------------------------------------------------- HVAC apply
hc = Package("hvac_control.yaml")
scr = hc.script("hvac_apply_zone")


def apply_vars(w, reason):
    v = {"area": "family", "zone": "upstairs_loft", "reason": reason, "prev_cap": None}
    for name, tpl in scr["variables"].items():
        v[name] = w.value(tpl, variables=v)
    return v


def hvac_world(halted, cur="heat", sp=68.0):
    w = World({H: "on" if halted else "off"})
    w.set("sensor.hvac_family_desired", "heat")
    w.a[("sensor.hvac_family_desired", "zones")] = {
        "upstairs_loft": {"hvac_mode": "heat", "setpoint": 68.0, "rule": "ongrid_occupied_heat"}}
    w.set("climate.upstairs_loft_heat_pump_ir", cur, temperature=sp)
    return w


gate = scr["sequence"][0]["value_template"]
for halted in (False, True):
    c.eq(truthy(hvac_world(halted).value(gate)), not halted, f"apply_zone gate, halted={halted}")
c.eq(truthy(World({H: "unavailable"}).value(gate)), True, "helper not loaded yet: not halted")
v = apply_vars(hvac_world(False), "startup")
c.eq((v["mode_differs"], v["sp_differs"]), (False, False), "startup: same state, nothing sent")
v = apply_vars(hvac_world(False), "resume")
c.eq((v["mode_differs"], v["sp_differs"]), (True, True), "resume: re-sent even if it looks the same")
w = hvac_world(False)
w.a[("sensor.hvac_family_desired", "zones")] = {"upstairs_loft": {"hvac_mode": "off", "setpoint": None, "rule": "zone_off"}}
w.set("climate.upstairs_loft_heat_pump_ir", "off")
v = apply_vars(w, "resume")
c.eq((v["mode_differs"], v["sp_differs"]), (True, False), "resume off: off re-sent")
c.eq(World().render(scr["sequence"][-1]["data"]["action"], variables=dict(v, reason="resume")), "resume", "logged as resume")

# the decision sensors start fresh on cdale_resume (id start)
trig = hc.block_of("hvac_family_desired")["trigger"]
c.true({"platform": "event", "event_type": "cdale_resume", "id": "start"} in trig, "hvac desired: fresh on resume")

# ---------------------------------------------------------------- targets reset / grid return
hs = Package("hvac_settings.yaml")
seq = hs.script("hvac_targets_reset")["sequence"]
c.eq(seq[0]["condition"], "template", "targets reset: gate first")
for halted in (False, True):
    c.eq(truthy(World({H: "on" if halted else "off"}).value(seq[0]["value_template"])), not halted,
         f"targets reset gate, halted={halted}")
gr = hs.automation("hvac_targets_grid_return")
c.true(any(H in (cd.get("value_template") or "") for cd in gr["conditions"]), "grid return gated")

# ---------------------------------------------------------------- water heater
wh = Package("water_heater_control.yaml")
ap = wh.automation("water_heater_apply")
conds = [cd["value_template"] for cd in ap["conditions"]]


def wh_ok(halted, desired, sw, trigger):
    w = World({H: "on" if halted else "off", "sensor.water_heater_desired": desired, "switch.water_heater": sw})
    return all(truthy(w.value(t, variables={"trigger": trigger})) for t in conds)


st = {"platform": "state", "from_state": None}
ev_resume = {"platform": "event", "event": {"data": {"reason": "resume"}}}
ev_start = {"platform": "event", "event": {"data": {"reason": "startup"}}}
c.eq(wh_ok(False, "on", "off", st), True, "differs: sent")
c.eq(wh_ok(True, "on", "off", st), False, "halted: nothing sent")
c.eq(wh_ok(False, "on", "on", st), False, "same: nothing")
c.eq(wh_ok(False, "on", "on", ev_start), False, "startup sweep: only what differs")
c.eq(wh_ok(False, "on", "on", ev_resume), True, "resume: re-sent even if the same")
c.eq(wh_ok(False, "off", "unknown", ev_resume), True, "resume: sent to a switch of unknown state")
c.eq(wh_ok(False, "off", "unavailable", ev_resume), False, "resume: not to an unavailable node")
c.eq(wh_ok(True, "on", "on", ev_resume), False, "resume while halted again: nothing")
act = [a for a in ap["actions"] if a.get("action") == "script.cdale_log"][0]["data"]["action"]
c.eq(World().render(act, variables={"trigger": ev_resume, "reassert": False, "want": "on"}), "resume", "wh logged resume")
n = 0
for _k, block, _e in wh.template_entities():
    if any(t.get("id") == "start" for t in block.get("triggers", [])):
        c.true({"trigger": "event", "event_type": "cdale_resume", "id": "start"} in block["triggers"],
               "water heater block fresh on resume")
        n += 1
c.true(n >= 4, "water heater blocks checked")

# ---------------------------------------------------------------- the startup pass doubles as the resume pass
cl = Package("cdale_log.yaml")
su = cl.automation("cdale_startup")
c.eq([t.get("id") for t in su["triggers"]], ["start", "resume"], "start + resume triggers")
c.eq((su["triggers"][1]["entity_id"], su["triggers"][1]["from"], su["triggers"][1]["to"]), (H, "on", "off"),
     "resume on release only")
c.eq(su["mode"], "queued", "a release during a start isn't dropped")
pr = su["variables"]["pass_reason"]
c.eq(World().render(pr, variables={"trigger": {"id": "resume"}}), "resume", "pass reason resume")
c.eq(World().render(pr, variables={"trigger": {"id": "start"}}), "startup", "pass reason startup")
acts = su["actions"]
c.eq(acts[0]["then"][0], {"event": "cdale_resume"}, "resume fires cdale_resume first")
hb = [a for a in acts if "if" in a and any(cd.get("entity_id") == H for cd in a["if"])]
c.eq(len(hb), 1, "halted branch")
c.true(any("stop" in x for x in hb[0]["then"]), "halted: stops before resetting or applying")
idx = acts.index(hb[0])
later = str(acts[idx + 1:])
c.true("hvac_targets_reset" in later and "cdale_apply_all" in later, "reset and apply come after the halt check")
c.true("hvac_targets_reset" not in str(acts[:idx]), "nothing reset before the halt check")
c.done()

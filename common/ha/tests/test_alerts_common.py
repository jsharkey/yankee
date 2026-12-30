"""problem.yaml, smoke.yaml and zigbee.yaml: which sensors count and for how long, what survives a restart
or an unavailable sensor, what is skipped, and which messages script.house_notify gets. Uses the jinja
harness next to this file.  Run: python -m pytest common/ha/tests"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import Package, World, Checker, This, truthy  # noqa: E402


def package(name):
    return Package(os.path.join(HERE, "..", "packages", name))


class House:
    """One package's sensor and automation, run together: update() renders the sensor, then the
    automation on its change, and returns the (title, message, tag) of each house_notify."""

    def __init__(self, pkg, sensor, automation, **world):
        self.ent, self.block = pkg.entity(sensor), pkg.block_of(sensor)
        self.auto, self.eid = pkg.automation(automation), "binary_sensor." + sensor
        self.w = World(**world)
        self.last = This("unknown", {})
        self.calls = []

    def update(self, minutes=0):
        w = self.w
        w.now += dt.timedelta(minutes=minutes)
        v = {}
        for k, t in (self.block.get("variables") or {}).items():
            v[k] = w.value(t, variables=v)
        attrs = w.attributes(self.ent, variables=v)
        w.set(self.eid, "on" if truthy(w.value(self.ent["state"], variables=v)) else "off", **attrs)
        return self.change(This(w.s[self.eid], attrs))

    def change(self, to):
        """The automation, on the sensor going from its last state to `to`."""
        v = {"trigger": {"from_state": self.last, "to_state": to}}
        self.last, self.calls = to, []
        if all(truthy(self.w.value(c["value_template"], variables=v)) for c in self.auto["conditions"]):
            self.run(self.auto["actions"], v)
        return [(c.get("title"), c["message"], c["data"]["tag"]) for c in self.calls]

    def run(self, steps, v):
        w = self.w
        for s in steps:
            if "variables" in s:
                for k, t in s["variables"].items():
                    v[k] = w.value(t, variables=v)
            elif "repeat" in s:
                for item in w.value(s["repeat"]["for_each"], variables=v):
                    self.run(s["repeat"]["sequence"], dict(v, repeat={"item": item}))
            elif "choose" in s:
                for ch in s["choose"]:
                    if all(truthy(w.value(c["value_template"], variables=v)) for c in ch["conditions"]):
                        self.run(ch["sequence"], v)
                        break
            else:
                assert s["action"] == "script.house_notify", s
                d = dict(s["data"])
                for k in ("title", "message"):
                    if k in d:
                        d[k] = w.render(d[k], variables=v)
                d["data"] = dict(d["data"], tag=w.render(d["data"]["tag"], variables=v))
                self.calls.append(d)


def test_problem():
    c = Checker("problem")
    h = House(package("problem.yaml"), "problem_detected", "problem_notify",
              devices={"bbq": {"name": "BBQ", "entities": ["binary_sensor.probe"]}},
              labels={"No notify": ["bbq", "binary_sensor.muted"]})

    def put(name, state, **a):
        h.w.set("binary_sensor." + name, state, **dict({"device_class": "problem", "friendly_name": name.title()}, **a))

    put("furnace", "on")
    put("probe", "on")
    put("muted", "on")
    put("own", "on", own_alert=True)
    put("door", "on", device_class="door")
    c.eq(h.update(4.9), [], "held for 5 min")
    c.eq(h.update(0.1), [("Problem: Furnace", "Furnace has reported a problem since 12:00 PM.", "problem_furnace")],
         "then sent; labelled, own_alert and other classes aren't")
    c.true("andon" not in h.calls[0], "no Andon colour")
    c.eq(h.w.a[(h.eid, "problems")], ["Furnace"], "names")
    c.eq(h.update(30), [], "never repeated, and it doesn't report itself")
    put("furnace", "unavailable")
    put("fridge", "on")
    c.eq([m[2] for m in h.update(5)], ["problem_fridge"], "each sensor has its own message; unavailable isn't over")
    put("furnace", "off")
    c.eq(h.update(1), [(None, "clear_notification", "problem_furnace")], "off: recalled, the other stays")
    put("blip", "on")
    h.update(3)
    put("blip", "off")
    c.eq(h.update(3), [], "a blip is ignored")
    # a restart: unavailable, the restored list, then the first check while the integration loads
    restored = h.last
    h.change(This("unavailable", {}))
    c.eq(h.change(restored), [], "the list being restored sends nothing")
    put("fridge", "unavailable")
    c.eq(h.update(0), [], "still listed while it loads")
    put("fridge", "on")
    c.eq(h.update(10), [], "not sent again after a restart")
    del h.w.s["binary_sensor.fridge"]
    c.eq(h.update(1), [(None, "clear_notification", "problem_fridge")], "a removed sensor is recalled")
    c.done()


def test_smoke():
    c = Checker("smoke")
    h = House(package("smoke.yaml"), "smoke_detected", "smoke_notify",
              devices={"dev": {"name": "Attic", "entities": ["binary_sensor.attic", "binary_sensor.attic_problem"]}},
              labels={"No notify": ["dev", "binary_sensor.broken"]})

    def put(name, state, cls="smoke"):
        h.w.set("binary_sensor." + name, state, device_class=cls, friendly_name=name.title())

    c.true("triggers" not in h.block, "updates at once, not on a timer")
    c.true(h.ent["device_class"] != "smoke", "doesn't watch itself")
    for n in ("attic", "hall", "broken"):
        put(n, "off")
    c.eq(h.update(), [], "quiet")
    put("broken", "on")
    put("co", "on", "carbon_monoxide")
    c.eq(h.update(), [], "the smoke entity labelled, and other classes: left out")
    put("attic", "on")
    c.eq(h.update(), [("SMOKE DETECTED", "Smoke alarm: Attic.", "smoke")], "at once, though its device is labelled")
    d = h.calls[0]
    c.eq((d["andon"], d["data"]["priority"], d["data"]["channel"], d["data"]["push"]["interruption-level"]),
         ("red", "high", "alarm_stream", "critical"), "urgent")
    put("attic", "unavailable")
    c.eq(h.update(), [], "a detector lost in an alarm isn't clear")
    put("hall", "on")
    c.eq([m[1] for m in h.update()], ["Smoke alarm: Attic, Hall."], "another joins: sent again")
    put("attic", "off")
    c.eq(h.update(), [], "one clears: nothing yet")
    h.last = This("unavailable", {})
    c.eq([m[1] for m in h.update()], ["Smoke alarm: Hall."], "still on after a restart: sent again")
    put("hall", "off")
    c.eq([m[1:] for m in h.update()], [("clear_notification", "smoke"),
         ("No smoke detector is in alarm any more.", "smoke_cleared")], "all clear: recalled, and said")
    c.true("andon" not in h.calls[1], "the all-clear is a normal message")
    c.done()


def test_zigbee():
    c = Checker("zigbee")
    pkg = package("zigbee.yaml")
    ents = {n: [f"sensor.{n}_power", f"switch.{n}"] for n in ("plug", "lamp")}
    h = House(pkg, "zigbee_device_offline", "zigbee_offline_notify",
              devices={n: {"name": n.title(), "entities": e} for n, e in ents.items()},
              integrations={"zha": sum(ents.values(), [])})

    def put(n, state=None):
        h.w.set(f"sensor.{n}_power", state or "5", device_class="power")
        h.w.set(f"switch.{n}", state or "on", friendly_name=n.title())
        for e in ents[n]:
            h.w.reported[e] = h.w.now

    put("plug")
    put("lamp")
    c.eq(h.update(1), [], "all fine")
    put("plug", "unavailable")
    put("lamp")
    c.eq(h.update(9), [], "held for 10 min")
    c.eq(h.w.s[h.eid], "on", "though the sensor is on at once, as before")
    c.eq(h.update(1), [("1 Zigbee device offline", "Not responding: Plug.", "zigbee_offline")], "one name per device")
    c.eq(h.update(21), [("2 Zigbee devices offline", "Not responding: Lamp, Plug.", "zigbee_offline")],
         "a quiet plug joins: the whole list")
    c.eq(h.update(1), [], "its age changing every minute isn't news")
    put("lamp")
    c.eq(h.update(1), [], "one back: nothing yet")
    zha, h.w.integrations = h.w.integrations, {}
    c.eq(h.update(1), [], "ZHA not loaded: the list is kept")
    h.w.integrations = zha
    h.w.changed = {e: h.w.now for e in h.w.changed}
    put("lamp")
    restored = h.last
    h.change(This("unavailable", {}))
    c.eq((h.change(restored), h.update(1)), ([], []), "a restart doesn't send it again")
    put("plug")
    c.eq(h.update(1), [(None, "clear_notification", "zigbee_offline")], "all back: recalled")

    for n in ("zigbee_device_offline", "critical_outlet_off"):
        c.eq(World().value(pkg.entity(n)["attributes"]["own_alert"]), True, f"{n} is left to its own alert")
    a = pkg.automation("critical_outlet_notify")
    c.eq([t["id"] for t in a["triggers"]], ["off", "more", "clear"], "YAML's off is quoted")

    def more(old, new):
        t = {"id": "more", "from_state": This("on", {"off_outlets": old}), "to_state": This("on", {"off_outlets": new})}
        return World().value(a["conditions"][0]["value_template"], variables={"trigger": t})

    c.eq((more(["A"], ["A", "B"]), more(["A", "B"], ["A"])), (True, False), "sent again for one more, not one fewer")
    c.done()

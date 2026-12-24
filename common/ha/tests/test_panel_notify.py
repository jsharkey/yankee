"""panel_notify.yaml: the queue (push, replace by tag, priority, answers from panels and phones, clear,
timeout, overflow, restart), the panel line format, the scripts' templates and the Andon repeat. Uses the
jinja harness next to this file.  Run: python -m pytest common/ha/tests"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from harness import Package, World, Checker  # noqa: E402

PKG = os.path.join(HERE, "..", "packages", "panel_notify.yaml")


def test_panel_notify():
    c = Checker("panel_notify")
    pkg = Package(PKG)
    S = "sensor.panel_notifications"
    ENT = pkg.entity("panel_notifications")
    BLOCK = pkg.block_of("panel_notifications")
    c.eq([t["id"] for t in BLOCK["triggers"]], ["push", "clear", "answered", "cleared", "tick", "start"], "triggers")
    c.eq(BLOCK["triggers"][2]["event_type"], "mobile_app_notification_action", "listens to the companion action event")
    c.eq(BLOCK["triggers"][3]["event_type"], "mobile_app_notification_cleared", "and the cleared event")
    c.true("actions" not in BLOCK, "no actions: the block variables render without awaiting (no races)")
    c.eq(sorted(ENT["attributes"]), ["panel", "queue", "recent"], "attributes")


    def fire(w, tid, data=None):
        """Run one trigger through the block's variables and the entity, and store the result in w."""
        v = {"trigger": {"id": tid, "event": {"data": data or {}}} if data is not None else {"id": tid}}
        for k, t in BLOCK["variables"].items():
            v[k] = w.value(t, variables=v)
        w.s[S] = str(w.value(ENT["state"], variables=v))
        for k, val in w.attributes(ENT, variables=v).items():
            w.a[(S, k)] = val
        return w


    def queue(w):
        return w.a.get((S, "queue")) or []


    def item(message, tag="", rank=1, expires=0, actions=(), andon=""):
        return {"message": message, "title": "", "tag": tag, "rank": rank, "expires": expires, "andon": andon,
                "actions": [{"action": a, "title": t} for a, t in actions]}


    def push(w, *a, **k):
        w.now += dt.timedelta(milliseconds=5)
        return fire(w, "push", {"item": item(*a, **k)})


    w = fire(World(), "start")
    c.eq((w.s[S], queue(w), w.a[(S, "panel")]), ("0", [], ""), "starts empty, panel present as ''")

    push(w, "Well on 20 min. Off?", "well", actions=[("OFF", "Shut off"), ("LEAVE", "Leave it")])
    h = queue(w)[0]
    c.true(h["id"].startswith("n") and h["seq"] > 0, "id and seq assigned")
    c.eq(w.a[(S, "panel")], h["id"] + "\n\nOFF\tShut off\nLEAVE\tLeave it\n\nWell on 20 min. Off?",
         "panel line format (an empty title line)")
    c.true(isinstance(w.a[(S, "panel")], str), "panel stays a string (not parsed as a literal)")

    push(w, "Grid back", "grid")
    w.now += dt.timedelta(milliseconds=5)
    fire(w, "push", {"item": dict(item("Battery low", "batt", rank=0), title="Power\tbank\nlow")})
    c.eq([i["tag"] for i in queue(w)], ["batt", "well", "grid"], "high priority first, then oldest")
    c.eq(w.a[(S, "panel")].split("\n")[1:], ["Power bank low", "", "Battery low"],
         "no actions: the id, the title (tabs and newlines flattened), an empty line, the message")

    # same tag: replaced in place with a new id
    old = [i for i in queue(w) if i["tag"] == "well"][0]
    push(w, "Well on 40 min. Off?", "well", actions=[("OFF2", "Shut off")])
    new = [i for i in queue(w) if i["tag"] == "well"][0]
    c.eq(([i["tag"] for i in queue(w)], new["seq"], new["message"]), (["batt", "well", "grid"], old["seq"], "Well on 40 min. Off?"),
         "replace keeps the place")
    c.true(new["id"] != old["id"], "replace gets a new id (a panel that answered the old one shows the new)")
    c.eq(w.a[(S, "recent")][-1]["why"], "replaced", "recent records why")

    # a panel answers by id; a stale id does nothing
    fire(w, "cleared", {"panel_notification_id": queue(w)[0]["id"], "tag": "batt", "source": "panel"})
    c.eq([i["tag"] for i in queue(w)], ["well", "grid"], "panel OK removes by id")
    before = list(queue(w))
    fire(w, "answered", {"panel_notification_id": "n1", "action": "OFF2", "tag": "well"})
    c.eq(queue(w), before, "a panel id that's gone removes nothing, even with a matching tag")
    # phones: Android by tag, iOS by action
    fire(w, "answered", {"action": "OFF2"})
    c.eq([i["tag"] for i in queue(w)], ["grid"], "iOS answer (action only) removes the message offering it")
    fire(w, "answered", {"action": "UNRELATED", "tag": "other"})
    c.eq([i["tag"] for i in queue(w)], ["grid"], "unrelated phone answers leave the queue alone")
    fire(w, "cleared", {"tag": "grid"})
    c.eq(queue(w), [], "Android swipe by tag")
    fire(w, "cleared", {})
    c.eq((w.s[S], w.a[(S, "panel")]), ("0", ""), "an empty cleared event is harmless")

    # clear_notification and timeouts
    push(w, "Temp", "tmp")
    fire(w, "clear", {"tag": "tmp"})
    c.eq(queue(w), [], "clear by tag")
    push(w, "Short", "short", expires=w.now.timestamp() + 90)
    fire(w, "tick")
    c.eq(len(queue(w)), 1, "not yet expired")
    w.now += dt.timedelta(minutes=2)
    fire(w, "tick")
    c.eq((queue(w), w.a[(S, "recent")][-1]["why"]), ([], "expired"), "expired on the tick")

    # overflow: the oldest of the lowest rank goes; recent keeps the last 10
    push(w, "keep", "hi", rank=0)
    for k in range(21):
        push(w, "m%d" % k, "m%d" % k)
    tags = [i["tag"] for i in queue(w)]
    c.eq((len(tags), tags[0], tags[1], tags[-1]), (20, "hi", "m2", "m20"), "QUEUE_MAX 20, oldest normal dropped")
    c.eq(len(w.a[(S, "recent")]), 8, "8 removed so far")
    for k in range(21, 25):
        push(w, "m%d" % k, "m%d" % k)
    c.eq([r["tag"] for r in w.a[(S, "recent")]][-3:], ["m3", "m4", "m5"], "overflow recorded")
    c.eq(len(w.a[(S, "recent")]), 10, "RECENT_MAX 10")
    c.eq(len(set(i["id"] for i in queue(w))), 20, "ids unique even within one millisecond")
    w2 = World(now=w.now)
    w2.s, w2.a = dict(w.s), dict(w.a)
    push(w2, "same ms", "x")  # w.now moved; force a collision on the next one
    w2.now -= dt.timedelta(milliseconds=5)
    push(w2, "same ms again", "y")
    c.eq(len(set(i["id"] for i in queue(w2))), len(queue(w2)), "a colliding id is bumped")

    # restart: empty again
    fire(w, "start")
    c.eq((w.s[S], queue(w), w.a[(S, "recent")], w.a[(S, "panel")]), ("0", [], [], ""), "HA start: nothing kept")

    # ---------------------------------------------------------------- the scripts' templates
    pn = pkg.script("panel_notify")
    ev = pn["sequence"][1]["else"][0]["event_data"]["item"]


    def render_item(message, data, title=None, andon=None):
        w = World()
        v = {"message": message, "title": title, "data": data, "andon": andon}
        for k, t in pn["sequence"][0]["variables"].items():
            v[k] = w.value(t, variables=v)
        return {k: w.value(t, variables=v) for k, t in ev.items()}, w


    it, w = render_item("Hi", {"actions": [{"action": "A", "title": "Yes"}, {"action": "URI", "title": "Open", "uri": "/"},
                                           {"action": "REPLY", "title": "Reply"}, {"action": "B"}, {"action": "C\tD", "title": "x\ny"},
                                           {"action": "E", "title": "4th"}]})
    c.eq(it["actions"], [{"action": "A", "title": "Yes"}, {"action": "B", "title": "B"}, {"action": "C D", "title": "x y"}],
         "URI/REPLY dropped, three at most, title defaults to the action, tabs/newlines flattened")
    c.eq((it["rank"], it["expires"], it["tag"], it["title"], it["andon"]), (1, 0, "", "", ""), "defaults")
    c.eq(render_item("Hi", {}, andon=" Blue ")[0]["andon"], "blue", "andon colour normalised")
    c.eq(render_item("Hi", {}, andon=[255, 0, 0])[0]["andon"], [255, 0, 0], "andon rgb kept")
    it, w = render_item("Hi", {"priority": "high", "timeout": 600, "tag": "t"}, "T")
    c.eq((it["rank"], it["tag"], it["title"]), (0, "t", "T"), "Android priority high")
    c.near(it["expires"], w.now.timestamp() + 600, 0.01, "timeout in seconds")
    c.eq(render_item("Hi", {"push": {"interruption-level": "time-sensitive"}})[0]["rank"], 0, "iOS time-sensitive")
    c.eq(render_item("Hi", {"push": {"interruption-level": "passive"}})[0]["rank"], 1, "iOS passive")
    c.eq(render_item("Hi", None)[0]["actions"], [], "no data")

    hn = pkg.script("house_notify")
    w = World()
    v = {"message": "m", "title": None, "data": {"actions": []}}
    c.true(w.value(hn["sequence"][0]["variables"]["payload"], variables=v)["tag"].startswith("house_"), "house_notify adds a tag")
    v = {"message": "m", "title": "", "data": {"tag": "mine"}}
    c.eq(w.value(hn["sequence"][0]["variables"]["payload"], variables=v), {"tag": "mine"}, "keeps a given tag")
    ifs = [t for t in hn["sequence"] if "if" in t]
    c.eq([t["if"][0]["value_template"] for t in ifs], ["{{ to_panels }}", "{{ to_pushover }}"], "panels, then Pushover, gated")
    c.eq(ifs[0]["then"][0]["action"], "script.panel_notify", "the panels (and the Andon) through panel_notify")
    c.eq(ifs[1]["then"][0]["data"]["variables"]["notify_action"], "notify.pushover", "Pushover: notify.pushover")
    c.true("house_notify_pushover" in pkg.doc.get("input_boolean", {}), "the Pushover helper is defined here")
    c.true("initial" not in pkg.doc["input_boolean"]["house_notify_pushover"], "and restored, not reset at start")
    hv = hn["sequence"][0]["variables"]

    def gates(message="m", andon=None, awake="on", pushover="on"):
        w = World()
        for e, st in (("input_boolean.house_awake", awake), ("input_boolean.house_notify_pushover", pushover)):
            if st is not None:
                w.s[e] = st
        v = {"message": message, "title": None, "data": {}, "andon": andon}
        for k in ("recall", "colour", "to_panels", "to_pushover"):
            v[k] = w.value(hv[k], variables=v)
        return v["to_panels"], v["to_pushover"]

    c.eq(gates(andon="blue"), (True, True), "awake, with an Andon: panels and Pushover")
    c.eq(gates(andon=" Blue "), (True, True), "the colour is normalised as panel_notify does")
    c.eq(gates(andon=[255, 0, 0]), (True, True), "an rgb Andon counts")
    c.eq(gates(), (False, True), "no Andon asked: phones and Pushover only")
    c.eq(gates(andon=""), (False, True), "an empty Andon is no Andon")
    c.eq(gates(andon="blue", awake="off"), (False, True), "asleep: no panels or Andon, Pushover still")
    c.eq(gates(andon="blue", awake=None), (True, True), "a house without house_awake counts as awake")
    c.eq(gates(andon="blue", pushover="off"), (True, False), "Pushover not configured: skipped")
    c.eq(gates(andon="blue", pushover=None), (True, False), "no Pushover helper state: skipped")
    c.eq(gates("clear_notification", awake="off"), (True, False), "a recall: the panels always, never Pushover")
    c.true(all(t.get("action") != "notify.house_phones" for t in hn["sequence"]), "no fixed phones group")

    # the Andon: its colour data, and the 30-min repeat counted from when the message was first queued
    af = pkg.script("andon_flash")
    cd = af["sequence"][0]["variables"]["colour_data"]
    BLUE = {"hs_color": [240, 100]}
    for col, want in (("blue", BLUE), ("RED", {"hs_color": [0, 100]}), ("white", {"hs_color": [0, 0]}),
                      ("nope", BLUE), (None, BLUE), ([300, -4, 12], {"rgb_color": [255, 0, 12]}), ([1, 2], BLUE)):
        c.eq(World().value(cd, variables={"colour": col}), want, f"andon colour {col!r}")
    c.eq(af["mode"], "single", "a flash in progress isn't restarted")
    # the dimmers swing between the extremes, six steps, starting with the one farther away
    loop = [t for t in af["sequence"] if "repeat" in t][0]["repeat"]
    c.eq(loop["count"], 5, "five 2-s steps")
    lv = loop["sequence"][0]["variables"]
    dim = {"up": ["light.low"], "down": ["light.high"], "toggle": ["light.plain"]}
    steps = []
    for i in range(1, 6):
        v = {"dim": dim, "repeat": {"index": i}}
        steps.append((World().value(lv["high"], variables=v), World().value(lv["low"], variables=v)))
    c.eq(steps, ([(["light.low"], ["light.high"]), (["light.high"], ["light.low"])] * 3)[:5],
         "below 50 %: 100, 1, 100, 1, 100; at 50 % or more: 1, 100, 1, 100, 1")
    acts = [b["then"][0] for b in loop["sequence"][1:4]]
    c.eq([(a["action"], a["target"]["entity_id"], a.get("data")) for a in acts],
         [("light.turn_on", "{{ high }}", {"brightness_pct": 100}), ("light.turn_on", "{{ low }}", {"brightness_pct": 1}),
          ("light.toggle", "{{ dim.toggle }}", None)], "high to 100 %, low to 1 %, on/off ones switched every step")
    # then put back, and any light that isn't back is sent it again
    back = af["sequence"][-1]["repeat"]["sequence"]
    c.eq((back[1]["then"][0]["action"], back[1]["then"][0]["data"]["entities"]), ("scene.apply", "{{ todo }}"), "then put back")
    L, OFF = "light.lamp", "light.off"
    modes = ["color_temp", "xy"]

    def light(state="on", **a):
        return World({L: state, OFF: "off"}, attrs={(L, k): v for k, v in dict(a, supported_color_modes=modes).items()})

    def saved_of(w):
        return w.value(af["sequence"][0]["variables"]["saved"], variables={"lights": [L, OFF], "rgb": [L, OFF]})

    white = dict(brightness=120, color_mode="color_temp", color_temp_kelvin=2700)
    was = saved_of(light(**white))
    c.eq(was, {L: dict(white, state="on"), OFF: {"state": "off"}}, "saved: on with its colour, and off")
    c.eq(saved_of(light(brightness=120, color_mode="color_temp", color_temp_kelvin=None))[L], dict(white, state="on"),
         "colour not known: a plain white, not the flash colour")

    def todo(w, i=2):
        return sorted(w.value(back[0]["variables"]["todo"], variables={"saved": was, "repeat": {"index": i}}))
    c.eq(todo(light(**white), 1), [L, OFF], "first every light, whatever HA thinks")
    c.eq(todo(light(**white)), [], "back: done")
    c.eq(todo(light(brightness=118, color_mode="color_temp", color_temp_kelvin=2710)), [], "rounding is fine")
    c.eq(todo(light(brightness=120, color_mode="xy", xy_color=(0.14, 0.05))), [L], "still blue: again")
    c.eq(todo(light("unavailable")), [L], "unavailable: again")
    w = light(**white)
    c.eq(sorted(w.value(back[0]["variables"]["todo"], variables={"saved": {L: {"state": "off"}}, "repeat": {"index": 2}})), [L],
         "was off, still on: again")
    xy = {L: {"state": "on", "color_mode": "xy", "xy_color": [0.5, 0.4]}}
    for now_xy, want in (((0.51, 0.4), []), ((0.14, 0.05), [L])):
        w = light(color_mode="xy", xy_color=now_xy)
        c.eq(sorted(w.value(back[0]["variables"]["todo"], variables={"saved": xy, "repeat": {"index": 3}})), want, f"xy {now_xy}")
    rep = pkg.automation("panel_notify_andon")
    t0 = dt.datetime(2026, 12, 15, 12, 0, 20, tzinfo=dt.timezone.utc)
    q = [dict(item("plain", "p"), id="n1", seq=t0.timestamp() - 3600),
         dict(item("wet", "w", andon="blue"), id="n2", seq=t0.timestamp()),
         dict(item("late", "l", andon="red"), id="n3", seq=t0.timestamp() + 600)]
    hits = []
    for minute in range(0, 95):
        now = t0.replace(second=0) + dt.timedelta(minutes=minute)
        col = World(attrs={(S, "queue"): q}, now=now).value(rep["variables"]["colour"])
        if col not in ("", []):
            hits.append((minute, col))
    c.eq(hits, [(31, "blue"), (41, "red"), (61, "blue"), (71, "red"), (91, "blue")],
         "every 30 min per message (on the first tick after), first in queue wins")
    c.eq([x["value_template"] for x in rep["conditions"]][-1], "{{ not is_state('input_boolean.house_awake', 'off') }}",
         "no repeats while the house is asleep")

    rs = pkg.script("panel_notify_respond")
    q = [{"id": "n5", "tag": "t", "title": "", "message": "m", "actions": [{"action": "A", "title": "Yes"}]}]
    w = World(attrs={(S, "queue"): q})
    for args, want in ((("n5", "A"), True), (("n5", ""), True), (("n5", "B"), False), (("n6", ""), False)):
        v = {"id": args[0], "action": args[1], "panel": "Upstairs"}
        for k, t in rs["sequence"][0]["variables"].items():
            v[k] = w.value(t, variables=v)
        c.eq(v["ok"], want, f"respond {args}")

    sync = pkg.automation("panel_notify_sync")
    w = World(attrs={(S, "queue"): q, (S, "recent"): [{"id": "n4", "tag": "old", "actions": ["Z"], "why": "answered", "at": 0}]})
    for data, want in (({"panel_notification_id": "n5"}, "t"), ({"action": "A"}, "t"), ({"tag": "t"}, "t"),
                       ({"action": "Z"}, "old"), ({"panel_notification_id": "n4"}, "old"), ({"tag": "other"}, ""),
                       ({"action": "Q"}, "")):
        c.eq(w.value(sync["variables"]["tag"], variables={"trigger": {"event": {"data": data}}}), want, f"sync tag {data}")
    c.done()

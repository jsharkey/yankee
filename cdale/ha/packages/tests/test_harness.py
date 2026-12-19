"""Self-test of the harness.  python3 -I test_harness.py"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "..", "..", "common", "ha", "tests")]  # harness.py
from harness import World, Checker, native, truthy  # noqa: E402

c = Checker("harness")
w = World({"sensor.a": "3.5", "sensor.b": "unavailable"}, attrs={("sun.sun", "elevation"): 12.5})
c.eq(w.value("{{ states('sensor.a') | float(0) * 2 }}"), 7.0)
c.eq(w.value("{{ states('sensor.b') | float(-1) }}"), -1.0)
c.eq(w.value("{{ has_value('sensor.b') }}"), False)
c.eq(w.value("{{ state_attr('sun.sun','elevation') }}"), 12.5)
c.eq(w.value("{{ {'a': 1, 'b': [1,2]} }}"), {"a": 1, "b": [1, 2]})
c.eq(w.value("{{ this.state }}", this=w.this("on")), "on")
c.eq(w.value("{{ iif(true, 'x', 'y') }}"), "x")
c.eq(w.value("{{ (now() - this.last_changed).total_seconds() }}", this=w.this("on")), 0.0)
c.eq(w.value("{{ [1, 5, 3] | max }}"), 5)
c.eq(w.value("{{ max(1, 5) }}"), 5)
c.eq(w.value("{{ sin(0) }}"), 0.0)
c.eq(truthy(w.render("{{ 3 > 2 }}")), True)
c.eq(native("off"), "off")
c.done()

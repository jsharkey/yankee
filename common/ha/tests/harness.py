"""A small stand-in for Home Assistant's template engine, for the package tests.

It renders the jinja in the HA packages (cdale/ha/packages/*.yaml, common/ha/packages/*.yaml, ...) with plain jinja2 plus the HA functions and filters
the packages use (states, is_state, state_attr, has_value, now, as_timestamp, float/int with
defaults, iif, to_json, the math functions, `this`, ...). It is not HA's engine, but it catches logic,
arithmetic and typo errors, and lets a test walk a trigger-based template through time by feeding its
own output back in as `this`.

Shared by every house's package tests (cdale/ha/packages/tests, common/ha/tests). A test puts this
folder on sys.path; Package("x.yaml") finds x.yaml in the parent of the calling test's folder (a
house's tests live in <house>/ha/packages/tests), and an absolute path is used as is.

Usage (see cdale/ha/packages/tests/test_*.py):

    from harness import Package, World
    pkg = Package("offgrid_core.yaml")
    ent = pkg.entity("offgrid_spare_power")           # by unique_id (or name)
    w = World({"sensor.18kpv_battery_soc": "99"}, attrs={("sun.sun", "elevation"): 30})
    w.now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    value = w.render(ent["state"], this=w.this(state="0", attributes={...}))
    native = w.value(ent["state"])                    # rendered, then parsed like HA (number/bool/list/dict)

Run every cdale test:  python3 -I cdale/ha/packages/tests/run_all.py
"""
import ast
import datetime as dt
import json
import math
import os

import jinja2
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
UTC = dt.timezone.utc


# ---------------------------------------------------------------- YAML loading (HA tags tolerated)
class _Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {"!tag": suffix, "value": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {"!tag": suffix, "value": loader.construct_sequence(node)}
    return {"!tag": suffix, "value": loader.construct_mapping(node)}


_Loader.add_multi_constructor("!", _tag)


def load_yaml(path):
    with open(path) as f:
        return yaml.load(f, Loader=_Loader)


def caller_pkg_dir():
    """The packages folder of the test calling into this module: the parent of its folder."""
    import inspect
    here = os.path.abspath(__file__)
    for frame in inspect.stack()[1:]:
        f = os.path.abspath(frame.filename)
        if f != here:
            return os.path.dirname(os.path.dirname(f))
    return os.path.dirname(HERE)


class Package:
    """A package file (relative: from the parent of the calling test's folder; or absolute), with
    lookups for its template entities, helpers, automations and scripts."""

    def __init__(self, filename):
        self.path = os.path.join(caller_pkg_dir(), filename)
        self.doc = load_yaml(self.path) or {}

    def template_entities(self):
        for block in self.doc.get("template", []) or []:
            for kind in ("sensor", "binary_sensor", "number", "select", "button", "switch"):
                for e in block.get(kind, []) or []:
                    yield kind, block, e

    def entity(self, key):
        """A template entity by unique_id or name."""
        for _kind, _block, e in self.template_entities():
            if e.get("unique_id") == key or e.get("name") == key:
                return e
        raise KeyError(key)

    def block_of(self, key):
        """The template block (with its triggers) holding an entity."""
        for _kind, block, e in self.template_entities():
            if e.get("unique_id") == key or e.get("name") == key:
                return block
        raise KeyError(key)

    def automation(self, key):
        for a in self.doc.get("automation", []) or []:
            if a.get("id") == key or a.get("alias") == key:
                return a
        raise KeyError(key)

    def script(self, key):
        return (self.doc.get("script") or {})[key]

    def unique_ids(self):
        ids = [e.get("unique_id") for _k, _b, e in self.template_entities()]
        ids += [a.get("id") for a in self.doc.get("automation", []) or []]
        return ids


# ---------------------------------------------------------------- the template world
def _num(v):
    if isinstance(v, bool):
        return False
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


_MISSING = object()


def _float(v, default=_MISSING):
    if _num(v):
        return float(v)
    if default is _MISSING:
        raise ValueError(f"float got invalid input {v!r} and no default was specified")
    return default


def _int(v, default=_MISSING, base=10):
    if _num(v):
        return int(float(v))
    if isinstance(v, str):
        try:
            return int(v, base)
        except ValueError:
            pass
    if default is _MISSING:
        raise ValueError(f"int got invalid input {v!r} and no default was specified")
    return default


def _round(v, precision=0, method="common", default=_MISSING):
    if not _num(v):
        if default is _MISSING:
            raise ValueError(f"round got invalid input {v!r}")
        return default
    v = float(v)
    if method == "floor":
        r = math.floor(v * 10 ** precision) / 10 ** precision
    elif method == "ceil":
        r = math.ceil(v * 10 ** precision) / 10 ** precision
    else:
        r = round(v, precision)
    return int(r) if precision == 0 else r


def _bool(v, default=_MISSING):
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "on", "yes", "1", "enable"):
        return True
    if s in ("false", "off", "no", "0", "disable", "none"):
        return False
    if default is _MISSING:
        raise ValueError(f"bool got invalid input {v!r}")
    return default


def _as_datetime(v, default=None):
    if isinstance(v, dt.datetime):
        return v
    if _num(v):
        return dt.datetime.fromtimestamp(float(v), UTC)
    try:
        d = dt.datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return default


def _as_timestamp(v, default=_MISSING):
    d = _as_datetime(v)
    if d is None:
        if default is _MISSING:
            raise ValueError(f"as_timestamp got invalid input {v!r}")
        return default
    return d.timestamp()


class This:
    def __init__(self, state=None, attributes=None, last_changed=None, last_updated=None, entity_id=None):
        self.state = state
        self.attributes = attributes or {}
        self.last_changed = last_changed
        self.last_updated = last_updated or last_changed
        self.entity_id = entity_id


class _StateObj:
    """What `states.sensor.x` or `expand()` gives in HA: state, attributes, last_changed."""

    def __init__(self, world, eid):
        self.entity_id = eid
        self.state = world.s.get(eid, "unknown")
        self.attributes = {k: v for (e, k), v in world.a.items() if e == eid}
        self.last_changed = world.changed.get(eid, world.now)
        self.last_updated = self.last_changed
        # last_reported: the last time the integration wrote the state, changed or not
        self.last_reported = world.reported.get(eid, self.last_updated)
        self.domain, self.object_id = eid.split(".", 1)
        self.name = self.attributes.get("friendly_name", self.object_id)


_COMPILED = {}  # template source -> compiled code, shared by every World


class World:
    """States, attributes and a clock. `s` maps entity_id -> state string, `a` maps
    (entity_id, attribute) -> value, `changed` maps entity_id -> last_changed datetime, `reported`
    entity_id -> last_reported (defaults to last_changed). The registries, for the templates that use
    them: `devices` maps device_id -> {"name", "entities"}, `labels` label -> [entity and device IDs],
    `integrations` integration -> [entity IDs]."""

    def __init__(self, states=None, attrs=None, now=None, changed=None, reported=None, devices=None,
                 labels=None, integrations=None):
        self.devices = dict(devices or {})
        self.labels = dict(labels or {})
        self.integrations = dict(integrations or {})
        self.s = dict(states or {})
        self.a = dict(attrs or {})
        self.changed = dict(changed or {})
        self.reported = dict(reported or {})
        self.now = now or dt.datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
        self.tz = UTC

    # state helpers
    def set(self, eid, state, **attrs):
        if self.s.get(eid) != str(state):
            self.changed[eid] = self.now
        self.s[eid] = str(state)
        for k, v in attrs.items():
            self.a[(eid, k)] = v

    def this(self, state=None, attributes=None, last_changed=None):
        return This(state, attributes, last_changed or self.now)

    # the engine
    def env(self, this=None, variables=None):
        w = self
        e = jinja2.Environment(extensions=["jinja2.ext.loopcontrols", "jinja2.ext.do"])

        states = _States(w)

        def device_entities(dev):
            return list(w.devices.get(dev, {}).get("entities", []))

        def device_id(eid):
            return next((d for d in w.devices if eid in device_entities(d)), None)

        def device_attr(dev, k):
            return w.devices.get(dev, {}).get(k)

        def label_entities(label):
            return [x for x in w.labels.get(label, []) if x not in w.devices]

        def label_devices(label):
            return [x for x in w.labels.get(label, []) if x in w.devices]

        def integration_entities(name):
            return list(w.integrations.get(name, []))

        def is_state(eid, v):
            st = w.s.get(eid, "unknown")
            return st in v if isinstance(v, (list, tuple)) else st == v

        def state_attr(eid, k):
            return w.a.get((eid, k))

        def is_state_attr(eid, k, v):
            return w.a.get((eid, k)) == v

        def has_value(eid):
            return eid in w.s and w.s[eid] not in ("unknown", "unavailable", "", None)

        def iif(cond, t=True, f=False, none=_MISSING):
            if cond is None and none is not _MISSING:
                return none
            return t if cond else f

        def expand(*eids):
            # like HA: an entity that doesn't exist expands to nothing
            out = []
            for x in eids:
                for y in (x if isinstance(x, (list, tuple)) else [x]):
                    if isinstance(y, str):
                        if y in w.s:
                            out.append(_StateObj(w, y))
                    else:
                        out.append(y)
            return out

        def today_at(s="00:00"):
            h, m, *rest = [int(p) for p in s.split(":")]
            return w.now.astimezone(w.tz).replace(hour=h, minute=m, second=rest[0] if rest else 0, microsecond=0)

        def as_local(d):
            return d.astimezone(w.tz)

        def timestamp_custom(ts, fmt="%Y-%m-%d %H:%M:%S", local=True, default=_MISSING):
            d = _as_datetime(ts)
            if d is None:
                return default
            return (d.astimezone(w.tz) if local else d.astimezone(UTC)).strftime(fmt)

        def to_json(v, sort_keys=False, ensure_ascii=False, **kw):
            return json.dumps(v, sort_keys=sort_keys, ensure_ascii=ensure_ascii, default=str)

        def _min(*a, **kw):
            return min(*a) if len(a) > 1 else min(a[0])

        def _max(*a, **kw):
            return max(*a) if len(a) > 1 else max(a[0])

        g = dict(
            states=states, is_state=is_state, state_attr=state_attr, is_state_attr=is_state_attr,
            has_value=has_value, iif=iif, expand=expand, today_at=today_at,
            now=lambda: w.now.astimezone(w.tz), utcnow=lambda: w.now.astimezone(UTC),
            as_timestamp=_as_timestamp, as_datetime=_as_datetime, as_local=as_local,
            timedelta=dt.timedelta, timestamp_custom=timestamp_custom,
            float=_float, int=_int, bool=_bool, min=_min, max=_max, abs=abs,
            sin=math.sin, cos=math.cos, tan=math.tan, asin=math.asin, acos=math.acos, atan=math.atan,
            atan2=math.atan2, sqrt=math.sqrt, log=lambda v, b=math.e: math.log(v, b),
            pi=math.pi, e=math.e, tau=math.tau, inf=math.inf,
            device_entities=device_entities, device_id=device_id, device_attr=device_attr,
            label_entities=label_entities, label_devices=label_devices,
            integration_entities=integration_entities,
            is_number=_num, this=this if this is not None else This(), range=range,
        )
        g.update(variables or {})
        e.globals.update(g)
        e.filters.update(
            float=_float, int=_int, round=_round, bool=_bool, iif=iif,
            to_json=to_json, from_json=json.loads, is_defined=lambda v: v is not None,
            as_timestamp=_as_timestamp, as_datetime=_as_datetime, as_local=as_local,
            timestamp_custom=timestamp_custom, has_value=has_value, is_number=_num,
            sin=math.sin, cos=math.cos, tan=math.tan, sqrt=math.sqrt, abs=abs,
            log=lambda v, b=math.e: math.log(v, b), states=states, state_attr=state_attr,
            device_entities=device_entities, device_id=device_id, device_attr=device_attr,
            multiply=lambda v, k: float(v) * k, median=lambda v: sorted(v)[len(v) // 2] if len(v) % 2
            else (sorted(v)[len(v) // 2 - 1] + sorted(v)[len(v) // 2]) / 2,
            average=lambda v: sum(v) / len(v),
        )
        e.tests.update(is_number=_num, is_state=is_state, has_value=has_value,
                       match=lambda v, p: __import__("re").match(p, str(v)) is not None,
                       search=lambda v, p: __import__("re").search(p, str(v)) is not None,
                       contains=lambda seq, v: v in seq, list=lambda v: isinstance(v, list))
        return e

    def render(self, template, this=None, variables=None):
        """Render to a string, like HA does before parsing."""
        if not isinstance(template, str):
            return str(template)
        env = self.env(this, variables)
        if template not in _COMPILED:  # compiling is nearly all the cost, and it only depends on the source
            _COMPILED[template] = env.compile(template)
        return env.template_class.from_code(env, _COMPILED[template], env.make_globals(None)).render().strip()

    def value(self, template, this=None, variables=None):
        """Render and parse like HA's native types: numbers, bools, lists, dicts, None."""
        return native(self.render(template, this, variables))

    def attributes(self, ent, this=None, variables=None):
        """Render every attribute template of an entity into native values."""
        return {k: self.value(v, this, variables) for k, v in (ent.get("attributes") or {}).items()}


class _States:
    """`states('sensor.x')`, `states.sensor.x`, and iterating over `states.sensor`."""

    def __init__(self, w):
        self._w = w

    def __call__(self, eid=None, rounded=False, with_unit=False):
        return self if eid is None else self._w.s.get(eid, "unknown")

    def __getattr__(self, domain):
        w = self._w

        class D:
            def __getattr__(self, obj):
                return _StateObj(w, f"{domain}.{obj}")

            def __iter__(self):
                return iter([_StateObj(w, e) for e in list(w.s) if e.startswith(domain + ".")])
        return D()


def native(s):
    """HA's result parsing: a rendered string that looks like a Python literal becomes that literal."""
    t = s.strip()
    if t == "":
        return ""
    low = t.lower()
    if low in ("true", "false"):
        return low == "true"
    if low == "none":
        return None
    try:
        return ast.literal_eval(t)
    except (ValueError, SyntaxError):
        pass
    try:
        return json.loads(t)
    except ValueError:
        return t


def truthy(v):
    """How a template binary_sensor reads its rendered state."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "on", "yes", "1", "open", "home")


class Checker:
    """A tiny assertion counter so each test can print `ok: N checks`."""

    def __init__(self, name):
        self.name, self.n = name, 0

    def eq(self, got, want, msg=""):
        assert got == want, f"{msg}: got {got!r}, want {want!r}"
        self.n += 1

    def near(self, got, want, tol, msg=""):
        assert abs(float(got) - float(want)) <= tol, f"{msg}: got {got!r}, want {want!r} ± {tol}"
        self.n += 1

    def true(self, cond, msg=""):
        assert cond, msg
        self.n += 1

    def done(self):
        print(f"{self.name}: ok, {self.n} checks")


def repeat_hours(due_template, entity, on_state, start, variables=None, hours=9, others=None):
    """Run a 2-h repeat's `due` template on every 10-min time_pattern tick (fired a few ms late) for
    `hours` after `entity` went to `on_state` at `start`; return the hours-on at each tick it was due."""
    hits = []
    tick = start.replace(minute=start.minute - start.minute % 10, second=0, microsecond=0) + dt.timedelta(minutes=10)
    while tick < start + dt.timedelta(hours=hours):
        states = dict(others or {}, **{entity: on_state})
        w = World(states, now=tick + dt.timedelta(milliseconds=3),
                  changed={e: start for e in states})
        if entity in (w.value(due_template, variables=variables) or []):
            hits.append((tick - start).total_seconds() / 3600)
        tick += dt.timedelta(minutes=10)
    return hits

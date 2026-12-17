#!/usr/bin/env python3
"""Put the "AI" label on everything the YAML packages in this repo define in Home Assistant.

HA has no `labels:` key in YAML: a label lives in the entity registry, so it has to be set on the
running instance. This reads the packages, works out each item's registry entry (by its platform and
unique_id), and adds the label over HA's websocket API. Existing labels are kept.

    pip install websockets pyyaml
    export HA_URL=http://homeassistant.local:8123 HA_TOKEN=<long-lived access token>
    python3 misc/ha_ai_label.py cdale/ha_packages/*.yaml            # dry run: what would change
    python3 misc/ha_ai_label.py cdale/ha_packages/*.yaml --apply    # do it

With no files given, it lists (offline) every labelable item in every package in the repo, and the
items that can't take a label because they have no id/unique_id.

The label must already exist in HA (Settings > Areas, labels & zones > Labels); it is matched by name,
case-insensitively. Pass only the packages deployed on that HA instance: the others are reported as
missing from its registry.

What gets the label: automations (by `id`), scripts, input_* helpers, counters, timers, schedules,
scenes (by `id`), template entities, and platform entities (`sensor: - platform: integration`, ...)
and utility meters with a `unique_id`. ESPHome nodes are not touched.
"""

import argparse
import asyncio
import glob
import json
import os
from pathlib import Path
import sys

import yaml

REPO = Path(__file__).resolve().parent.parent
PACKAGE_GLOBS = ("*/ha_packages/*.yaml", "ha/packages/*.yaml")
LABEL_NAME = "AI"

# Helpers keyed by object id; the key is the unique_id.
KEYED = ("script", "input_boolean", "input_number", "input_text", "input_select", "input_datetime",
         "input_button", "counter", "timer", "schedule", "utility_meter")
# List-of-dicts domains whose items carry an `id`.
LISTED = ("automation", "scene")
TEMPLATE_KINDS = ("sensor", "binary_sensor", "number", "select", "button", "switch", "image",
                  "light", "fan", "cover", "lock", "vacuum", "weather", "alarm_control_panel",
                  "event", "update")


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def items(path):
    """Yield (platform, unique_id, description) for each labelable item; unique_id None if missing."""
    doc = yaml.load(Path(path).read_text(), Loader=_Loader) or {}
    for domain in LISTED:
        for a in doc.get(domain) or []:
            yield domain, a.get("id"), f"{domain} {a.get('alias') or a.get('name') or a.get('id')}"
    for domain in KEYED:
        for key, conf in (doc.get(domain) or {}).items():
            uid = key
            if domain == "utility_meter":
                uid = (conf or {}).get("unique_id")
            yield domain, uid, f"{domain}.{key}"
    for block in doc.get("template") or []:
        prefix = block.get("unique_id")
        for kind in TEMPLATE_KINDS:
            for e in block.get(kind) or []:
                uid = e.get("unique_id")
                if uid and prefix:
                    uid = f"{prefix}-{uid}"
                yield "template", uid, f"template {kind} {e.get('name') or uid}"
    for domain, conf in doc.items():
        if domain in LISTED or domain in KEYED or domain == "template" or not isinstance(conf, list):
            continue
        for e in conf:
            if isinstance(e, dict) and "platform" in e:
                yield e["platform"], e.get("unique_id"), f"{domain} {e['platform']} {e.get('name')}"


def collect(paths):
    want, missing = {}, []
    for p in paths:
        rel = os.path.relpath(p, REPO)
        for platform, uid, desc in items(p):
            if uid:
                want[(platform, str(uid))] = f"{rel}: {desc}"
            else:
                missing.append(f"{rel}: {desc}")
    return want, missing


async def ws_call(ws, msg_id, **msg):
    await ws.send(json.dumps({"id": msg_id, **msg}))
    while True:
        r = json.loads(await ws.recv())
        if r.get("id") == msg_id:
            if not r.get("success"):
                sys.exit(f"HA refused {msg['type']}: {r.get('error')}")
            return r["result"]


async def label(want, apply):
    import websockets

    url = os.environ.get("HA_URL", "http://homeassistant.local:8123").rstrip("/")
    token = os.environ.get("HA_TOKEN") or sys.exit("set HA_TOKEN to a long-lived access token")
    ws_url = url.replace("https://", "wss://").replace("http://", "ws://") + "/api/websocket"
    async with websockets.connect(ws_url, max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(await ws.recv()).get("type") != "auth_ok":
            sys.exit("HA rejected the token")
        n = iter(range(1, 1 << 30))
        labels = await ws_call(ws, next(n), type="config/label_registry/list")
        match = [lb for lb in labels if lb["name"].casefold() == LABEL_NAME.casefold()]
        if not match:
            sys.exit(f'no label named "{LABEL_NAME}" in HA; create it first')
        label_id = match[0]["label_id"]
        entries = await ws_call(ws, next(n), type="config/entity_registry/list")
        by_key = {(e["platform"], e["unique_id"]): e for e in entries if e.get("unique_id")}
        changed = 0
        for key, where in sorted(want.items(), key=lambda kv: kv[1]):
            e = by_key.get(key)
            if not e:
                print(f"not in HA's registry: {where} ({key[0]} {key[1]})")
                continue
            if label_id in e.get("labels", []):
                continue
            changed += 1
            print(f"{'label' if apply else 'would label'} {e['entity_id']}  ({where})")
            if apply:
                await ws_call(ws, next(n), type="config/entity_registry/update",
                              entity_id=e["entity_id"], labels=sorted({*e.get("labels", []), label_id}))
        print(f"{changed} {'labelled' if apply else 'to label (dry run; --apply to write)'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="package YAML files deployed on this HA instance")
    ap.add_argument("--apply", action="store_true", help="write the labels (default: dry run)")
    a = ap.parse_args()
    if not a.files:
        paths = sorted(p for g in PACKAGE_GLOBS for p in glob.glob(str(REPO / g)))
        want, missing = collect(paths)
        for key, where in sorted(want.items(), key=lambda kv: kv[1]):
            print(f"{where}  ->  {key[0]} {key[1]}")
        for m in missing:
            print(f"NO ID, can't be labelled: {m}")
        sys.exit(1 if missing else 0)
    want, missing = collect(a.files)
    for m in missing:
        print(f"NO ID, can't be labelled: {m}")
    asyncio.run(label(want, a.apply))


if __name__ == "__main__":
    main()

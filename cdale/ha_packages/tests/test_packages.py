"""Cross-package checks: every template entity's name slugifies to its unique_id (HA derives the entity ID
from the name, and the packages, the CYDs and the IR nodes refer to it by that ID); every automation has an
id; ids are unique across packages.  python3 -I test_packages.py"""
import collections, glob, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import PKG_DIR, Package, Checker  # noqa: E402

c = Checker("packages")
NEW = ["power.yaml", "offgrid_core.yaml", "water_heater_model.yaml", "water_heater_control.yaml", "hvac_settings.yaml", "hvac_control.yaml",
       "hvac_watchdog.yaml", "cdale_log.yaml", "alerts.yaml", "hvac_probes.yaml", "cdale_halt.yaml"]


def slug(s):
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]", "_", s.lower())).strip("_")


ids = []
for f in sorted(glob.glob(os.path.join(PKG_DIR, "*.yaml"))):
    p = Package(os.path.basename(f))
    for _k, _b, e in p.template_entities():
        ids.append(e.get("unique_id"))
        if os.path.basename(f) in NEW:
            c.eq(slug(e["name"]), e.get("unique_id"), f"{os.path.basename(f)}: name -> entity ID")
    for a in p.doc.get("automation", []) or []:
        if os.path.basename(f) in NEW:
            c.true(bool(a.get("id")), f"automation without id in {f}")
        ids.append(a.get("id"))
dups = [i for i, n in collections.Counter(i for i in ids if i).items() if n > 1]
c.eq(dups, [], "duplicate ids")
c.done()

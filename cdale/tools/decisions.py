"""Read the cdale decision log (JSON Lines from cdale/ha/packages/cdale_log.yaml) into pandas and print
a season summary: a timeline, counts per rule, time in each mode, heat/cool switches per day, and
water-heater kWh in the 4-9 PM window.

    python3 -I decisions.py decisions.jsonl [--since 2026-12-01] [--until 2027-03-01] [--timeline 40]
                                            [--controller hvac] [--csv out.csv]

Lines that aren't JSON (the File notifier's header and its line of dashes) are skipped.
The snapshot (`snap`) is flattened into columns such as snap.bat.soc and snap.areas.family.mode.
"""
import argparse
import json
import sys

import pandas as pd

PEAK = (16, 21)          # 4-9 PM, local time of the records
ELEMENT_KW = 5.35        # water-heater element


def load(path):
    """Every JSON record in the file, flattened; a `t` column holds the parsed timestamp."""
    rows, skipped = [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                skipped += 1
                continue
            if isinstance(r, dict) and "ts" in r:
                rows.append(r)
            else:
                skipped += 1
    if not rows:
        return pd.DataFrame(), skipped
    df = pd.json_normalize(rows, sep=".")
    # keep local wall-clock time (the 4-9 PM window is local); offsets may change with DST
    df["t"] = pd.to_datetime(df["ts"].str.slice(0, 19), errors="coerce")
    df = df.dropna(subset=["t"]).sort_values("t").reset_index(drop=True)
    return df, skipped


def col(df, name):
    return df[name] if name in df.columns else pd.Series([None] * len(df), index=df.index)


def timeline(df, n):
    d = df[df["controller"] != "snapshot"]
    cols = [c for c in ("t", "ver", "controller", "area", "zone", "rule", "action", "from", "to", "why") if c in d]
    print(f"\n== timeline (last {n} of {len(d)} decisions) ==")
    with pd.option_context("display.max_colwidth", 80, "display.width", 200):
        print(d[cols].tail(n).to_string(index=False))


def counts(df):
    d = df[df["controller"] != "snapshot"]
    print("\n== records per controller and rule ==")
    print(d.groupby(["controller", "rule"]).size().rename("n").to_string())
    if "ver" in d:
        print("\n== records per policy version ==")
        print(d.groupby("ver").size().rename("n").to_string())


def time_in_mode(df):
    """Hours each area spent in each applied mode, from the snapshot's areas.<area>.mode, each sample held
    until the next record (gaps over 30 min aren't counted)."""
    areas = sorted({c.split(".")[2] for c in df.columns if c.startswith("snap.areas.") and c.endswith(".mode")})
    if not areas:
        return
    dt = df["t"].diff().shift(-1).dt.total_seconds().div(3600)
    dt = dt.where(dt <= 0.5, 0).fillna(0)
    print("\n== hours in each mode, per area ==")
    out = {}
    for a in areas:
        m = df[f"snap.areas.{a}.mode"]
        out[a] = dt[m.notna()].groupby(m[m.notna()]).sum().round(1)
    print(pd.DataFrame(out).fillna(0).to_string())


def switches_per_day(df):
    """Heat <-> cool switches per area per day, from hvac decisions whose from/to are opposite modes."""
    d = df[(df["controller"] == "hvac") & col(df, "area").notna()]
    if d.empty or "from" not in d or "to" not in d:
        return
    flip = d[d["from"].isin(["heat", "cool"]) & d["to"].isin(["heat", "cool"]) & (d["from"] != d["to"])]
    flip = flip.drop_duplicates(subset=["t", "area"])          # one per area, not one per zone
    print("\n== heat <-> cool switches per day ==")
    if flip.empty:
        print("(none)")
        return
    t = flip.groupby([flip["t"].dt.date, "area"]).size().unstack(fill_value=0)
    print(t.to_string())
    days = max(1.0, (df["t"].max() - df["t"].min()).total_seconds() / 86400)
    print(f"mean per day over {days:.1f} days: " + ", ".join(f"{a} {t[a].sum() / days:.2f}" for a in t.columns))


def water_heater_peak(df):
    """Water-heater kWh inside 4-9 PM per day, from the snapshot's measured element power (wh.w),
    each sample held until the next record (gaps over 30 min aren't counted)."""
    if "snap.wh.w" not in df:
        return
    w = pd.to_numeric(df["snap.wh.w"], errors="coerce").fillna(0)
    dt = df["t"].diff().shift(-1).dt.total_seconds().div(3600)
    dt = dt.where(dt <= 0.5, 0).fillna(0)
    kwh = w / 1000 * dt
    peak = df["t"].dt.hour.between(PEAK[0], PEAK[1] - 1)
    day = df["t"].dt.date
    t = pd.DataFrame({"peak_kwh": kwh[peak].groupby(day[peak]).sum(), "all_kwh": kwh.groupby(day).sum()}).fillna(0)
    print("\n== water heater kWh per day (4-9 PM and all day; 10-min samples, approximate) ==")
    print(t.round(2).to_string())
    print(f"total: {t.peak_kwh.sum():.1f} kWh in 4-9 PM of {t.all_kwh.sum():.1f} kWh "
          f"({100 * t.peak_kwh.sum() / max(t.all_kwh.sum(), 1e-9):.0f}%)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--timeline", type=int, default=40, help="decisions to show in the timeline")
    ap.add_argument("--controller", help="only this controller (snapshots are kept for the summaries)")
    ap.add_argument("--csv", help="also write the flattened table here")
    a = ap.parse_args(argv)
    df, skipped = load(a.path)
    if df.empty:
        print(f"no records ({skipped} non-JSON lines skipped)")
        return 1
    if a.since:
        df = df[df["t"] >= pd.Timestamp(a.since)]
    if a.until:
        df = df[df["t"] < pd.Timestamp(a.until)]
    if a.controller:
        df = df[(df["controller"] == a.controller) | (df["controller"] == "snapshot")]
    print(f"{len(df)} records, {df['t'].min()} to {df['t'].max()}; {skipped} non-JSON lines skipped")
    timeline(df, a.timeline)
    counts(df)
    time_in_mode(df)
    switches_per_day(df)
    water_heater_peak(df)
    if a.csv:
        df.to_csv(a.csv, index=False)
        print(f"\nwrote {a.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

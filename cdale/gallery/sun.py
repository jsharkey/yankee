"""Solar elevation (NOAA approximation), good to a fraction of a degree.

Used only to tell night from twilight from day, so precision is not critical.
"""
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# The camera site is deliberately not in the repo. Defaults come from, in order:
#   environment GALLERY_LAT / GALLERY_LON, or
#   site.local.json next to this file (gitignored): {"lat": .., "lon": .., "root": ".."}
# and --lat/--lon on the command line override both.
LOCAL_CONFIG = Path(__file__).resolve().parent / 'site.local.json'


def _local(key):
    env = os.environ.get('GALLERY_' + key.upper())
    if env:
        return env
    try:
        return json.loads(LOCAL_CONFIG.read_text()).get(key)
    except (OSError, ValueError):
        return None


_lat, _lon = _local('lat'), _local('lon')
DEFAULT_LAT = float(_lat) if _lat is not None else None
DEFAULT_LON = float(_lon) if _lon is not None else None


def elevation(when: datetime, lat: float = DEFAULT_LAT, lon: float = DEFAULT_LON) -> float:
    """Sun elevation in degrees for an aware datetime."""
    t = when.astimezone(timezone.utc)
    # Julian century from J2000.
    jd = (t - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400.0 + 2451545.0
    jc = (jd - 2451545.0) / 36525.0

    geom_mean_long = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360
    geom_mean_anom = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
    ecc = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)
    m = math.radians(geom_mean_anom)
    eq_ctr = (math.sin(m) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
              + math.sin(2 * m) * (0.019993 - 0.000101 * jc)
              + math.sin(3 * m) * 0.000289)
    true_long = geom_mean_long + eq_ctr
    app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(125.04 - 1934.136 * jc))
    mean_obliq = 23 + (26 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60) / 60
    obliq = mean_obliq + 0.00256 * math.cos(math.radians(125.04 - 1934.136 * jc))
    decl = math.degrees(math.asin(math.sin(math.radians(obliq)) * math.sin(math.radians(app_long))))

    y = math.tan(math.radians(obliq / 2)) ** 2
    l0 = math.radians(geom_mean_long)
    eq_time = 4 * math.degrees(
        y * math.sin(2 * l0) - 2 * ecc * math.sin(m) + 4 * ecc * y * math.sin(m) * math.cos(2 * l0)
        - 0.5 * y * y * math.sin(4 * l0) - 1.25 * ecc * ecc * math.sin(2 * m))

    minutes = t.hour * 60 + t.minute + t.second / 60
    true_solar = (minutes + eq_time + 4 * lon) % 1440
    hour_angle = true_solar / 4 - 180 if true_solar >= 0 else true_solar / 4 + 180
    lat_r, decl_r = math.radians(lat), math.radians(decl)
    cos_zen = (math.sin(lat_r) * math.sin(decl_r)
               + math.cos(lat_r) * math.cos(decl_r) * math.cos(math.radians(hour_angle)))
    zen = math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))
    return 90 - zen


def elevation_array(unix_seconds, lat: float = DEFAULT_LAT, lon: float = DEFAULT_LON):
    """elevation() for an array of POSIX timestamps (seconds), vectorised."""
    u = np.asarray(unix_seconds, dtype=np.float64)
    jd = u / 86400.0 + 2440587.5
    jc = (jd - 2451545.0) / 36525.0
    geom_mean_long = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360
    geom_mean_anom = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
    ecc = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)
    m = np.radians(geom_mean_anom)
    eq_ctr = (np.sin(m) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
              + np.sin(2 * m) * (0.019993 - 0.000101 * jc)
              + np.sin(3 * m) * 0.000289)
    true_long = geom_mean_long + eq_ctr
    app_long = true_long - 0.00569 - 0.00478 * np.sin(np.radians(125.04 - 1934.136 * jc))
    mean_obliq = 23 + (26 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60) / 60
    obliq = mean_obliq + 0.00256 * np.cos(np.radians(125.04 - 1934.136 * jc))
    decl = np.degrees(np.arcsin(np.sin(np.radians(obliq)) * np.sin(np.radians(app_long))))
    y = np.tan(np.radians(obliq / 2)) ** 2
    l0 = np.radians(geom_mean_long)
    eq_time = 4 * np.degrees(
        y * np.sin(2 * l0) - 2 * ecc * np.sin(m) + 4 * ecc * y * np.sin(m) * np.cos(2 * l0)
        - 0.5 * y * y * np.sin(4 * l0) - 1.25 * ecc * ecc * np.sin(2 * m))
    minutes = (u % 86400) / 60
    true_solar = (minutes + eq_time + 4 * lon) % 1440
    hour_angle = true_solar / 4 - 180
    lat_r, decl_r = np.radians(lat), np.radians(decl)
    cos_zen = (np.sin(lat_r) * np.sin(decl_r)
               + np.cos(lat_r) * np.cos(decl_r) * np.cos(np.radians(hour_angle)))
    return 90 - np.degrees(np.arccos(np.clip(cos_zen, -1.0, 1.0)))

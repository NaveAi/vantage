"""Solar position, shadow geometry, and geodesic measure.

Solar position follows the SunCalc / Jean Meeus approximation used by
in-browser shadow tools: mean anomaly, equation of center, ecliptic
longitude, then hour angle to azimuth and altitude. It is typically well
within a degree of the NOAA solar calculator. Azimuth is converted to a
compass bearing (0° = north, clockwise). Shadow bearing is the opposite
direction. Shadow length ratio is cot(elevation) for a vertical object.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

_RAD = math.pi / 180.0
_DAY_MS = 86_400_000.0
_J1970 = 2_440_588.0
_J2000 = 2_451_545.0
_E = _RAD * 23.4397
_EARTH_RADIUS_M = 6_371_008.8


def _to_days(when: datetime) -> float:
    when = when.astimezone(timezone.utc)
    millis = when.timestamp() * 1000.0
    julian = millis / _DAY_MS - 0.5 + _J1970
    return julian - _J2000


def _right_ascension(lam: float, beta: float) -> float:
    return math.atan2(math.sin(lam) * math.cos(_E) - math.tan(beta) * math.sin(_E), math.cos(lam))


def _declination(lam: float, beta: float) -> float:
    return math.asin(math.sin(beta) * math.cos(_E) + math.cos(beta) * math.sin(_E) * math.sin(lam))


def _azimuth(hour_angle: float, phi: float, decl: float) -> float:
    return math.atan2(math.sin(hour_angle), math.cos(hour_angle) * math.sin(phi) - math.tan(decl) * math.cos(phi))


def _altitude(hour_angle: float, phi: float, decl: float) -> float:
    return math.asin(math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(hour_angle))


def _sidereal(days: float, lw: float) -> float:
    return _RAD * (280.16 + 360.9856235 * days) - lw


def _solar_mean_anomaly(days: float) -> float:
    return _RAD * (357.5291 + 0.98560028 * days)


def _ecliptic_longitude(anomaly: float) -> float:
    center = _RAD * (1.9148 * math.sin(anomaly) + 0.020 * math.sin(2 * anomaly) + 0.0003 * math.sin(3 * anomaly))
    perihelion = _RAD * 102.9372
    return anomaly + center + perihelion + math.pi


def _sun_coords(days: float) -> tuple[float, float]:
    lam = _ecliptic_longitude(_solar_mean_anomaly(days))
    return _declination(lam, 0.0), _right_ascension(lam, 0.0)


def _compass(azimuth_rad: float) -> float:
    """SunCalc azimuth is from south toward west. Convert to north-clockwise degrees."""
    return (math.degrees(azimuth_rad) + 180.0) % 360.0


def solar_position(lat_deg: float, lon_deg: float, when: datetime) -> dict:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    days = _to_days(when)
    lw = _RAD * -lon_deg
    phi = _RAD * lat_deg
    decl, ra = _sun_coords(days)
    hour = _sidereal(days, lw) - ra
    azimuth = _compass(_azimuth(hour, phi, decl))
    elevation = math.degrees(_altitude(hour, phi, decl))
    below = elevation <= 0.0
    ratio = None if below else 1.0 / math.tan(_RAD * elevation)
    shadow = None if below else (azimuth + 180.0) % 360.0
    return {
        "azimuth_deg": azimuth,
        "elevation_deg": elevation,
        "shadow_bearing_deg": shadow,
        "shadow_length_ratio": ratio,
        "sun_below_horizon": below,
        "model": "SunCalc/Meeus",
        "when_utc": when.astimezone(timezone.utc).replace(microsecond=0).isoformat(),
    }


def destination(lat_deg: float, lon_deg: float, bearing_deg: float, distance_m: float) -> tuple[float, float]:
    """Point reached by travelling distance_m along bearing from lat/lon."""
    if distance_m <= 0:
        return lat_deg, lon_deg
    delta = distance_m / _EARTH_RADIUS_M
    theta = bearing_deg * _RAD
    lat1 = lat_deg * _RAD
    lon1 = lon_deg * _RAD
    lat2 = math.asin(math.sin(lat1) * math.cos(delta) + math.cos(lat1) * math.sin(delta) * math.cos(theta))
    lon2 = lon1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(lat1),
        math.cos(delta) - math.sin(lat1) * math.sin(lat2),
    )
    lon2 = (lon2 + math.pi) % (2 * math.pi) - math.pi
    return math.degrees(lat2), math.degrees(lon2)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, l1, p2, l2 = (n * _RAD for n in (lat1, lon1, lat2, lon2))
    dlat = p2 - p1
    dlon = l2 - l1
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def initial_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, l1, p2, l2 = (n * _RAD for n in (lat1, lon1, lat2, lon2))
    dlon = l2 - l1
    x = math.sin(dlon) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def measure(lat1: float, lon1: float, lat2: float, lon2: float) -> dict:
    meters = haversine_m(lat1, lon1, lat2, lon2)
    return {
        "distance_m": meters,
        "distance_km": meters / 1000.0,
        "bearing_deg": initial_bearing(lat1, lon1, lat2, lon2),
        "origin": [lat1, lon1],
        "destination": [lat2, lon2],
    }


def shadow_endpoints(
    lat: float,
    lon: float,
    when: datetime,
    height_m: float = 10.0,
    sun_ray_m: float = 200.0,
) -> dict:
    """Return solar facts plus map endpoints.

    The sun ray is a fixed-length direction marker. The shadow ray is the
    true shadow of a vertical object of height_m, capped for display at 2 km
    when the sun is very low.
    """
    pos = solar_position(lat, lon, when)
    height = max(0.1, float(height_m))
    pos["object_height_m"] = height
    pos["origin"] = [lat, lon]
    sun_lat, sun_lon = destination(lat, lon, pos["azimuth_deg"], sun_ray_m)
    pos["sun_ray_m"] = sun_ray_m
    pos["sun_endpoint"] = [sun_lat, sun_lon]
    if pos["sun_below_horizon"] or pos["shadow_length_ratio"] is None:
        pos["shadow_length_m"] = None
        pos["shadow_endpoint"] = None
        pos["shadow_display_endpoint"] = None
        pos["shadow_display_m"] = None
        pos["shadow_scale"] = 1.0
        pos["shadow_capped"] = False
        pos["shadow_label"] = "below horizon" if pos["sun_below_horizon"] else ""
        return pos
    length = height * pos["shadow_length_ratio"]
    capped = length > 2000
    drawn = min(length, 2000.0)
    # Noon shadows can be a few metres. Stretch the drawn ray so it stays readable.
    display = drawn
    scale = 1.0
    if 0 < drawn < 70:
        display = 70.0
        scale = display / drawn
    sh_lat, sh_lon = destination(lat, lon, pos["shadow_bearing_deg"], drawn)
    vis_lat, vis_lon = destination(lat, lon, pos["shadow_bearing_deg"], display)
    pos["shadow_length_m"] = length
    pos["shadow_drawn_m"] = drawn
    pos["shadow_display_m"] = display
    pos["shadow_scale"] = scale
    pos["shadow_capped"] = capped
    pos["shadow_endpoint"] = [sh_lat, sh_lon]
    pos["shadow_display_endpoint"] = [vis_lat, vis_lon]
    if scale > 1.05:
        pos["shadow_label"] = f"{length:.1f} m (×{scale:.0f})"
    else:
        pos["shadow_label"] = f"{length:.1f} m"
    return pos

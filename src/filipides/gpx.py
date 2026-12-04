"""GPX reading with the standard library: name, distance, elevation and start point."""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_000
ELEVATION_THRESHOLD_M = 3.0  # hysteresis: ignores GPS/barometer oscillations smaller than this


class GpxError(ValueError):
    """The file is not a GPX with usable points."""


@dataclass
class GpxSummary:
    name: str | None
    points: int
    distance_km: float
    elevation_gain_m: float | None
    elevation_loss_m: float | None
    start_lat: float
    start_lon: float


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _elevation_totals(elevations: list[float]) -> tuple[float, float]:
    """Positive and negative elevation change with hysteresis, so noise is not summed."""
    gain = loss = 0.0
    ref = elevations[0]
    for e in elevations[1:]:
        diff = e - ref
        if diff >= ELEVATION_THRESHOLD_M:
            gain += diff
            ref = e
        elif diff <= -ELEVATION_THRESHOLD_M:
            loss -= diff
            ref = e
    return gain, loss


def parse_gpx(content: str | bytes) -> GpxSummary:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise GpxError(f"Malformed GPX: {exc}") from exc
    if _local(root.tag) != "gpx":
        raise GpxError("the file is not a GPX")

    name = None
    for el in root.iter():
        if _local(el.tag) == "name" and (el.text or "").strip():
            name = el.text.strip()
            break

    # Track (trkpt) if there is one; otherwise route (rtept).
    pts = [el for el in root.iter() if _local(el.tag) == "trkpt"] or \
          [el for el in root.iter() if _local(el.tag) == "rtept"]
    coords, elevations = [], []
    for el in pts:
        try:
            lat, lon = float(el.attrib["lat"]), float(el.attrib["lon"])
        except (KeyError, ValueError):
            continue
        coords.append((lat, lon))
        for child in el:
            if _local(child.tag) == "ele" and child.text:
                try:
                    elevations.append(float(child.text))
                except ValueError:
                    pass
    if len(coords) < 2:
        raise GpxError("the GPX does not have at least two track or route points")

    dist = sum(haversine_m(*coords[i - 1], *coords[i]) for i in range(1, len(coords)))
    gain = loss = None
    if len(elevations) >= 2:
        gain, loss = _elevation_totals(elevations)
    return GpxSummary(name=name, points=len(coords), distance_km=round(dist / 1000, 3),
                      elevation_gain_m=None if gain is None else round(gain, 1),
                      elevation_loss_m=None if loss is None else round(loss, 1),
                      start_lat=coords[0][0], start_lon=coords[0][1])

"""Shared builders for the flood map mode tests
(docs/superpowers/plans/2027-01-01-flood-map-mode.md). No network, no Dash."""
from datetime import datetime, timedelta, timezone

FETCHED = datetime(2027, 1, 1, 20, 7, tzinfo=timezone.utc)      # 12:07 PM Pacific
CLASSES = ("no_level", "no_data", "none", "action", "minor", "moderate", "major")
SEVERITY = ("none", "action", "minor", "moderate", "major")
NO_FORECAST_TIME = "0001-01-01T00:00:00Z"


def noaa_gauge(lid, observed="no_flooding", forecast="no_flooding", lat=47.67, lon=-121.92):
    """One item of NOAA's gauge list."""
    def side(category, valid):
        return {"primary": 46.5, "primaryUnit": "ft", "secondary": 3.11,
                "secondaryUnit": "kcfs", "floodCategory": category, "validTime": valid}
    return {"lid": lid, "name": f"Gauge {lid}", "latitude": lat, "longitude": lon,
            "status": {"observed": side(observed, "2026-12-31T23:15:00Z"),
                       "forecast": side(forecast, "2027-01-02T06:00:00Z")}}


def noaa_detail(lid, usgs_id="", lat=47.67, lon=-121.92, **levels):
    """NOAA's detail reply. levels: action=(stage, flow), ...; the rest are -9999."""
    cats = {c: {"stage": -9999, "flow": -9999} for c in ("action", "minor", "moderate", "major")}
    for name, (stage, flow) in levels.items():
        cats[name] = {"stage": stage, "flow": flow}
    return {"lid": lid, "usgsId": usgs_id, "latitude": lat, "longitude": lon,
            "flood": {"categories": cats}}


def status_of(sites, state="fresh", fetched_at=FETCHED):
    """A status dict in the plan's shape. sites: {id: class} or {id: (now, forecast)}."""
    out = {}
    for sid, cls in sites.items():
        now, forecast = (cls, cls) if isinstance(cls, str) else cls
        out[sid] = {"now": now, "forecast": forecast}
    return {"state": state, "sites": out,
            "fetched_at": fetched_at.isoformat() if fetched_at else None}


def hours(n):
    return timedelta(hours=n)

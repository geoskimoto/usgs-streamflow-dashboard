"""Current flood categories from NOAA's National Water Prediction Service (public, no key)."""

import requests

NWPS_URL = "https://api.water.noaa.gov/nwps/v1/gauges"

# Covers every US station on the dashboard. NOAA has no flood levels for British Columbia.
BBOX = {'bbox.xmin': -125, 'bbox.ymin': 31, 'bbox.xmax': -105, 'bbox.ymax': 52, 'srid': 'EPSG_4326'}


def fetch_gauges(timeout: int = 60) -> list:
    """Every NOAA gauge in the area with its observed and forecast flood category.

    About 2,800 gauges, 3 MB and 10 s, so call it from a background thread only.
    Raises on any bad answer: an empty list would otherwise look like "nothing is flooding".
    """
    response = requests.get(NWPS_URL, params=BBOX, timeout=timeout)
    response.raise_for_status()
    body = response.json()
    gauges = body.get('gauges') if isinstance(body, dict) else None
    if not isinstance(gauges, list) or not gauges:
        raise ValueError("NOAA returned no gauges")
    return gauges

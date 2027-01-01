"""Flood categories and levels from NOAA's National Water Prediction Service (public, no key)."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from time import monotonic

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


def _get_json(url, params, timeout) -> dict:
    response = requests.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError(f"Unexpected answer from {url}")
    return body


def _fetch_rating(lid, timeout) -> list:
    """Rating curve rows in ft and cfs; [] when NOAA has no curve, or has it in other units."""
    try:
        body = _get_json(f"{NWPS_URL}/{lid}/ratings", {'limit': 100000, 'sort': 'ASC'}, timeout)
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return []
        raise
    if body.get('stageUnits') != 'ft' or body.get('flowUnits') != 'cfs':
        return []
    return body.get('data') or []


def fetch_levels(lid: str, timeout: int = 6, deadline: float = 3) -> dict:
    """One gauge's detail (flood levels, impacts) and rating curve: {'detail', 'rating'}.

    Raises on any failure but "no curve", so that a network fault is never kept as "no curve".

    ``deadline`` is the longest wait in seconds for both together. ``timeout`` can't do that: it
    limits the gap between bytes, so a trickling answer could hold up the site's only worker.
    """
    ends = monotonic() + deadline
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="nwps-levels")
    try:
        detail = pool.submit(_get_json, f"{NWPS_URL}/{lid}", None, timeout)
        rating = pool.submit(_fetch_rating, lid, timeout)
        return {'detail': detail.result(max(0, ends - monotonic())),
                'rating': rating.result(max(0, ends - monotonic()))}
    except FutureTimeout as e:
        raise requests.Timeout(f"NOAA took longer than {deadline} s for {lid}") from e
    finally:
        pool.shutdown(wait=False, cancel_futures=True)   # don't wait for an abandoned request

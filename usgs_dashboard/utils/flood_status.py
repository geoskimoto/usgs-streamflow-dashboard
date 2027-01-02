"""Flood categories from the National Weather Service (NWPS), reshaped for the map.

Pure functions: no network, no Dash. NOAA decides every category; nothing here computes one, and
nothing but NOAA's own "no flooding" answer may ever become the 'none' class.
Plan: docs/superpowers/plans/2027-01-01-flood-map-mode.md
"""

import logging
import math
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# Least to most important: also the order the map draws them in, so flooding ends up on top.
FLOOD_CLASSES = ('no_level', 'no_data', 'none', 'action', 'minor', 'moderate', 'major')
FLOODING = ('minor', 'moderate', 'major')

MAX_MATCH_KM = 2.0
MAX_PLACE_MATCH_KM = 0.1   # for a match by place and river name, with no id to go on
LATE_AFTER = timedelta(hours=1)
EXPIRED_AFTER = timedelta(hours=3)

# NWPS 'low_threshold' is a low-water category, so it is not flooding.
_REAL_CATEGORIES = {
    'no_flooding': 'none', 'low_threshold': 'none',
    'action': 'action', 'minor': 'minor', 'moderate': 'moderate', 'major': 'major',
}
_NO_LEVEL = 'not_defined'
_NOT_CURRENT = {'obs_not_current', 'fcst_not_current', 'out_of_service'}
_LEVEL_NAMES = ('action', 'minor', 'moderate', 'major')
_MISSING_BELOW = -9000   # NWPS writes -9999 for "no value"
_PACIFIC = ZoneInfo('America/Los_Angeles')


# --- matching NOAA gauges to USGS stations ---------------------------------------------

def _distance_km(lat1, lon1, lat2, lon2) -> float:
    if None in (lat1, lon1, lat2, lon2):
        return math.inf   # unknown place: never a match
    lat1, lon1, lat2, lon2 = (math.radians(float(v)) for v in (lat1, lon1, lat2, lon2))
    a = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


def _has_flood_level(detail) -> bool:
    categories = ((detail or {}).get('flood') or {}).get('categories') or {}
    for name in _LEVEL_NAMES:
        level = categories.get(name) or {}
        for key in ('stage', 'flow'):
            value = level.get(key)
            if isinstance(value, (int, float)) and value > _MISSING_BELOW:
                return True
    return False


# Words that can come before a river's name, and the branch of the river each one means.
_BRANCH_WORDS = {
    'N': 'N', 'NORTH': 'N', 'NF': 'N', 'S': 'S', 'SOUTH': 'S', 'SF': 'S',
    'E': 'E', 'EAST': 'E', 'EF': 'E', 'W': 'W', 'WEST': 'W', 'WF': 'W',
    'M': 'M', 'MIDDLE': 'M', 'MF': 'M', 'UPPER': 'UP', 'UP': 'UP', 'LOWER': 'LOW',
    'FORK': None, 'FK': None, 'F': None,
}


def _river(name):
    """(first word of the river's name, set of branches), e.g. 'NF MATILIJA C' -> ('MATILIJA', {'N'})."""
    words = re.findall(r'[A-Z0-9]+', str(name or '').upper())
    branches = set()
    while words and words[0] in _BRANCH_WORDS:
        branches.add(_BRANCH_WORDS[words.pop(0)])
    return (words[0] if words else None), branches - {None}


def _same_river(name_a, name_b) -> bool:
    (river_a, branch_a), (river_b, branch_b) = _river(name_a), _river(name_b)
    # North Fork and South Fork can meet within 100 m, so two named branches must agree.
    return river_a is not None and river_a == river_b and not (branch_a and branch_b and branch_a != branch_b)


def match_gauges(nwps_gauges, details, stations, crosswalk) -> dict:
    """Map USGS ids to NOAA gauges: {usgs_id: {'lid', 'has_flood_level'}}.

    `stations` is {usgs_id: (lat, lon)} or {usgs_id: (lat, lon, name)}.

    An id counts only when both agencies put the gauge in the same place: some crosswalk rows
    point at a different river tens of kilometres away.
    """
    candidates, left_over = {}, []
    for gauge in nwps_gauges:
        lid = gauge['lid']
        detail = details.get(lid) or {}
        for usgs_id in (detail.get('usgsId'), crosswalk.get(lid)):
            if not usgs_id or usgs_id not in stations:
                continue
            distance = _distance_km(gauge.get('latitude'), gauge.get('longitude'), *stations[usgs_id][:2])
            if distance <= MAX_MATCH_KM:
                has_level = _has_flood_level(detail)
                rank = (crosswalk.get(lid) != usgs_id, not has_level, distance, lid)
                candidates.setdefault(usgs_id, []).append((rank, lid, has_level))
                break
        else:
            left_over.append(gauge)

    # NOAA lists no USGS id for many gauges: fall back to the same place on the same river.
    by_id = set(candidates)
    for gauge in left_over:
        nearby = []
        for usgs_id, station in stations.items():
            if (usgs_id in by_id or len(station) < 3 or None in station[:2]
                    or None in (gauge.get('latitude'), gauge.get('longitude'))
                    or abs(station[0] - gauge['latitude']) > 0.01):   # cheap test first
                continue
            distance = _distance_km(gauge['latitude'], gauge['longitude'], *station[:2])
            if distance <= MAX_PLACE_MATCH_KM and _same_river(gauge.get('name'), station[2]):
                nearby.append((distance, usgs_id))
        if nearby:
            distance, usgs_id = min(nearby)
            has_level = _has_flood_level(details.get(gauge['lid']))
            candidates.setdefault(usgs_id, []).append(
                ((True, not has_level, distance, gauge['lid']), gauge['lid'], has_level))

    return {
        usgs_id: {'lid': best[1], 'has_flood_level': best[2]}
        for usgs_id, best in ((k, min(v)) for k, v in sorted(candidates.items()))
    }


# --- classes ---------------------------------------------------------------------------

def classify(own_category, other_category, has_flood_level) -> str:
    """Class for one view, given NOAA's category for it and for the other view."""
    if own_category in _REAL_CATEGORIES:
        return _REAL_CATEGORIES[own_category]
    if own_category == _NO_LEVEL or other_category == _NO_LEVEL or not has_flood_level:
        return 'no_level'
    return 'no_data'


def _category(gauge, which):
    """NOAA's category text from one list item, or None if any part of it is missing or malformed."""
    for key in ('status', which, 'floodCategory'):
        gauge = gauge.get(key) if isinstance(gauge, dict) else None
    return gauge if isinstance(gauge, str) else None


def build_flood_status(nwps_gauges, gauge_map, fetched_at, now) -> dict:
    """Everything the map needs, as JSON-safe values, with the data's age already applied."""
    if fetched_at is None or nwps_gauges is None:
        state = 'waiting'
    else:
        age = now - fetched_at
        state = 'expired' if age > EXPIRED_AFTER else 'late' if age > LATE_AFTER else 'fresh'

    by_lid = {}
    if state in ('fresh', 'late'):
        by_lid = {str(g.get('lid')): g for g in nwps_gauges if isinstance(g, dict)}

    sites, unknown = {}, set()
    for usgs_id, entry in gauge_map.items():
        gauge = by_lid.get(entry['lid'])
        observed, forecast = _category(gauge, 'observed'), _category(gauge, 'forecast')
        unknown.update(c for c in (observed, forecast)
                       if c and c not in _REAL_CATEGORIES and c != _NO_LEVEL and c not in _NOT_CURRENT)
        has_level = entry['has_flood_level']
        sites[usgs_id] = {
            'now': classify(observed, forecast, has_level),
            'forecast': classify(forecast, observed, has_level),
        }
    if unknown:
        logger.warning(f"Unknown NOAA flood categories, shown as no current data: {sorted(unknown)}")

    return {
        'state': state,
        'fetched_at': fetched_at.isoformat() if fetched_at else None,
        'sites': sites,
    }


def should_replace(new, current) -> bool:
    """Whether the browser should take `new` flood data over what it has.

    The site runs as several processes that each read NOAA on their own schedule, so a poll can be
    answered by one that is behind. Going back to its older reading would redraw the map to and fro.
    """
    if not current:
        return True
    if new == current:
        return False
    new_at, current_at = (new or {}).get('fetched_at'), current.get('fetched_at')
    if new_at is None or current_at is None:
        return current_at is None
    return datetime.fromisoformat(new_at) >= datetime.fromisoformat(current_at)


def site_class(status, site_id, view) -> str:
    """Class of one station in one view ('forecast' or 'now'). Not a NOAA gauge -> 'no_level'."""
    return ((status or {}).get('sites') or {}).get(site_id, {}).get(view, 'no_level')


def is_flooding(status, site_id) -> bool:
    """Flooding now or forecast to flood, by data recent enough to use."""
    if (status or {}).get('state') not in ('fresh', 'late'):
        return False
    return any(site_class(status, site_id, view) in FLOODING for view in ('now', 'forecast'))


def display_class(status, site_id, view):
    """(class to draw, view it comes from).

    A gauge flooding now with no forecast must not look empty in the forecast view, so there it
    shows its current class. The reverse never happens: 'now' always means now.
    """
    cls = site_class(status, site_id, view)
    if view == 'forecast' and cls in ('no_data', 'no_level'):
        current = site_class(status, site_id, 'now')
        if current in FLOODING:
            return current, 'now'
    return cls, view


def count_flooding(status, view, site_ids=None) -> int:
    sites = (status or {}).get('sites') or {}
    ids = sites if site_ids is None else set(site_ids) & set(sites)
    return sum(sites[i][view] in FLOODING for i in ids)


# --- text ------------------------------------------------------------------------------

def _gauges(n: int) -> str:
    return f"{n} gauge" if n == 1 else f"{n} gauges"


def status_note(status, site_ids=None) -> str:
    """One or two plain sentences for the filter rail."""
    state = (status or {}).get('state', 'waiting')
    if state == 'waiting':
        return "No flood status from NOAA yet. Trying again every 2 minutes."

    read = datetime.fromisoformat(status['fetched_at']).astimezone(_PACIFIC)
    when = f"{read:%b} {read.day}, {read.hour % 12 or 12}:{read:%M %p} Pacific"
    if state == 'expired':
        return (f"NOAA hasn't answered since {when}, more than 3 hours ago, "
                "so flood colors are off until it does.")

    sites = status.get('sites') or {}
    if not any(cls in _REAL_CATEGORIES.values() for views in sites.values() for cls in views.values()):
        return f"NOAA's flood status can't be used right now. Last read {when}."

    note = (f"{_gauges(count_flooding(status, 'forecast', site_ids))} forecast to flood, "
            f"{count_flooding(status, 'now', site_ids)} flooding now. Read from NOAA {when}.")
    if site_ids is None:   # counted over every gauge, so the map may show fewer
        note += " Counts include gauges hidden by your filters."
    if state == 'late':
        note += " This is more than an hour old: NOAA isn't answering."
    return note
